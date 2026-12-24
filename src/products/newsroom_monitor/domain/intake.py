"""Which entries of a feed are new, and which stories make room for them when the desk is full."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from .items import Entry
from .text import terms


@dataclass(frozen=True)
class Known:
    """A version of an entry that is stored already."""

    digest: str
    revision: int
    published: datetime


@dataclass(frozen=True)
class NewItem:
    guid: str
    digest: str
    revision: int
    title: str
    summary: str
    url: str
    published: datetime

    @property
    def terms(self) -> list[str]:
        """Title words count twice, because titles name the event."""
        return terms(f"{self.title} {self.title} {self.summary}")


@dataclass(frozen=True)
class OldStory:
    id: UUID
    items: int
    latest_at: datetime


def new_items(
    entries: Sequence[Entry], stored: Mapping[str, Sequence[Known]], now: datetime,
    removed_until: datetime | None = None,
) -> list[NewItem]:
    """Entries not seen before. Changed text of a known entry becomes a new revision. Entries up to `removed_until`
    were on the desk once and made room for newer ones."""
    versions = {guid: list(known) for guid, known in stored.items()}
    fresh = []
    for entry in entries:
        digest = hashlib.sha256(f"{entry.title}\n{entry.summary}".encode()).hexdigest()
        known = versions.setdefault(entry.guid, [])
        if not known and removed_until and entry.published and entry.published <= removed_until:
            continue
        if any(version.digest == digest for version in known):
            continue
        published = min(entry.published or now, now)  # A wrong clock cannot keep an item at the top.
        published = max(published, datetime(1970, 1, 1, tzinfo=UTC))
        if known and published <= max(version.published for version in known):
            published = now  # The publisher changed the text but not the date.
        revision = max((version.revision for version in known), default=0) + 1
        fresh.append(NewItem(entry.guid, digest, revision, entry.title, entry.summary, entry.url, published))
        known.append(Known(digest, revision, published))
    return fresh


def make_room(
    fresh: Sequence[NewItem], room: int, oldest_first: Sequence[OldStory]
) -> tuple[list[NewItem], list[UUID]]:
    """Newer items replace the oldest stories. An item that is older than everything it could replace is left out."""
    kept: list[NewItem] = []
    removed: list[UUID] = []
    candidates = list(oldest_first)
    for item in sorted(fresh, key=lambda i: i.published, reverse=True):
        while room <= 0 and candidates and candidates[0].latest_at < item.published:
            story = candidates.pop(0)
            removed.append(story.id)
            room += story.items
        if room <= 0:
            break
        kept.append(item)
        room -= 1
    return kept, removed
