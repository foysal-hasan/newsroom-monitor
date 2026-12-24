"""Fetches feeds from the web and reads them in a child process with limits on time and memory."""

from __future__ import annotations

import base64

from foundation.infrastructure.limited import LimitedProcess
from foundation.infrastructure.web_fetch import WebFetch
from products.newsroom_monitor.domain.feeds import parse_date
from products.newsroom_monitor.domain.items import Entry, Feed


class WebFeedReader:
    def __init__(self, web: WebFetch):
        self._web, self._process = web, LimitedProcess(seconds=10)

    def check(self, url: str) -> str:
        return self._web.check(url)

    async def fetch(self, url: str) -> Feed:
        return await self.read((await self._web.get(url)).body)

    async def read(self, data: bytes) -> Feed:
        encoded = base64.b64encode(data).decode("ascii")
        found = await self._process.run("products.newsroom_monitor.domain.feeds:read_feed", encoded)
        return Feed(
            found["title"], [Entry(**{**e, "published": parse_date(e["published"] or "")}) for e in found["entries"]]
        )
