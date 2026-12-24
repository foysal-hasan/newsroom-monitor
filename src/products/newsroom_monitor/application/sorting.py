"""The background job that puts new items into stories and prepares search by meaning."""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Iterable, Mapping, Sequence
from uuid import UUID

from foundation.application.ports import Embedder
from products.newsroom_monitor.domain.cluster import (
    MAX_STORY_ITEMS,
    WINDOW,
    Clusterer,
    summarize,
    watch_hits,
)
from products.newsroom_monitor.domain.items import Item

from .ports import DeskUnit, DeskUnits

SORT_JOB, WATCH_JOB = "newsroom_monitor.sort", "newsroom_monitor.watch"
BATCH = 200
NEIGHBOURS = 5000
EMBED_BATCH = 64


class Sorting:
    def __init__(self, units: DeskUnits, embedder: Embedder):
        self._units, self._embedder = units, embedder

    async def sort(self, org_id: UUID) -> None:
        """Safe to repeat: only items without a story and without an embedding are left to do."""
        while await self._sort_batch(org_id):
            pass
        while await self._embed_batch(org_id):
            pass

    async def _sort_batch(self, org_id: UUID) -> bool:
        async with self._units(org_id) as unit:
            await unit.store.lock()
            fresh = await unit.store.unsorted_items(BATCH)
            if not fresh:
                return False
            around = await unit.store.sorted_items(
                fresh[0].published - WINDOW, fresh[-1].published + WINDOW, NEIGHBOURS
            )
            full = await unit.store.full_stories(MAX_STORY_ITEMS)
            earlier = await unit.store.stories_of_earlier_versions([i.id for i in fresh])
            groups = await asyncio.to_thread(_group, around, fresh, full, earlier)
            assigned: dict[UUID, UUID] = {}
            touched = []
            for story_id, items in groups:
                target = story_id or await unit.store.new_story()
                touched.append(target)
                assigned |= {item.id: target for item in items}
            await unit.store.assign(assigned)
            await recompute(unit, touched)
            await unit.store.reopen(list(assigned))
        return True

    async def _embed_batch(self, org_id: UUID) -> bool:
        async with self._units(org_id) as unit:
            waiting = await unit.store.items_without_embedding(EMBED_BATCH)
        if not waiting:
            return False
        vectors = await self._embedder.embed([item.text for item in waiting])
        async with self._units(org_id) as unit:
            await unit.store.save_embeddings({i.id: v for i, v in zip(waiting, vectors, strict=True)})
        return True

    async def find_watched(self, org_id: UUID) -> None:
        """After a change of the watch list."""
        last = None
        while True:
            async with self._units(org_id) as unit:
                await unit.store.lock()
                stories = await unit.store.stories_after(last, BATCH)
                if not stories:
                    return
                terms = [w.term for w in await unit.store.watch()]
                items = {story: await unit.store.story_items(story) for story in stories}
                hits = await asyncio.to_thread(_find_terms, items, terms)
                await unit.store.save_watch_hits(hits)
            last = stories[-1]


async def recompute(unit: DeskUnit, stories: Iterable[UUID]) -> None:
    """From scratch, so late items and corrections give the right result."""
    terms = [w.term for w in await unit.store.watch()]
    for story_id in stories:
        items = await unit.store.story_items(story_id)
        summary, developments = await asyncio.to_thread(summarize, items, terms)
        await unit.store.save_summary(story_id, summary, developments)


def _find_terms(stories: Mapping[UUID, Sequence[Item]], terms: Sequence[str]) -> dict[UUID, list[str]]:
    return {story: watch_hits(items, terms) for story, items in stories.items()}


def _group(
    around: Sequence[Item], fresh: Sequence[Item], full: Collection[UUID], earlier: Mapping[UUID, UUID]
) -> list[tuple[UUID | None, list[Item]]]:
    """New items by story. A new version stays with the version before it, however old that is. A group without a
    story becomes a new one."""
    clusterer = Clusterer([*around, *fresh])
    existing = {*(item.story_id for item in around), *earlier.values()}
    groups: dict[UUID, list[Item]] = {}
    for item in fresh:
        known = earlier.get(item.id)
        # The id of its first item stands for a new story.
        story = known if known and known not in full else clusterer.best(item, full) or item.id
        clusterer.add(item, story)
        groups.setdefault(story, []).append(item)
    return [(story if story in existing else None, items) for story, items in groups.items()]
