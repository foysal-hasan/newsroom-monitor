"""What the newsroom monitor needs from outside. Each unit of work belongs to one organization."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from foundation.application.ports import JobQueue
from products.newsroom_monitor.domain.intake import Known, NewItem, OldStory
from products.newsroom_monitor.domain.items import (
    Briefing,
    BriefingInfo,
    BriefingStatus,
    Feed,
    Item,
    Source,
    Story,
    StoryStatus,
    Summary,
    Upload,
    WatchTerm,
)


@dataclass(frozen=True)
class WordMatch:
    """An item that has at least one word of a search."""

    id: UUID
    length: int
    found: Sequence[str]  # words of the search, repeated as often as they occur


class FeedReader(Protocol):
    def check(self, url: str) -> str:
        """The address in its normal form, or InvalidInput if its form is not allowed."""

    async def fetch(self, url: str) -> Feed:
        """Raises InvalidInput, Unavailable or TooManyRequests with a message for the user."""

    async def read(self, data: bytes) -> Feed: ...


class DeskStore(Protocol):
    async def plan(self) -> str: ...
    async def lock(self) -> None:
        """One change of the sources, items and stories at a time."""

    # Sources
    async def sources(self) -> list[Source]: ...
    async def source(self, source_id: UUID) -> Source | None:
        """Only while it is active."""

    async def name_is_free(self, name: str) -> bool: ...
    async def count_feeds(self) -> int: ...
    async def add_feed(self, name: str, url: str) -> UUID:
        """A feed that was stopped starts again, with the name and the items it had."""

    async def add_file_source(self, name: str) -> UUID:
        """The source with this name, or a new one."""

    async def rename_source(self, source_id: UUID, name: str) -> None: ...
    async def request_reading(self, source_id: UUID, min_age_seconds: int) -> tuple[int, int]:
        """The new run of a feed, and the seconds to wait if it was read a moment ago."""

    async def request_all(self, min_age_seconds: int) -> list[tuple[UUID, int]]:
        """A new run for every feed that was not read a moment ago."""

    async def finish_reading(self, source_id: UUID, run: int, error: str | None) -> int | None:
        """The run number for the next reading, or None if this run is no longer the current one."""

    async def stop_source(self, source_id: UUID) -> bool: ...

    # Items
    async def known_entries(self, source_id: UUID, guids: Sequence[str]) -> dict[str, list[Known]]: ...
    async def removed_until(self, source_id: UUID) -> datetime | None:
        """Entries up to this time made room for newer ones."""

    async def count_items(self) -> int: ...
    async def oldest_stories(self, limit: int) -> list[OldStory]:
        """Stories that may be removed for newer ones. Followed stories stay."""

    async def add_items(self, source_id: UUID, items: Sequence[NewItem]) -> None: ...
    async def unsorted_items(self, limit: int) -> list[Item]: ...
    async def stories_of_earlier_versions(self, ids: Sequence[UUID]) -> dict[UUID, UUID]:
        """For items that are a new version of an entry: the story of the version before."""
    async def sorted_items(self, after: datetime, before: datetime, limit: int, except_story: UUID | None = None
                           ) -> list[Item]: ...
    async def story_items(self, story_id: UUID) -> list[Item]: ...
    async def items(self, ids: Sequence[UUID]) -> dict[UUID, Item]: ...
    async def assign(self, stories: Mapping[UUID, UUID]) -> None: ...

    # Stories
    async def new_story(self) -> UUID: ...
    async def story(self, story_id: UUID) -> Story | None: ...
    async def stories(
        self, status: StoryStatus | None, archived: bool, query: str, before: UUID | None, limit: int
    ) -> list[Story]: ...
    async def recent_stories(self, hours: int, limit: int) -> tuple[datetime, int, list[Story]] | None:
        """Since when, how many stories there are, and the best of them. Counted back from the newest item on the
        desk. None if there are no stories."""

    async def full_stories(self, size: int) -> set[UUID]: ...
    async def save_summary(
        self, story_id: UUID, summary: Summary, developments: Mapping[UUID, Sequence[Mapping[str, str]]]
    ) -> None: ...
    async def mark_seen(self, story_id: UUID, version: int) -> bool: ...
    async def set_status(self, story_id: UUID, version: int, status: StoryStatus) -> bool: ...
    async def reopen(self, new_items: Sequence[UUID]) -> None:
        """Archived stories to which one of these items adds a development, so that no editor misses it."""

    async def move_items(self, story_id: UUID, into: UUID) -> None:
        """Also removes the story that is left empty."""

    async def remove_stories(self, ids: Sequence[UUID]) -> None:
        """To make room. The sources remember up to when their entries were removed."""

    # Watch list
    async def watch(self) -> list[WatchTerm]: ...
    async def add_watch(self, term: str) -> bool: ...
    async def remove_watch(self, term_id: UUID) -> bool: ...
    async def stories_after(self, story_id: UUID | None, limit: int) -> list[UUID]: ...
    async def save_watch_hits(self, hits: Mapping[UUID, Sequence[str]]) -> None: ...

    # Search
    async def word_matches(self, words: Sequence[str], limit: int) -> list[WordMatch]: ...
    async def nearest(self, embedding: Any, limit: int) -> list[tuple[UUID, float]]: ...
    async def item_embedding(self, item_id: UUID) -> Any | None: ...
    async def items_without_embedding(self, limit: int) -> list[Item]: ...
    async def save_embeddings(self, embeddings: Mapping[UUID, list[float]]) -> None: ...
    async def search_embedding(self, text: str) -> Any | None: ...
    async def want_search(self, text: str, kept: int) -> bool:
        """True if no job works on this text yet."""

    async def save_search(self, text: str, embedding: list[float]) -> None: ...
    async def forget_search(self, text: str) -> None: ...

    # Files
    async def add_upload(self, file_name: str, name: str, data: bytes, kept: int) -> UUID: ...
    async def count_waiting_uploads(self) -> int: ...
    async def upload(self, upload_id: UUID) -> Upload | None: ...
    async def upload_data(self, upload_id: UUID) -> tuple[str, bytes] | None:
        """The name for the source and the file, while it waits to be read."""

    async def finish_upload(self, upload_id: UUID, source: str | None, added: int, error: str | None) -> bool: ...

    # Briefings
    async def count_briefings(self) -> int: ...
    async def add_briefing(self, hours: int, max_stories: int, use_ai: bool, actor: str) -> UUID: ...
    async def briefing(self, briefing_id: UUID) -> Briefing | None: ...
    async def briefings(self, before: UUID | None, limit: int) -> list[BriefingInfo]: ...
    async def revise_briefing(self, briefing_id: UUID, run: int, note: str) -> int | None:
        """The new run number, or None if this version is not waiting for a review."""

    async def close_briefing(self, briefing_id: UUID, run: int, status: BriefingStatus, actor: str) -> bool: ...
    async def finish_briefing(
        self, briefing_id: UUID, run: int, status: BriefingStatus, content: Mapping[str, Any] | None, error: str | None
    ) -> bool:
        """Without content, the earlier version stays."""

    async def delete_briefing(self, briefing_id: UUID) -> bool: ...


class DeskUnit(Protocol):
    @property
    def store(self) -> DeskStore: ...
    @property
    def jobs(self) -> JobQueue: ...


class DeskUnits(Protocol):
    def __call__(self, org_id: UUID) -> AbstractAsyncContextManager[DeskUnit]: ...
