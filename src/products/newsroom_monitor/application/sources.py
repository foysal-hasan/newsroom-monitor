"""Following feeds and importing files. Feeds are read only by jobs, and each reading plans the next one."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from urllib.parse import urlsplit
from uuid import UUID

from foundation.application.ports import RateLimiter
from foundation.domain.errors import InvalidInput, LimitReached, NotFound, TooManyRequests, Unavailable
from foundation.domain.plans import PLANS
from products.newsroom_monitor.domain.intake import make_room, new_items
from products.newsroom_monitor.domain.items import Feed, Source, Upload

from .ports import DeskUnit, DeskUnits, FeedReader
from .sorting import SORT_JOB

READ_JOB, UPLOAD_JOB = "newsroom_monitor.read_feed", "newsroom_monitor.read_file"
READ_EVERY = 1800
MAX_WAIT = 24 * 3600
MIN_AGE = 300  # Nobody can have a feed read more often than this.
MAX_FEEDS = 50
MAX_NEW_PER_HOUR = 60
MAX_FILES, MAX_WAITING, KEPT_UPLOADS = 20, 40, 200
OLD_STORIES = 500
MAX_NAME = 200
UNTITLED = "Untitled feed"


class Sources:
    def __init__(self, units: DeskUnits, reader: FeedReader, limiter: RateLimiter):
        self._units, self._reader, self._limiter = units, reader, limiter

    async def follow(self, org_id: UUID, url: str, name: str) -> Source:
        """The first reading starts at once. If it fails, the source says why."""
        url, name = self._reader.check(url), _clean(name)
        await self._limiter.check(f"newsroom-follow:{org_id}", MAX_NEW_PER_HOUR, 3600)
        async with self._units(org_id) as unit:
            await unit.store.lock()
            source_id = await unit.store.add_feed(await _free_name(unit, name or url, url), url)
            if await unit.store.count_feeds() > MAX_FEEDS:
                raise LimitReached(f"You can follow up to {MAX_FEEDS} feeds. Stop one first.")
            run, wait = await unit.store.request_reading(source_id, MIN_AGE)
            await unit.jobs.add(READ_JOB, {"source_id": str(source_id), "run": run}, org_id, wait)
            source = await unit.store.source(source_id)
        if source is None:
            raise NotFound("There is no such source.")
        return source

    async def all(self, org_id: UUID) -> list[Source]:
        async with self._units(org_id) as unit:
            return await unit.store.sources()

    async def stop(self, org_id: UUID, source_id: UUID) -> None:
        """Its items stay on the desk."""
        async with self._units(org_id) as unit:
            if not await unit.store.stop_source(source_id):
                raise NotFound("There is no such source.")

    async def refresh(self, org_id: UUID) -> int:
        """Read all feeds now, except those that were read in the last minutes."""
        async with self._units(org_id) as unit:
            await unit.store.lock()
            wanted = await unit.store.request_all(MIN_AGE)
            for source_id, run in wanted:
                await unit.jobs.add(READ_JOB, {"source_id": str(source_id), "run": run}, org_id)
        return len(wanted)

    async def read_feed(self, org_id: UUID, source_id: UUID, run: int) -> None:
        async with self._units(org_id) as unit:
            source = await unit.store.source(source_id)
        if source is None or source.run != run:
            return
        feed, error = None, None
        try:
            feed = await self._reader.fetch(source.url)
        except (InvalidInput, Unavailable, TooManyRequests) as e:
            error = e.message
        await self._finish(org_id, source, feed, error)

    async def give_up(self, org_id: UUID, source_id: UUID, run: int) -> None:
        """The feed is tried again later, like any other feed that does not work."""
        async with self._units(org_id) as unit:
            source = await unit.store.source(source_id)
        if source and source.run == run:
            await self._finish(org_id, source, None, "The app failed while reading this feed.")

    async def _finish(self, org_id: UUID, source: Source, feed: Feed | None, error: str | None) -> None:
        async with self._units(org_id) as unit:
            await unit.store.lock()
            following = await unit.store.finish_reading(source.id, source.run, error)
            if following is None:
                return
            wait = READ_EVERY if error is None else min(MAX_WAIT, READ_EVERY * 2 ** min(source.failures, 10))
            await unit.jobs.add(READ_JOB, {"source_id": str(source.id), "run": following}, org_id, wait)
            if feed is None:
                return
            if source.name == source.url and (title := _clean(feed.title)):
                await unit.store.rename_source(source.id, await _free_name(unit, title, source.url))
            await _add(unit, org_id, source.id, feed)

    # Files

    async def upload(self, org_id: UUID, files: Sequence[tuple[str, bytes]], name: str) -> list[Upload]:
        if len(files) > MAX_FILES:
            raise InvalidInput(f"Add at most {MAX_FILES} files at a time.")
        uploads = []
        async with self._units(org_id) as unit:
            await unit.store.lock()
            if await unit.store.count_waiting_uploads() + len(files) > MAX_WAITING:
                raise LimitReached("Many files are still being read. Wait a moment and try again.")
            for file_name, data in files:
                upload_id = await unit.store.add_upload(_clean(file_name) or "feed", _clean(name), data, KEPT_UPLOADS)
                await unit.jobs.add(UPLOAD_JOB, {"upload_id": str(upload_id)}, org_id)
                if upload := await unit.store.upload(upload_id):
                    uploads.append(upload)
        return uploads

    async def get_upload(self, org_id: UUID, upload_id: UUID) -> Upload:
        async with self._units(org_id) as unit:
            upload = await unit.store.upload(upload_id)
        if upload is None:
            raise NotFound("There is no such file.")
        return upload

    async def read_upload(self, org_id: UUID, upload_id: UUID) -> None:
        async with self._units(org_id) as unit:
            waiting = await unit.store.upload_data(upload_id)
        if waiting is None:
            return
        name, data = waiting
        try:
            feed = await self._reader.read(data)
        except InvalidInput as e:
            await self._fail_upload(org_id, upload_id, e.message)
            return
        name = name or _clean(feed.title) or UNTITLED
        async with self._units(org_id) as unit:
            await unit.store.lock()
            if await unit.store.upload_data(upload_id) is None:
                return
            source_id = await unit.store.add_file_source(name)
            added = await _add(unit, org_id, source_id, feed)
            await unit.store.finish_upload(upload_id, name, added, None)

    async def give_up_upload(self, org_id: UUID, upload_id: UUID) -> None:
        await self._fail_upload(org_id, upload_id, "The app failed while reading this file.")

    async def _fail_upload(self, org_id: UUID, upload_id: UUID, error: str) -> None:
        async with self._units(org_id) as unit:
            await unit.store.finish_upload(upload_id, None, 0, error)


async def _add(unit: DeskUnit, org_id: UUID, source_id: UUID, feed: Feed) -> int:
    """Save new entries. When the desk is full, they replace the oldest stories that nobody follows."""
    known = await unit.store.known_entries(source_id, [e.guid for e in feed.entries])
    fresh = new_items(feed.entries, known, datetime.now(UTC), await unit.store.removed_until(source_id))
    if not fresh:
        return 0
    room = PLANS[await unit.store.plan()].storage_items - await unit.store.count_items()
    oldest = await unit.store.oldest_stories(OLD_STORIES) if room < len(fresh) else []
    kept, removed = make_room(fresh, room, oldest)
    if removed:
        await unit.store.remove_stories(removed)
    await unit.store.add_items(source_id, kept)
    await unit.jobs.add(SORT_JOB, {}, org_id)
    return len(kept)


async def _free_name(unit: DeskUnit, name: str, url: str) -> str:
    """Names are unique, because reports are compared by the name of their source."""
    if await unit.store.name_is_free(name):
        return name
    with_host = f"{name[: MAX_NAME - 80]} ({(urlsplit(url).hostname or '')[:70]})"
    return with_host if await unit.store.name_is_free(with_host) else url


def _clean(text: str) -> str:
    return " ".join(text.split())[:MAX_NAME]
