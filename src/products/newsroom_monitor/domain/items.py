"""What the desk works with: feed entries, items, stories, sources and briefings."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID


@dataclass(frozen=True)
class Entry:
    """One entry of a feed, as it was read."""

    guid: str
    title: str
    summary: str
    url: str
    published: datetime | None


@dataclass(frozen=True)
class Feed:
    title: str
    entries: Sequence[Entry]


@dataclass(frozen=True)
class Development:
    kind: Literal["figure", "status", "name"]
    message: str


@dataclass(frozen=True)
class Item:
    """One version of one feed entry."""

    id: UUID
    source: str
    title: str
    summary: str
    url: str
    published: datetime
    story_id: UUID | None = None
    revision: int = 1
    seen: bool = False
    developments: Sequence[Development] = ()

    @property
    def text(self) -> str:
        return f"{self.title.rstrip('.')}. {self.summary}"


class StoryStatus(StrEnum):
    OPEN = "open"
    FOLLOWED = "followed"
    ARCHIVED = "archived"


@dataclass(frozen=True)
class Summary:
    """What the list of stories shows. It is calculated when the items of a story change."""

    title: str
    first_at: datetime
    latest_at: datetime
    item_count: int
    sources: Sequence[str]
    independent_texts: int
    development_count: int
    unseen: int
    watch_hits: Sequence[str]


@dataclass(frozen=True)
class Story(Summary):
    id: UUID
    status: StoryStatus
    version: int
    score: int

    @property
    def why(self) -> list[str]:
        """The parts of the score."""
        why = [f"{self.independent_texts} independent text{'s' if self.independent_texts > 1 else ''}"]
        why += [f"{self.unseen} unseen development{'s' if self.unseen > 1 else ''}"] if self.unseen else []
        why += [f"watch list: {', '.join(self.watch_hits)}"] if self.watch_hits else []
        why += ["followed"] if self.status is StoryStatus.FOLLOWED else []
        return why


@dataclass(frozen=True)
class Source:
    id: UUID
    name: str
    url: str  # Empty for a source that comes from files.
    run: int
    failures: int
    items: int
    latest: datetime | None
    last_checked: datetime | None
    last_error: str | None


@dataclass(frozen=True)
class WatchTerm:
    id: UUID
    term: str


class UploadStatus(StrEnum):
    WORKING = "working"
    READY = "ready"
    FAILED = "failed"


@dataclass(frozen=True)
class Upload:
    id: UUID
    file_name: str
    status: UploadStatus
    source: str | None
    added: int
    error: str | None


class BriefingStatus(StrEnum):
    WORKING = "working"
    REVIEW = "review"
    APPROVED = "approved"
    REJECTED = "rejected"
    FAILED = "failed"


@dataclass(frozen=True)
class BriefingInfo:
    id: UUID
    status: BriefingStatus
    use_ai: bool
    created_by: str
    created_at: datetime
    handled_by: str | None


@dataclass(frozen=True)
class Briefing(BriefingInfo):
    run: int
    hours: int
    max_stories: int
    note: str
    error: str | None  # why there is no AI summary, or why nothing was written
    content: Mapping[str, Any] = field(default_factory=dict)  # Empty until it is written for the first time.
