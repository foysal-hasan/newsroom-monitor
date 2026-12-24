import base64
import json
import time
from datetime import UTC, datetime, timedelta
from itertools import combinations
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from foundation.domain.errors import InvalidInput
from products.newsroom_monitor.domain.briefing import Line, Reply, StoryLines, check_line, content, render, verify
from products.newsroom_monitor.domain.cluster import Clusterer, independent_texts, summarize, watch_hits
from products.newsroom_monitor.domain.develop import developments, disagreements, figures, statuses
from products.newsroom_monitor.domain.feeds import MAX_ENTRIES, parse_date, read_feed
from products.newsroom_monitor.domain.intake import Known, OldStory, make_room, new_items
from products.newsroom_monitor.domain.items import Entry, Item, Story, StoryStatus
from products.newsroom_monitor.module import DATA

T0 = datetime(2026, 5, 4, 8, tzinfo=UTC)


def item(n: int, summary: str, source: str = "A", hours: float = 0, title: str = "Fire at mill") -> Item:
    return Item(UUID(int=n), source, title, summary, "", T0 + timedelta(hours=hours))


def read(data: bytes) -> dict[str, Any]:
    return read_feed(base64.b64encode(data).decode())


# Feeds


def test_rss_and_atom() -> None:
    wire = read((DATA / "day1-coastline-wire.xml").read_bytes())
    assert wire["title"] == "Coastline Wire" and all(e["url"].startswith("https://") for e in wire["entries"])
    post = read((DATA / "day1-lathen-harbour-post.xml").read_bytes())
    fire = next(e for e in post["entries"] if "Fire breaks out" in e["title"])
    assert "<p>" not in fire["summary"] and fire["published"] == "2026-05-04T06:10:00+00:00"


BOMB = (
    b'<?xml version="1.0"%s?><!DOCTYPE x [<!ENTITY a "aaaaaaaaaa">'
    + b"".join(b'<!ENTITY %c "%s">' % (98 + n, b"&%c;" % (97 + n) * 10) for n in range(9))
    + b"]><rss><channel><title>&j;</title></channel></rss>"
)


@pytest.mark.parametrize("data", [
    b"", b"<html></html>", b"not xml", b"<rss>", "<rss/>".encode("utf-16"), BOMB.replace(b"%s", b"", 1),
    b"<!DOCTYPE x [<!ENTITY a 'b'>]><rss/>", b"<!doctype rss><rss/>",
    b"<!DOCTYPE x SYSTEM 'http://127.0.0.1/x.dtd'><rss/>",
    b'<!DOCTYPE x [<!ENTITY a SYSTEM "file:///etc/passwd">]><rss><channel><title>&a;</title></channel></rss>',
    b"<rss><channel><title>&undefined;</title></channel></rss>", b'<?xml version="1.0" encoding="nonsense"?><rss/>',
])
def test_bad_feeds_are_refused(data: bytes) -> None:
    started = time.process_time()
    with pytest.raises(InvalidInput):
        read(data)
    assert time.process_time() - started < 0.5


def test_a_web_page_is_named_as_the_mistake() -> None:
    for page in (b"<!doctype html><html><p>News</html>", b"\n<html lang='en'></html>"):
        with pytest.raises(InvalidInput, match="web page"):
            read(page)


def test_entities_hidden_by_an_unusual_encoding_are_refused_too() -> None:
    """In EBCDIC the bytes of "<!DOCTYPE" look different, so only the parser can see them."""
    text = BOMB.replace(b"%s", b' encoding="cp037"', 1).decode()
    data = text.encode("cp037")
    assert b"DOCTYPE" not in data
    with pytest.raises(InvalidInput):
        read(data)


def test_unsafe_links_and_scripts_are_removed() -> None:
    [entry] = read(
        b"<rss><channel><item><title>A</title><link>javascript:alert(1)</link><description>&lt;script&gt;bad()"
        b"&lt;/script&gt;ok &amp;lt; 5&lt;style&gt;never closed</description></item></channel></rss>"
    )["entries"]
    assert entry["url"] == "" and entry["summary"] == "ok < 5" and entry["guid"] == "A"


@pytest.mark.parametrize("unit", ["<script>", "<a ", "<style></script>", "&lt;", "</script", " .", "&amp;"])
def test_hostile_markup_is_read_quickly(unit: str) -> None:
    text = (unit * 100_000)[:1_000_000].replace("&", "&amp;").replace("<", "&lt;")
    started = time.process_time()
    read(f"<rss><channel><item><title>A</title><description>{text}</description></item></channel></rss>".encode())
    assert time.process_time() - started < 1


def test_only_the_newest_entries_are_kept() -> None:
    rows = (f"<item><title>N{n}</title><pubDate>2026-01-01T00:00:{n % 60:02}Z</pubDate></item>" for n in range(500))
    body = "".join(rows)
    found = read(f"<rss><channel>{body}<item><title>No date</title></item></channel></rss>".encode())["entries"]
    assert len(found) == MAX_ENTRIES and found[0]["title"] == "No date" and found[1]["published"].endswith("59+00:00")


def test_dates() -> None:
    assert parse_date("2026-05-04T08:00:00+02:00") == datetime(2026, 5, 4, 6, tzinfo=UTC)
    assert parse_date("Mon, 04 May 2026 08:00:00 GMT") == T0
    assert parse_date("soon") is None and parse_date("0001-01-01T00:00:00+23:00") is None


# New items


def entry(guid: str, summary: str, hours: float | None = 0) -> Entry:
    return Entry(guid, "Mill fire", summary, "", None if hours is None else T0 + timedelta(hours=hours))


def test_changed_text_becomes_a_revision_and_known_text_is_skipped() -> None:
    now = T0 + timedelta(days=1)
    first = new_items([entry("x", "Two hurt."), entry("x", "Two hurt."), entry("y", "Future", 99)], {}, now)
    assert [i.guid for i in first] == ["x", "y"] and first[1].published == now
    known = {"x": [Known(first[0].digest, 1, first[0].published)]}
    [changed] = new_items([entry("x", "Two hurt."), entry("x", "Three hurt.")], known, now)
    assert changed.revision == 2 and changed.published == now  # The text changed but the date did not.


def test_a_full_desk_replaces_its_oldest_stories_and_they_do_not_return() -> None:
    now = T0 + timedelta(days=9)
    old = [OldStory(UUID(int=1), 2, T0), OldStory(UUID(int=2), 1, T0 + timedelta(hours=5))]
    fresh = new_items([entry("a", "A", 1), entry("b", "B", 6), entry("c", "C", -9)], {}, now)
    kept, removed = make_room(fresh, 0, old)
    assert [i.guid for i in kept] == ["b", "a"] and removed == [UUID(int=1)]
    assert make_room(fresh, 0, []) == ([], [])
    assert new_items([entry("a", "A", 1), entry("d", "D", 2)], {}, now, T0 + timedelta(hours=1))[0].guid == "d"


# Developments


def test_figures_skip_dates_and_times() -> None:
    found = figures("On 4 May at 10:30, 14 people were injured and $2 million damage was done in 2026.")
    assert {key: f.value for key, f in found.items()} == {"peopl injur": "14", "$damag": "$2000000"}


def test_an_amount_at_the_end_of_a_sentence_is_news_but_is_not_compared() -> None:
    items = [item(1, "Repairs cost $3 million."), item(2, "The cost rose to $4 million, up 33%.", "B", 1)]
    assert [d.message for d in developments(items)[items[1].id]] == ["New figure: $4 million", "New figure: 33%"]
    assert disagreements(items) == []


def test_stage_words_ignore_negation_and_conditions() -> None:
    assert statuses("No one was injured. It may go ahead if approved.") == {}
    assert "injured" in statuses("Two were injured.").values()


def test_developments_are_only_what_is_new() -> None:
    items = [
        item(1, "Two people were injured at the mill."), item(2, "Two people were injured at the mill.", "B", 1),
        item(3, "Police said five people were injured. Inspector Ada Moss arrested a man.", "B", 2),
    ]
    found = developments(items)
    assert [bool(found[i.id]) for i in items] == [False, False, True]
    text = " | ".join(d.message for d in found[items[2].id])
    assert "changed from 2 to 5" in text and "arrested" in text and "Ada Moss" in text
    again = [item(1, "He faces questions over expenses of $18,000."), item(2, "He spent $18,000 of money.", "B", 1)]
    assert not any(developments(again).values())


def test_disagreements_use_the_latest_report_of_each_source() -> None:
    items = [item(1, "20 homes burned."), item(2, "35 homes burned.", "B", 1), item(3, "35 homes burned.", "A", 2)]
    assert disagreements(items) == []
    assert {r.value for r in disagreements(items[:2])[0].reports} == {"20", "35"}


def test_copied_text_counts_once() -> None:
    text = "A fire broke out at the mill early on Monday and crews are there now."
    other = item(3, "Something different was written by this other reporter.", "C")
    assert independent_texts([item(1, text), item(2, text, "B"), other]) == 2


def test_watched_terms_are_whole_words() -> None:
    items = [item(1, "The Alder Lane school won.")]
    assert watch_hits(items, ["alder lane", "Ald", "won.", "C++"]) == ["alder lane", "won."]


def test_grouping_and_developments_on_labelled_items() -> None:
    """35 invented items in 13 stories. They were labelled before the first run of the first version."""
    rows = json.loads((Path(__file__).parents[1] / "newsroom_monitor_items.json").read_text())["items"]
    items = [item(n, r["summary"], r["source"], r["hour"], r["title"]) for n, r in enumerate(rows, 1)]
    label = {i.id: r["story"] for i, r in zip(items, rows, strict=True)}
    clusterer, found = Clusterer(items), {}
    for i in sorted(items, key=lambda i: i.published):
        found[i.id] = clusterer.best(i) or i.id
        clusterer.add(i, found[i.id])

    def pairs(group: dict[UUID, Any]) -> set[tuple[UUID, UUID]]:
        return {(a, b) for a, b in combinations(sorted(group), 2) if group[a] == group[b]}

    def f1(true: set[Any], guessed: set[Any]) -> float:
        return 2 * len(true & guessed) / (len(true) + len(guessed))

    assert f1(pairs(label), pairs(found)) >= 0.95
    flagged = {
        key for story in set(label.values())
        for key, news in developments([i for i in items if label[i.id] == story]).items() if news
    }
    assert f1({i.id for i, r in zip(items, rows, strict=True) if r["develops"]}, flagged) >= 0.95


@pytest.mark.parametrize("unit", ["1 ", "1,", "One ", "Ab ", "arrested ", "no x ", "a", "$1 may ", "Ab-", ". "])
def test_hostile_items_are_compared_quickly(unit: str) -> None:
    items = [item(n, (unit * 5000)[: 5000 - n % 7], str(n), n / 10) for n in range(1, 201)]
    started = time.process_time()
    summarize(items, ["one", "ab"] * 25)
    clusterer = Clusterer(items)
    clusterer.best(items[0])
    assert time.process_time() - started < 12


# Briefings


def test_checks_on_a_sentence() -> None:
    summary = 'Two people were injured. "We are safe," said Ada Moss.'
    items = {1: {"source": "Wire", "title": "Mill fire", "summary": summary}}

    def problem(text: str, cited: tuple[int, ...] = (1,)) -> str:
        return check_line(Line(text=text, items=list(cited)), items)

    assert problem("Ada Moss said two people were injured.") == ""
    assert "numbers" in problem("Nine people were injured.")
    assert "name" in problem("The fire was seen by Bo Lund.")
    for invented in ("Officials of the UNFR saw it.", "It was seen by Élodie Årud.", "Firefighter McKay saw it."):
        assert "name" in problem(invented)
    assert "quotation" in problem('She said "we are doomed".')
    assert "not in this story" in problem("A fire.", (9,)) and "no item" in problem("A fire.", ())


def test_a_briefing_separates_withheld_sentences_and_escapes_feed_text() -> None:
    first = item(1, "20 homes burned.", title="<b>Fire</b> [x](http://evil.example)")
    items = [first, item(2, "35 homes burned.", "B", 1)]
    story = Story(
        "<b>Fire</b>", T0, T0, 2, ["A", "B"], 2, 1, 1, [], UUID(int=9), StoryStatus.OPEN, 1, 4
    )
    written = content(T0, 3, [(story, items, disagreements(items))])
    reply = Reply(stories=[
        StoryLines(story=1, lines=[Line(text="20 homes burned.", items=[1]), Line(text="99 homes burned.", items=[1])]),
        StoryLines(story=7, lines=[]),
    ])
    lines, withheld = verify(written["stories"], reply)
    text = render({**written, "lines": lines, "withheld": withheld}, approved=False)
    top, _, bottom = text.partition("## Withheld AI sentences")
    assert "NOT APPROVED" in top and "20 homes" in top and "99 homes" not in top and "99 homes" in bottom
    assert "<b>" not in text and "\\[x\\]" in text and "reports differ on “homes”" in top and len(withheld) == 2
    assert "Left out: 2 more stories" in top
    assert "NOT APPROVED" not in render(written, approved=True)
