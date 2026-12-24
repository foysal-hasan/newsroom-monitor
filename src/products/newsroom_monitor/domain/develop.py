"""What each new item adds to a story: changed figures, new stages and new names. And where sources disagree."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import islice
from uuid import UUID

from .items import Development, Item
from .lexicon import DAYS, GROUPS, MONTHS, STATUS
from .text import NUMBER, STOP, normal, number, numbers, sentences, stem, words

NEAR = 80  # characters around a figure or a stage word that decide what it means
MAX_NUMBERS, MAX_FIGURES, MAX_NAMES = 200, 40, 30  # per item
_GROUPS = {stem(word) for word in GROUPS}
_CALENDAR = {*DAYS, *MONTHS}
_MONTH = "|".join(MONTHS)
_STATUS = re.compile(rf"\b({'|'.join(STATUS)})\b", re.I)
_NEGATED = re.compile(r"\b(?:no|not|never|yet to|without|if)\s+(?:\w+\s+){0,2}$", re.I)
_NAME = re.compile(r"\b[A-Z][a-z]+(?:[ -](?:(?:of|the|de|von) )?[A-Z][a-z]+)*\b")
_DATE_AFTER = re.compile(rf"\s*(?:{_MONTH})\b|:\d|\s*[ap]\.?m\b|(?:st|nd|rd|th)\b", re.I)
_DATE_BEFORE = re.compile(rf"\b(?:{_MONTH})\.? $|\d:$", re.I)
_YEAR = re.compile(r"(?:19|20)\d\d")
_CLAUSE_END = re.compile(r"[.,;:!?()]")


@dataclass(frozen=True)
class Figure:
    value: str  # in one form, so "1.2 million" and "1,200,000" are equal
    label: str  # what is counted, in the words of the text
    phrase: str  # the figure with the words after it


def figures(text: str) -> dict[str, Figure]:
    """Figures by what they count: "14 people injured" has the key "peopl injur" and the value "14"."""
    found: dict[str, Figure] = {}
    for match in islice(NUMBER.finditer(text), MAX_NUMBERS):
        if len(found) == MAX_FIGURES:
            break
        before, after = text[max(0, match.start() - NEAR) : match.start()], text[match.end() : match.end() + NEAR]
        if match[0].lower() == "one" or _YEAR.fullmatch(match[0].strip()):
            continue
        if _DATE_AFTER.match(after) or _DATE_BEFORE.search(before):
            continue
        near = _CLAUSE_END.split(after, maxsplit=1)[0].split()[:5]
        nouns = [w for w in words(" ".join(near)) if w not in STOP and not w.isdigit()]
        value, sign = number(match), before[-1:] if before[-1:] in ("$", "€", "£") else ""
        if not nouns:
            if sign or value.endswith("%"):  # As in "the cost rose to $4 million." It is news, but of what is unknown.
                found.setdefault(f"= {sign}{value}", Figure(sign + value, "", f"{sign}{match[0].strip()}"))
            continue
        nouns = nouns[: 2 if stem(nouns[0]) in _GROUPS else 1]
        unit = "%" if value.endswith("%") else "$" if sign else ""
        figure = Figure(sign + value, " ".join(nouns), f"{sign}{match[0].strip()} {' '.join(near)}")
        found.setdefault(unit + " ".join(map(stem, nouns)), figure)
    return found


def names(item: Item) -> set[str]:
    """Capitalised names in the summary. A single capitalised word that opens a sentence is ignored."""
    found: set[str] = set()
    for sentence in sentences(item.summary or item.title):
        for match in _NAME.finditer(sentence):
            name = match[0]
            if match.start() <= 1:
                first, _, rest = name.partition(" ")
                name = rest if first.lower() in STOP or not rest else name
            if name and name.lower() not in _CALENDAR and name.lower() not in STOP:
                found.add(name)
            if len(found) == MAX_NAMES:
                return found
    return found


def statuses(text: str) -> dict[str, str]:
    """Stage words. "Was not injured" and "if approved" do not count."""
    return {
        stem(match[1].lower()): match[1].lower() for match in _STATUS.finditer(text)
        if not _NEGATED.search(text[max(0, match.start() - NEAR) : match.start()])
    }


def by_time(items: Sequence[Item]) -> list[Item]:
    return sorted(items, key=lambda i: (i.published, i.id))


def developments(items: Sequence[Item]) -> dict[UUID, list[Development]]:
    """Compare each item with everything earlier in its story. The first item is where it starts."""
    out: dict[UUID, list[Development]] = {}
    known_figures: dict[str, list[str]] = {}
    known_statuses: set[str] = set()
    known_numbers: set[str] = set()
    known_text = " "
    for place, item in enumerate(by_time(items)):
        found, stages, who = figures(item.text), statuses(item.text), names(item)
        news: list[Development] = []
        if place:
            for key, figure in found.items():
                old = known_figures.get(key)
                if old and figure.value not in old:
                    change = f"from {old[-1]} to {figure.value}"
                    news.append(Development("figure", f"Figure changed {change}: {figure.phrase}"))
                elif not old and figure.value.lstrip("$€£") not in known_numbers:
                    news.append(Development("figure", f"New figure: {figure.phrase}"))
            news += [Development("status", f"New stage: {w}") for key, w in stages.items() if key not in known_statuses]
            news += [
                Development("name", f"New name: {name}") for name in sorted(who)
                if f" {normal(name)} " not in known_text and not any(name != other and name in other for other in who)
            ]
        out[item.id] = news
        for key, figure in found.items():
            known_figures.setdefault(key, []).append(figure.value)
        known_statuses |= set(stages)
        known_numbers |= numbers(item.text)
        known_text += normal(item.text) + " "
    return out


@dataclass(frozen=True)
class Report:
    source: str
    value: str
    item_id: UUID
    published: datetime


@dataclass(frozen=True)
class Disagreement:
    label: str
    reports: Sequence[Report]


def disagreements(items: Sequence[Item]) -> list[Disagreement]:
    """Figures on which the latest report of each source differs."""
    latest: dict[str, dict[str, Report]] = {}
    labels: dict[str, str] = {}
    for item in by_time(items):
        for key, figure in figures(item.text).items():
            labels.setdefault(key, figure.label)
            latest.setdefault(key, {})[item.source] = Report(item.source, figure.value, item.id, item.published)
    return [
        Disagreement(labels[key], list(by_source.values())) for key, by_source in latest.items()
        if len({report.value for report in by_source.values()}) > 1
    ]
