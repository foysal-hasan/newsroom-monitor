"""Groups items about the same event. Items that have a story keep it, so stories stay stable."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from datetime import timedelta
from uuid import UUID

from .develop import by_time, developments
from .items import Item, Summary
from .text import normal, terms

THRESHOLD = 0.25
WINDOW = timedelta(hours=96)
MAX_STORY_ITEMS = 200
COPY = 0.6  # share of equal three-word pieces that makes two texts copies


class Clusterer:
    """Compares items by their words. Rare words count more, and title words count twice."""

    def __init__(self, items: Sequence[Item]):
        bags = {item.id: Counter(terms(item.title)) + Counter(terms(item.text)) for item in items}
        frequency = Counter(word for bag in bags.values() for word in bag)
        self._rarity = {word: math.log((len(items) + 1) / (n + 0.5)) for word, n in frequency.items()}
        self._vectors = {item_id: self._unit(bag) for item_id, bag in bags.items()}
        self._places: defaultdict[str, list[tuple[UUID, float]]] = defaultdict(list)
        for item_id, vector in self._vectors.items():
            for word, weight in vector.items():
                self._places[word].append((item_id, weight))
        self._story_of: dict[UUID, UUID] = {}
        self._members: defaultdict[UUID, list[Item]] = defaultdict(list)
        for item in items:
            if item.story_id is not None:
                self.add(item, item.story_id)

    def _unit(self, bag: Counter[str]) -> dict[str, float]:
        weights = {word: (1 + math.log(n)) * self._rarity[word] for word, n in bag.items()}
        size = math.sqrt(sum(w * w for w in weights.values())) or 1.0
        return {word: w / size for word, w in weights.items()}

    def similar(self, item: Item) -> dict[UUID, float]:
        """Similarity with every item that shares a word with this one."""
        found: defaultdict[UUID, float] = defaultdict(float)
        for word, weight in self._vectors[item.id].items():
            for other, other_weight in self._places[word]:
                found[other] += weight * other_weight
        return found

    def best(self, item: Item, full: Collection[UUID] = ()) -> UUID | None:
        """The best story within the time window. The closest and the average similarity count equally, so one
        odd item cannot pull two events together."""
        similar, best, top = self.similar(item), None, 0.0
        stories = dict.fromkeys(self._story_of[i] for i in self._members_among(similar))
        for story in stories:
            members = self._members[story]
            if story in full or len(members) >= MAX_STORY_ITEMS:
                continue
            near = [similar.get(m.id, 0.0) for m in members if abs(item.published - m.published) <= WINDOW]
            if near and (score := (max(near) + sum(near) / len(near)) / 2) > top:
                best, top = story, score
        return best if top >= THRESHOLD else None

    def _members_among(self, ids: Mapping[UUID, float]) -> list[UUID]:
        return [i for i in ids if i in self._story_of]

    def add(self, item: Item, story: UUID) -> None:
        self._story_of[item.id] = story
        self._members[story].append(item)


def independent_texts(items: Sequence[Item]) -> int:
    """Texts that are left when near copies count once, such as one agency text on ten sites."""
    kept: list[set[tuple[str, ...]]] = []
    for item in items:
        found = normal(item.summary or item.title).split()
        pieces = {tuple(found[i : i + 3]) for i in range(max(1, len(found) - 2))}
        if not any(len(pieces & other) / len(pieces | other) >= COPY for other in kept):
            kept.append(pieces)
    return len(kept)


def summarize(items: Sequence[Item], watch: Sequence[str]) -> tuple[Summary, dict[UUID, list[dict[str, str]]]]:
    """The summary of a story and the developments of each item, as plain JSON."""
    ordered, found = by_time(items), developments(items)
    summary = Summary(
        title=ordered[-1].title, first_at=ordered[0].published, latest_at=ordered[-1].published,
        item_count=len(ordered), sources=sorted({i.source for i in ordered}),
        independent_texts=independent_texts(ordered), development_count=sum(map(len, found.values())),
        unseen=sum(len(found[i.id]) for i in ordered if not i.seen), watch_hits=watch_hits(ordered, watch),
    )
    return summary, {key: [{"kind": d.kind, "message": d.message} for d in news] for key, news in found.items()}


def watch_hits(items: Sequence[Item], watch: Sequence[str]) -> list[str]:
    """Watched terms that are in the story as whole words."""
    text = " ".join(i.text for i in items)
    return [term for term in watch if re.search(rf"(?<!\w){re.escape(term)}(?!\w)", text, re.I)]
