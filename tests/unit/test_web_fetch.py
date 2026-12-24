"""The fetcher against a real server on this machine. The test network sends "public" addresses to that server
and records every address that the fetcher tried to reach."""

from __future__ import annotations

import asyncio
import socket
import time
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpcore2
import pytest

from foundation.domain.errors import AppError, InvalidInput, TooManyRequests, Unavailable
from foundation.infrastructure.web_fetch import WebFetch, is_public, read_url

pytestmark = pytest.mark.anyio
PUBLIC, OTHER, V6 = "93.184.216.34", "1.1.1.1", "2606:4700::1111"
OK = b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nhello"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@dataclass
class Limits:
    keys: list[str] = field(default_factory=list)
    allowed: int = 1000

    async def check(self, key: str, limit: int, seconds: int, *, required: bool = False) -> None:
        self.keys.append(key)
        if self.keys.count(key) > self.allowed:
            raise TooManyRequests("Too many requests.", seconds)


@dataclass
class Site:
    """A server that gives its answers in order, and the network that leads to it."""

    port: int
    answers: list[bytes]
    names: Mapping[str, list[list[str]]]
    dead: set[str] = field(default_factory=set)
    pause: float = 0
    requests: list[bytes] = field(default_factory=list)
    connected: list[tuple[str, int]] = field(default_factory=list)
    lookups: list[str] = field(default_factory=list)
    limits: Limits = field(default_factory=Limits)

    async def resolve(self, host: str, port: int) -> Iterable[str]:
        self.lookups.append(host)
        if host not in self.names:
            raise socket.gaierror("unknown name")
        given = self.names[host]
        return given.pop(0) if len(given) > 1 else given[0]

    def fetch(self, **options: Any) -> WebFetch:
        return WebFetch(self.limits, resolve=self.resolve, network=Network(self), **options)


class Network(httpcore2.AnyIOBackend):
    def __init__(self, site: Site):
        super().__init__()
        self._site = site

    async def connect_tcp(self, host: str, port: int, *args: Any, **options: Any) -> httpcore2.AsyncNetworkStream:
        self._site.connected.append((host, port))
        if host in self._site.dead:
            raise httpcore2.ConnectError("refused")
        return await super().connect_tcp("127.0.0.1", self._site.port, *args, **options)


@asynccontextmanager
async def serve(
    *answers: bytes, names: Mapping[str, list[list[str]]] | None = None, pause: float = 0
) -> AsyncIterator[Site]:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            site.requests.append(await reader.readuntil(b"\r\n\r\n"))
            answer = site.answers.pop(0) if len(site.answers) > 1 else site.answers[0]
            if site.pause:
                for place in range(len(answer)):
                    writer.write(answer[place : place + 1])
                    await writer.drain()
                    await asyncio.sleep(site.pause)
            writer.write(answer)
            await writer.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    known = names or {"feed.example": [[PUBLIC]]}
    site = Site(server.sockets[0].getsockname()[1], list(answers), known, pause=pause)
    try:
        yield site
    finally:
        server.close()


def moved(to: str, status: int = 302) -> bytes:
    return f"HTTP/1.1 {status} Moved\r\nLocation: {to}\r\nContent-Length: 0\r\n\r\n".encode()


@pytest.mark.parametrize("address", [
    "127.0.0.1", "127.8.8.8", "0.0.0.0", "10.0.0.1", "172.16.0.1", "172.31.255.255", "192.168.1.1",  # private
    "169.254.1.1", "169.254.169.254", "168.63.129.16", "100.100.100.200", "100.64.0.1",  # link-local, metadata
    "224.0.0.1", "239.1.1.1", "240.0.0.1", "255.255.255.255", "192.0.2.1", "198.18.0.1", "192.88.99.1",
    "::1", "::", "fe80::1", "fe80::1%en0", "fc00::1", "fd00:ec2::254", "ff02::1", "2001:db8::1", "fec0::1",
    "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::ffff:169.254.169.254", "::ffff:a9fe:a9fe",  # mapped IPv4
    "::127.0.0.1", "64:ff9b::7f00:1", "64:ff9b::a9fe:a9fe", "2002:7f00:1::", "2002:a9fe:a9fe::1", "2001:0:1::1",
    "", "localhost", "127.1", "2130706433", "1.2.3.4.5",
])
def test_addresses_that_are_not_public(address: str) -> None:
    assert not is_public(address)


@pytest.mark.parametrize("address", [PUBLIC, OTHER, V6, "2a00:1450:4001::1", "::ffff:8.8.8.8"])
def test_public_addresses(address: str) -> None:
    assert is_public(address)


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://feed.example/", "gopher://feed.example/", "javascript:alert(1)", "//feed.example/", "",
    "feed.example", "http://", "http:///path", "http://feed.example:22/", "http://feed.example:8080/",
    "http://feed.example:99999/", "http://feed.example:0/", "http://user@feed.example/", "http://user:pw@feed.example/",
    "http://@feed.example/", "http://good.example\\@127.0.0.1/", "http://127.0.0%2e1/", "http://a b.example/",
    "http://feed.example/\r\nX: 1", "http://feed.example/\t", "http://[::1]/", "http://[::ffff:127.0.0.1]/",
    "http://[fe80::1%25en0]/", "http://[::1", "http://" + "a" * 64 + ".example/", "http://feed.example/" + "a" * 2000,
    "http://feed..example/", "http://-a.example/", "http://a,b.example/",
])
def test_addresses_with_a_wrong_form(url: str) -> None:
    with pytest.raises(InvalidInput):
        read_url(url)


@pytest.mark.parametrize(("url", "normal"), [
    ("HTTP://Feed.Example", "http://feed.example/"), ("https://feed.example:443/a?b=c#d", "https://feed.example/a?b=c"),
    ("https://feed.example:80/", "https://feed.example:80/"),
    ("http://bücher.example/ü", "http://xn--bcher-kva.example/%C3%BC"),
    ("http://feed.example/a%20b?q=ü", "http://feed.example/a%20b?q=%C3%BC"), (f"http://[{V6}]/", f"http://[{V6}]/"),
])
def test_normal_form(url: str, normal: str) -> None:
    assert read_url(url).url == normal


async def test_a_page_is_read_without_credentials() -> None:
    async with serve(OK) as site:
        page = await site.fetch().get(" http://feed.example/news?x=1 ")
    assert page.body == b"hello" and page.url == "http://feed.example/news?x=1"
    assert site.connected == [(PUBLIC, 80)]
    request = site.requests[0].lower()
    assert request.startswith(b"get /news?x=1 http/1.1\r\n") and b"host: feed.example\r\n" in request
    assert not any(name in request for name in (b"cookie", b"authorization", b"referer"))


@pytest.mark.parametrize("addresses", [
    ["127.0.0.1"], ["10.0.0.5"], ["169.254.169.254"], ["::1"], ["fe80::1%eth0"], ["::ffff:127.0.0.1"],
    ["64:ff9b::7f00:1"],
    [PUBLIC, "127.0.0.1"], ["192.168.0.1", PUBLIC], [V6, "fd00::1"], [],
])
async def test_a_name_with_any_private_address_is_never_connected(addresses: list[str]) -> None:
    async with serve(OK, names={"feed.example": [addresses]}) as site:
        with pytest.raises(InvalidInput, match="public internet"):
            await site.fetch().get("https://feed.example/")
    assert site.connected == [] and site.requests == []


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/", "http://localhost/", "http://127.1/", "http://2130706433/", "http://0x7f.1/", "http://0/",
])
async def test_this_machine_is_refused_by_the_real_resolver(url: str) -> None:
    site = Site(1, [], {})
    with pytest.raises((InvalidInput, Unavailable)):
        await WebFetch(site.limits, network=Network(site)).get(url)
    assert site.connected == []


async def test_a_name_that_changes_its_answer_gains_nothing() -> None:
    """DNS rebinding: the first answer is checked and used. There is no second lookup for the connection."""
    async with serve(OK, names={"feed.example": [[PUBLIC], ["127.0.0.1"]]}) as site:
        fetch = site.fetch()
        await fetch.get("http://feed.example/")
        assert site.lookups == ["feed.example"] and site.connected == [(PUBLIC, 80)]
        with pytest.raises(InvalidInput):
            await fetch.get("http://feed.example/")
    assert site.connected == [(PUBLIC, 80)]


async def test_each_redirect_is_checked_again() -> None:
    names = {"feed.example": [[PUBLIC]], "other.example": [[OTHER], [OTHER], ["10.0.0.1"]]}
    async with serve(moved("http://other.example/new"), OK, names=names) as site:
        page = await site.fetch().get("http://feed.example/")
        assert page.url == "http://other.example/new" and site.connected == [(PUBLIC, 80), (OTHER, 80)]
        site.answers = [moved("/again")]
        with pytest.raises(InvalidInput):  # The same name has a private address when it is asked again.
            await site.fetch().get("http://other.example/")
    assert all(is_public(address) for address, _ in site.connected)


@pytest.mark.parametrize("location", [
    "http://127.0.0.1/", "http://[::1]/", "http://169.254.169.254/latest/meta-data/", "file:///etc/passwd",
    "http://feed.example:6379/", "http://user:pw@feed.example/", "//internal.example/", "http://[", "gopher://feed.example/",
])
async def test_redirects_to_forbidden_places(location: str) -> None:
    names = {"feed.example": [[PUBLIC]], "internal.example": [["10.1.2.3"]], "127.0.0.1": [["127.0.0.1"]],
             "169.254.169.254": [["169.254.169.254"]]}
    async with serve(moved(location), OK, names=names) as site:
        with pytest.raises(InvalidInput):
            await site.fetch().get("http://feed.example/")
    assert site.connected == [(PUBLIC, 80)]


async def test_at_most_three_redirects() -> None:
    async with serve(moved("/1"), moved("/2", 301), moved("/3", 308), OK) as site:
        assert (await site.fetch().get("http://feed.example/")).url == "http://feed.example/3"
    async with serve(moved("/again")) as site:
        with pytest.raises(Unavailable, match="redirects"):
            await site.fetch().get("http://feed.example/")
    assert len(site.requests) == 4


async def test_size_is_limited_whatever_the_server_says() -> None:
    chunks = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3E8\r\n" + b"x" * 1000 + b"\r\n0\r\n\r\n"
    for answer in (b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n" + b"x" * 1000, chunks,
                   b"HTTP/1.1 200 OK\r\n\r\n" + b"x" * 1000):
        async with serve(answer) as site:
            assert len((await site.fetch(max_bytes=1000).get("http://feed.example/")).body) == 1000
            with pytest.raises(InvalidInput, match="larger"):
                await site.fetch(max_bytes=999).get("http://feed.example/")


async def test_a_slow_answer_ends_in_time() -> None:
    async with serve(OK, pause=0.05) as site:  # Each byte comes in time, but all of them take too long.
        started = time.perf_counter()
        with pytest.raises(Unavailable, match="too long"):
            await site.fetch(seconds=0.4).get("http://feed.example/")
        assert time.perf_counter() - started < 1.5


@pytest.mark.parametrize("answer", [
    b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n", b"HTTP/1.1 304 Not Modified\r\n\r\n",
    b"SSH-2.0-OpenSSH\r\n",
    b"HTTP/1.1 200 OK\r\nContent-Length: 50\r\n\r\nshort", b"",
    b"HTTP/1.1 200 OK\r\nX: " + b"a" * 200_000 + b"\r\n\r\n",
    b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: 5\r\n\r\nhello",
    b"HTTP/1.1 302 Found\r\nContent-Length: 0\r\n\r\n",
])
async def test_broken_answers_have_one_kind_of_error(answer: bytes) -> None:
    async with serve(answer) as site:
        with pytest.raises(Unavailable):
            await site.fetch().get("http://feed.example/")


async def test_https_needs_a_valid_certificate() -> None:
    async with serve(OK) as site:
        with pytest.raises(Unavailable):
            await site.fetch(seconds=1).get("https://feed.example/")
    assert site.connected == [(PUBLIC, 443)]


async def test_the_next_address_is_tried_and_unknown_names_are_explained() -> None:
    async with serve(OK, names={"feed.example": [[V6, PUBLIC]]}) as site:
        site.dead = {V6}
        assert (await site.fetch().get("http://feed.example/")).body == b"hello"
        site.dead = {V6, PUBLIC}
        with pytest.raises(Unavailable, match="connection"):
            await site.fetch().get("http://feed.example/")
        with pytest.raises(Unavailable, match="not found"):
            await site.fetch().get("http://nobody.example/")


async def test_one_site_is_not_read_too_often() -> None:
    async with serve(OK) as site:
        site.limits.allowed = 2
        for _ in range(2):
            await site.fetch().get("http://feed.example/")
        with pytest.raises(AppError, match="Too many"):
            await site.fetch().get("http://feed.example/")
    assert len(site.requests) == 2 and f"web-address:{PUBLIC}" in site.limits.keys
