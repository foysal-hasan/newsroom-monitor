"""Reading and correcting stories, the watch list, and search."""

from __future__ import annotations

import asyncio
import math
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from enum import StrEnum
from typing import Literal
from uuid import UUID

from foundation.application.ports import Embedder
from foundation.domain.errors import Conflict, InvalidInput, LimitReached, NotFound
from products.newsroom_monitor.domain.cluster import MAX_STORY_ITEMS, Clusterer
from products.newsroom_monitor.domain.develop import Disagreement, disagreements
from products.newsroom_monitor.domain.items import Item, Story, StoryStatus, WatchTerm
from products.newsroom_monitor.domain.text import terms

from .ports import DeskStore, DeskUnits, WordMatch
from .sorting import WATCH_JOB, recompute

SEARCH_JOB = "newsroom_monitor.search"
RELATED_WORDS, RELATED_MEANING = 0.12, 0.75
SEARCH_MEANING = 0.55  # Below this, matches by meaning are mostly noise.
RELATED_SHOWN, RELATED_NEAREST = 5, 20
RELATED_DAYS, RELATED_ITEMS = timedelta(days=30), 1000
SEARCHED_ITEMS, KEPT_SEARCHES = 2000, 200
MAX_WATCH = 50
NO_STORY = "There is no such story."
CHANGED = "This story changed. Look at it again first."


class Meaning(StrEnum):
    USED = "used"
    PENDING = "pending"  # A job is working on this search. Ask again in a moment.


type FoundBy = Literal["words", "meaning"]


@dataclass(frozen=True)
class Hit:
    item: Item
    found_by: list[FoundBy]


@dataclass(frozen=True)
class RelatedStory:
    id: UUID
    title: str
    words: float | None = None
    meaning: float | None = None


@dataclass(frozen=True)
class OpenStory:
    story: Story
    items: Sequence[Item]
    disagreements: Sequence[Disagreement]


class Desk:
    def __init__(self, units: DeskUnits, embedder: Embedder):
        self._units, self._embedder = units, embedder

    async def stories(
        self, org_id: UUID, view: str, query: str, before: UUID | None, limit: int
    ) -> list[Story]:
        status = StoryStatus(view) if view in set(StoryStatus) else None
        async with self._units(org_id) as unit:
            return await unit.store.stories(status, view == "all", query.strip(), before, limit)

    async def open(self, org_id: UUID, story_id: UUID) -> OpenStory:
        async with self._units(org_id) as unit:
            story, items = await _find(unit.store, story_id), await unit.store.story_items(story_id)
        return OpenStory(story, items, await asyncio.to_thread(disagreements, items))

    async def mark_seen(self, org_id: UUID, story_id: UUID, version: int) -> None:
        """Only what the editor saw: items that came later stay unseen."""
        async with self._units(org_id) as unit:
            await unit.store.lock()
            await _find(unit.store, story_id)
            if not await unit.store.mark_seen(story_id, version):
                raise Conflict(CHANGED)

    async def set_status(self, org_id: UUID, story_id: UUID, version: int, status: StoryStatus) -> None:
        async with self._units(org_id) as unit:
            await _find(unit.store, story_id)
            if not await unit.store.set_status(story_id, version, status):
                raise Conflict(CHANGED)

    async def merge(self, org_id: UUID, story_id: UUID, into: UUID) -> None:
        if story_id == into:
            raise InvalidInput("Choose two different stories.")
        async with self._units(org_id) as unit:
            await unit.store.lock()
            one, other = await _find(unit.store, story_id), await _find(unit.store, into)
            if one.item_count + other.item_count > MAX_STORY_ITEMS:
                raise InvalidInput(f"A story can have at most {MAX_STORY_ITEMS} items.")
            await unit.store.move_items(story_id, into)
            await recompute(unit, [into])

    async def split(self, org_id: UUID, story_id: UUID, item_id: UUID) -> UUID:
        """Move one item to a story of its own."""
        async with self._units(org_id) as unit:
            await unit.store.lock()
            await _find(unit.store, story_id)
            item = (await unit.store.items([item_id])).get(item_id)
            if item is None:
                raise NotFound("There is no such item.")
            if item.story_id != story_id:
                raise Conflict("This item is in another story now.")
            if len(await unit.store.story_items(story_id)) < 2:
                raise InvalidInput("This is the only item in its story.")
            new = await unit.store.new_story()
            await unit.store.assign({item_id: new})
            await recompute(unit, [story_id, new])
        return new

    async def related(self, org_id: UUID, story_id: UUID) -> list[RelatedStory]:
        """Stories that may be about the same event. An editor decides whether to merge them."""
        async with self._units(org_id) as unit:
            story = await _find(unit.store, story_id)
            mine = await unit.store.story_items(story_id)
            others = await unit.store.sorted_items(
                story.first_at - RELATED_DAYS, story.latest_at + RELATED_DAYS, RELATED_ITEMS, except_story=story_id
            )
            vector = await unit.store.item_embedding(mine[-1].id)
            near = await unit.store.nearest(vector, RELATED_NEAREST) if vector is not None else []
            known = {i.id: i for i in others} | await unit.store.items([i for i, _ in near])
        by_words = await asyncio.to_thread(_word_similarity, mine, others)
        found: dict[UUID, RelatedStory] = {}
        for item_id, score in by_words.items():
            if score >= RELATED_WORDS:
                _note(found, known[item_id], words=score)
        for item_id, score in near:
            if score >= RELATED_MEANING and item_id in known and known[item_id].story_id != story_id:
                _note(found, known[item_id], meaning=score)
        return sorted(found.values(), key=lambda r: -((r.words or 0) + (r.meaning or 0)))[:RELATED_SHOWN]

    # Watch list

    async def watch(self, org_id: UUID) -> list[WatchTerm]:
        async with self._units(org_id) as unit:
            return await unit.store.watch()

    async def add_watch(self, org_id: UUID, term: str) -> list[WatchTerm]:
        term = " ".join(term.split())
        if len(term) < 2:
            raise InvalidInput("A watched term needs at least 2 characters.")
        async with self._units(org_id) as unit:
            await unit.store.lock()
            if await unit.store.add_watch(term):
                await unit.jobs.add(WATCH_JOB, {}, org_id)
            watched = await unit.store.watch()
            if len(watched) > MAX_WATCH:
                raise LimitReached(f"You can watch up to {MAX_WATCH} terms. Remove one first.")
        return watched

    async def remove_watch(self, org_id: UUID, term_id: UUID) -> None:
        async with self._units(org_id) as unit:
            if not await unit.store.remove_watch(term_id):
                raise NotFound("There is no such term on the watch list.")
            await unit.jobs.add(WATCH_JOB, {}, org_id)

    # Search

    async def search(self, org_id: UUID, query: str, limit: int) -> tuple[list[Hit], Meaning]:
        """Words at once, and meaning as soon as a job has prepared the search. Both rankings are merged by
        position, because their scores cannot be compared."""
        text = " ".join(query.lower().split())
        if not text:
            raise InvalidInput("Type something to search for.")
        async with self._units(org_id) as unit:
            words = sorted(set(terms(text)))
            by_words = _rank(await unit.store.word_matches(words, SEARCHED_ITEMS), await unit.store.count_items())
            vector, near = await unit.store.search_embedding(text), []
            if vector is not None:
                near = await unit.store.nearest(vector, limit)
            elif await unit.store.want_search(text, KEPT_SEARCHES):
                await unit.jobs.add(SEARCH_JOB, {"text": text}, org_id)
            rankings: list[tuple[FoundBy, list[UUID]]] = [
                ("words", by_words[:limit]), ("meaning", [i for i, score in near if score >= SEARCH_MEANING])
            ]
            points: defaultdict[UUID, float] = defaultdict(float)
            for _, ranking in rankings:
                for place, item_id in enumerate(ranking):
                    points[item_id] += 1 / (60 + place)
            best = sorted(points, key=lambda i: -points[i])[:limit]
            items = await unit.store.items(best)
        hits = [Hit(items[i], [name for name, ids in rankings if i in ids]) for i in best if i in items]
        return hits, Meaning.PENDING if vector is None else Meaning.USED

    async def embed_search(self, org_id: UUID, text: str) -> None:
        [vector] = await self._embedder.embed([text])
        async with self._units(org_id) as unit:
            await unit.store.save_search(text, vector)

    async def give_up_search(self, org_id: UUID, text: str) -> None:
        """The next search for this text starts a new job."""
        async with self._units(org_id) as unit:
            await unit.store.forget_search(text)


async def _find(store: DeskStore, story_id: UUID) -> Story:
    story = await store.story(story_id)
    if story is None:
        raise NotFound(NO_STORY)
    return story


def _word_similarity(mine: Sequence[Item], others: Sequence[Item]) -> dict[UUID, float]:
    clusterer, best = Clusterer([*mine, *others]), dict[UUID, float]()
    theirs = {item.id for item in others}
    for item in mine:
        for other, score in clusterer.similar(item).items():
            if other in theirs and score > best.get(other, 0):
                best[other] = score
    return best


def _note(
    found: dict[UUID, RelatedStory], item: Item, words: float | None = None, meaning: float | None = None
) -> None:
    if item.story_id is None:
        return
    row = found.setdefault(item.story_id, RelatedStory(item.story_id, item.title))
    if words is not None:
        found[item.story_id] = replace(row, words=round(max(words, row.words or 0), 2))
    if meaning is not None:
        found[item.story_id] = replace(row, meaning=round(max(meaning, row.meaning or 0), 2))


def _rank(matches: Sequence[WordMatch], total: int) -> list[UUID]:
    """Rare words count more than common ones, and short items more than long ones."""
    counts = {m.id: Counter(m.found) for m in matches}
    frequency = Counter(word for found in counts.values() for word in found)
    rarity = {word: math.log((total + 1) / (n + 0.5)) for word, n in frequency.items()}
    scores = {
        m.id: sum((1 + math.log(n)) * rarity[w] for w, n in counts[m.id].items()) / math.sqrt(m.length) for m in matches
    }
    return sorted(scores, key=lambda i: (-scores[i], i))
