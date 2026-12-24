"""Reads a web page from an address that a customer typed, without letting that address reach our own network.

The name is looked up once for each request. Every address it has must be public, and the connection goes to one
of the addresses that were checked, so a name that changes its answer in between gains nothing. Redirects start
again from the beginning. Call it only in a job, never in a request."""

from __future__ import annotations

import asyncio
import re
import socket
from collections.abc import Awaitable, Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_address
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import httpcore2

from foundation.application.ports import RateLimiter
from foundation.domain.errors import InvalidInput, Unavailable

MAX_REDIRECTS = 3
MAX_URL = 2000
PARALLEL = 8
CONNECT_SECONDS = 5
TRIED_ADDRESSES = 2
HOST_REQUESTS, ADDRESS_REQUESTS, PER_SECONDS = 30, 300, 60  # Many sites can share one address.
PORTS = {"http": 80, "https": 443}
HEADERS = [
    ("User-Agent", "feed-reader/1.0"), ("Accept", "*/*"), ("Accept-Encoding", "identity"), ("Connection", "close"),
]
NOT_PUBLIC = "This address is not on the public internet."
_HOST = re.compile(r"[a-z0-9_](?:[a-z0-9_.-]{0,251}[a-z0-9_.])?")
_UNSAFE = re.compile(r"[\x00-\x20\x7f\\]")
_IPV6_INTERNET = IPv6Network("2000::/3")
# Python counts these as global: old tunnels to any IPv4 address, and the host service of Azure machines.
_REFUSED_V6 = (IPv6Network("2002::/16"), IPv6Network("2001::/32"))
_REFUSED_V4 = (IPv4Network("192.88.99.0/24"), IPv4Network("168.63.129.16/32"))

type Resolver = Callable[[str, int], Awaitable[Iterable[str]]]


@dataclass(frozen=True)
class Target:
    scheme: str
    host: str
    port: int
    path: str

    @property
    def authority(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return host if self.port == PORTS[self.scheme] else f"{host}:{self.port}"

    @property
    def url(self) -> str:
        return f"{self.scheme}://{self.authority}{self.path}"


@dataclass(frozen=True)
class Page:
    url: str  # after redirects
    body: bytes


def is_public(text: str) -> bool:
    """Whether an address belongs to the public internet. Unknown kinds of addresses do not."""
    try:
        address: IPv4Address | IPv6Address = ip_address(text)
    except ValueError:
        return False
    if isinstance(address, IPv6Address):
        if address.ipv4_mapped is None:
            refused = any(address in network for network in _REFUSED_V6)
            return address in _IPV6_INTERNET and address.is_global and not refused
        address = address.ipv4_mapped
    return address.is_global and not address.is_multicast and not any(address in network for network in _REFUSED_V4)


def read_url(url: str) -> Target:
    """Check the form of an address. Raises InvalidInput with the reason. Looks nothing up."""
    if len(url) > MAX_URL or _UNSAFE.search(url):
        raise InvalidInput("This is not a valid web address.")
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
        host = host if ":" in host else host.encode("idna").decode("ascii").lower()
    except ValueError as e:  # includes names that cannot be encoded
        raise InvalidInput("This is not a valid web address.") from e
    if parts.scheme not in PORTS:
        raise InvalidInput("The address must start with http:// or https://.")
    if parts.username is not None or parts.password is not None:
        raise InvalidInput("The address must not contain a user name or password.")
    if port is not None and port not in PORTS.values():
        raise InvalidInput("Only the ports 80 and 443 are allowed.")
    if ":" in host:
        if not is_public(host):
            raise InvalidInput(NOT_PUBLIC)
    elif not _HOST.fullmatch(host):
        raise InvalidInput("This is not a valid web address.")
    path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=~-._")
    query = f"?{quote(parts.query, safe='/%:@!$&()*+,;=~-._?')}" if parts.query else ""
    return Target(parts.scheme, host, PORTS[parts.scheme] if port is None else port, path + query)


class SystemResolver:
    """Has threads of its own, so that slow name servers cannot hold up other work."""

    def __init__(self) -> None:
        self._threads = ThreadPoolExecutor(PARALLEL, "resolve")

    async def __call__(self, host: str, port: int) -> Iterable[str]:
        lookup = asyncio.get_running_loop().run_in_executor(
            self._threads, lambda: socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        )
        return [str(sockaddr[0]) for *_, sockaddr in await lookup]


class PublicNetwork(httpcore2.AsyncNetworkBackend):
    """Opens connections only to public addresses. The HTTP library gets every connection from here."""

    def __init__(self, resolve: Resolver, network: httpcore2.AsyncNetworkBackend, limiter: RateLimiter):
        self._resolve, self._network, self._limiter = resolve, network, limiter

    async def connect_tcp(self, host: str, port: int, *args: Any, **options: Any) -> httpcore2.AsyncNetworkStream:
        try:
            addresses = list(dict.fromkeys(await self._resolve(host, port)))
        except (OSError, UnicodeError) as e:
            raise Unavailable("The host name was not found.") from e
        # One private address is enough to refuse: an honest public site has none.
        if not addresses or not all(is_public(address) for address in addresses):
            raise InvalidInput(NOT_PUBLIC)
        failure: Exception | None = None
        for address in addresses[:TRIED_ADDRESSES]:
            await self._limiter.check(f"web-address:{address}", ADDRESS_REQUESTS, PER_SECONDS)
            try:
                return await self._network.connect_tcp(address, port, *args, **options)
            except (httpcore2.ConnectError, httpcore2.ConnectTimeout) as e:
                failure = e
        raise Unavailable("The server did not accept a connection.") from failure

    async def connect_unix_socket(self, path: str, *args: Any, **options: Any) -> httpcore2.AsyncNetworkStream:
        raise InvalidInput(NOT_PUBLIC)

    async def sleep(self, seconds: float) -> None:
        await self._network.sleep(seconds)


class WebFetch:
    def __init__(
        self, limiter: RateLimiter, *, max_bytes: int = 5_000_000, seconds: float = 20,
        resolve: Resolver | None = None, network: httpcore2.AsyncNetworkBackend | None = None,
    ):
        self._limiter, self._max_bytes, self._seconds = limiter, max_bytes, seconds
        self._network = PublicNetwork(resolve or SystemResolver(), network or httpcore2.AnyIOBackend(), limiter)
        self._free = asyncio.Semaphore(PARALLEL)

    def check(self, url: str) -> str:
        """The address in its normal form, or InvalidInput. The real check happens when it is fetched."""
        return read_url(url.strip()).url

    async def get(self, url: str) -> Page:
        """Raises InvalidInput for an address that is not allowed, Unavailable if the site does not work, and
        TooManyRequests if this site was read too often."""
        target = read_url(url.strip())
        async with self._free:
            try:
                async with asyncio.timeout(self._seconds):  # For everything together, so a slow answer ends too.
                    for _ in range(MAX_REDIRECTS + 1):
                        answer = await self._request(target)
                        if isinstance(answer, bytes):
                            return Page(target.url, answer)
                        target = answer
            except (TimeoutError, httpcore2.TimeoutException) as e:
                raise Unavailable("The server took too long to answer.") from e
            except (httpcore2.NetworkError, httpcore2.ProtocolError, OSError) as e:
                raise Unavailable("The connection to the server failed.") from e
        raise Unavailable(f"The address redirects more than {MAX_REDIRECTS} times.")

    async def _request(self, target: Target) -> bytes | Target:
        await self._limiter.check(f"web-host:{target.host}", HOST_REQUESTS, PER_SECONDS)
        url = httpcore2.URL(scheme=target.scheme, host=target.host, port=target.port, target=target.path)
        extensions = {"timeout": {"connect": CONNECT_SECONDS, "read": self._seconds, "write": CONNECT_SECONDS}}
        async with (
            httpcore2.AsyncConnectionPool(network_backend=self._network) as pool,
            pool.stream("GET", url, headers=[("Host", target.authority), *HEADERS], extensions=extensions) as response,
        ):
            headers = {name.lower(): value.decode("latin-1") for name, value in response.headers}
            if response.status in (301, 302, 303, 307, 308) and b"location" in headers:
                try:
                    following = urljoin(target.url, headers[b"location"].strip())
                except ValueError as e:
                    raise InvalidInput("This is not a valid web address.") from e
                return read_url(following)
            if response.status != 200:
                raise Unavailable(f"The server answered with status {response.status}.")
            if headers.get(b"content-encoding", "identity").strip().lower() not in ("", "identity"):
                raise Unavailable("The server sent compressed data that was not asked for.")
            return await self._body(response)

    async def _body(self, response: httpcore2.Response) -> bytes:
        body = bytearray()
        async for chunk in response.aiter_stream():
            body += chunk
            if len(body) > self._max_bytes:
                raise InvalidInput(f"The page is larger than {self._max_bytes / 1_000_000:g} MB.")
        return bytes(body)
