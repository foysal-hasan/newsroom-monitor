import asyncio
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from foundation.domain.errors import InvalidInput, Unavailable
from foundation.infrastructure.jobs import MAX_ATTEMPTS
from foundation.infrastructure.web_fetch import Page, WebFetch
from tests.conftest import World
from tests.people import program_for

pytestmark = [pytest.mark.anyio, pytest.mark.integration]
BASE = "/api/v1/newsroom-monitor"
TABLES = ("sources", "stories", "items", "watch", "uploads", "briefings", "searches")
FEED = "https://a.example/feed"


def rss(*entries: tuple[str, str, str], title: str = "Test Feed", day: int = 4) -> bytes:
    body = "".join(
        f"<item><guid>{g}</guid><title>{t}</title><description>{d}</description>"
        f"<pubDate>2026-05-{day:02}T08:00:00Z</pubDate></item>" for g, t, d in entries
    )
    return f"<rss version='2.0'><channel><title>{title}</title>{body}</channel></rss>".encode()


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, bytes | Exception]]:
    """Pages by address, in place of the internet. The fetcher has tests of its own."""
    pages: dict[str, bytes | Exception] = {}

    async def get(_: WebFetch, url: str) -> Page:
        page = pages[url]
        if isinstance(page, Exception):
            raise page
        return Page(url, page)

    monkeypatch.setattr(WebFetch, "get", get)
    yield pages


async def ready(world: World, email: str = "sam@example.com") -> httpx.AsyncClient:
    client = await world.sign_up(email, email)
    assert (await client.post(f"{BASE}/files/sample")).status_code == 202
    await world.work()
    return client


async def stories(client: httpx.AsyncClient, **params: Any) -> list[dict[str, Any]]:
    return (await client.get(f"{BASE}/stories", params=params)).json()


async def find(client: httpx.AsyncClient, words: str) -> dict[str, Any]:
    story = next(s for s in await stories(client, view="all") if words in s["title"].lower())
    return (await client.get(f"{BASE}/stories/{story['id']}")).json()


async def run_due(world: World) -> None:
    """Let jobs run that wait for a later time."""
    async with world.services.database.transaction() as db:
        await db.execute("UPDATE jobs SET run_at = now() WHERE failed_at IS NULL")


async def age_feeds(world: World) -> None:
    async with world.services.database.transaction() as db:
        orgs = await (await db.execute("SELECT id FROM organizations")).fetchall()
    for org in orgs:
        async with world.services.database.transaction(org["id"]) as db:
            await db.execute("UPDATE newsroom_monitor_sources SET requested_at = now() - interval '1 hour'")


async def test_items_become_stories_with_developments(world: World) -> None:
    client = await ready(world)
    assert len(await stories(client)) == 4
    fire = await find(client, "warehouse fire")
    assert fire["item_count"] == 5 and fire["unseen"] > 0
    assert fire["why"][0] == f"{fire['independent_texts']} independent texts"
    assert {d["label"] for d in fire["disagreements"]} == {"homes", "people injured"}
    messages = [d["message"] for i in fire["items"] for d in i["developments"]]
    assert "New stage: arrested" in messages and "New name: Inspector Lena Orrick" in messages
    names = [s["name"] for s in (await client.get(f"{BASE}/sources")).json()]
    assert names == ["Coastline Wire", "Lathen Harbour Post", "Tidewater Radio News"]
    assert (await client.post(f"{BASE}/files/sample")).status_code == 202  # The same files add nothing.
    await world.work()
    assert (await find(client, "warehouse fire"))["item_count"] == 5


async def test_seen_and_status_need_the_version_that_was_read(world: World) -> None:
    client = await ready(world)
    fire = await find(client, "warehouse fire")
    url = f"{BASE}/stories/{fire['id']}"
    answers = await asyncio.gather(*(client.post(f"{url}/seen", json={"version": fire["version"]}) for _ in range(3)))
    assert sorted(r.status_code for r in answers) == [200, 409, 409]
    seen = (await client.get(url)).json()
    assert seen["unseen"] == 0 and all(i["seen"] for i in seen["items"])
    late = rss(("z", "Dunmore warehouse fire", "Six people were injured at the Dunmore warehouse on Quay Road."), day=5)
    await client.post(f"{BASE}/files", files=[("files", ("x.xml", late, "text/xml"))], data={"name": "Late News"})
    await world.work()
    after = (await client.get(url)).json()
    assert after["item_count"] == 6 and after["unseen"] > 0 and after["version"] > seen["version"]
    archived = await client.post(f"{url}/status", json={"version": after["version"], "status": "archived"})
    assert archived.json()["status"] == "archived" and fire["id"] not in [s["id"] for s in await stories(client)]
    assert [s["id"] for s in await stories(client, view="archived")] == [fire["id"]]
    assert (await client.post(f"{url}/status", json={"version": 1, "status": "open"})).status_code == 409


async def test_a_development_brings_an_archived_story_back(world: World) -> None:
    client = await ready(world)
    fire = await find(client, "warehouse fire")
    url = f"{BASE}/stories/{fire['id']}"

    async def add(number: int, title: str, text: str) -> str:
        data = rss((str(number), title, text), day=5)
        await client.post(f"{BASE}/files", files=[("files", ("x.xml", data, "text/xml"))], data={"name": f"N{number}"})
        await world.work()
        story = (await client.get(url)).json()
        assert story["item_count"] == 5 + number
        return story["status"]

    await client.post(f"{url}/status", json={"version": fire["version"], "status": "archived"})
    assert await add(1, fire["items"][0]["title"], fire["items"][0]["summary"]) == "archived"  # A copy adds nothing.
    text = "Forty people were injured at the Dunmore warehouse on Quay Road."
    assert await add(2, "Dunmore warehouse fire", text) == "open"


async def test_watched_and_followed_stories_come_first(world: World) -> None:
    client = await ready(world)
    chess = await find(client, "chess")
    assert (await stories(client))[0]["id"] != chess["id"]
    for story in await stories(client):
        await client.post(f"{BASE}/stories/{story['id']}/seen", json={"version": story["version"]})
    chess = await find(client, "chess")
    [term] = (await client.post(f"{BASE}/watch", json={"term": " alder  lane "})).json()
    url = f"{BASE}/stories/{chess['id']}/status"
    await client.post(url, json={"version": chess["version"], "status": "followed"})
    await world.work()
    everything = await stories(client)
    assert everything[0]["id"] == chess["id"] and everything[0]["why"][-2:] == ["watch list: alder lane", "followed"]
    pages = [await stories(client, limit=2), await stories(client, limit=2, before=everything[1]["id"])]
    assert [s["id"] for page in pages for s in page] == [s["id"] for s in everything]
    assert [s["id"] for s in await stories(client, q="ALDER lane")] == [chess["id"]]
    assert (await client.delete(f"{BASE}/watch/{term['id']}")).status_code == 204
    await world.work()
    assert (await find(client, "chess"))["watch_hits"] == []


async def test_split_and_merge(world: World) -> None:
    client = await ready(world)
    fire = await find(client, "warehouse fire")
    url, item = f"{BASE}/stories/{fire['id']}", fire["items"][0]["id"]
    answers = await asyncio.gather(*(client.post(f"{url}/items/{item}/split") for _ in range(3)))
    assert sorted(r.status_code for r in answers) == [200, 409, 409]
    new = next(r.json() for r in answers if r.status_code == 200)
    assert new["item_count"] == 1 and (await client.get(url)).json()["item_count"] == 4
    assert (await client.post(f"{BASE}/stories/{new['id']}/items/{item}/split")).status_code == 422
    related = (await client.get(f"{BASE}/stories/{new['id']}/related")).json()
    assert related[0]["id"] == fire["id"] and related[0]["words"]
    assert (await client.post(f"{url}/merge", json={"into": fire["id"]})).status_code == 422
    merged = await client.post(f"{BASE}/stories/{new['id']}/merge", json={"into": fire["id"]})
    assert merged.json()["item_count"] == 5
    assert (await client.get(f"{BASE}/stories/{new['id']}")).status_code == 404


async def test_a_feed_is_followed_and_read_again(world: World, web: dict[str, bytes | Exception]) -> None:
    client = await world.sign_up("sam@example.com")
    web[FEED] = rss(("1", "Mill fire", "Two people were hurt in the mill fire."), title="Mill News")
    followed = await client.post(f"{BASE}/sources", json={"url": FEED})
    assert followed.status_code == 202 and followed.json()["last_checked"] is None
    await world.work()
    [source] = (await client.get(f"{BASE}/sources")).json()
    assert source["name"] == "Mill News" and source["items"] == 1 and source["last_checked"]
    assert (await client.post(f"{BASE}/refresh")).json() == {"feeds": 0}  # It was read a moment ago.
    web[FEED] = rss(("1", "Mill fire", "Three people were hurt in the mill fire."), title="New title")
    await run_due(world)
    await world.work()
    story = await find(client, "mill")
    assert [i["revision"] for i in story["items"]] == [1, 2] and story["items"][0]["source"] == "Mill News"
    web[FEED] = Unavailable("The server answered with status 500.")
    await age_feeds(world)
    answers = await asyncio.gather(*(client.post(f"{BASE}/refresh") for _ in range(3)))
    assert sorted(r.json()["feeds"] for r in answers) == [0, 0, 1]
    await world.work()
    assert (await client.get(f"{BASE}/sources")).json()[0]["last_error"] == "The server answered with status 500."
    assert (await client.delete(f"{BASE}/sources/{source['id']}")).status_code == 204
    web.clear()  # A stopped feed is not read any more, so a missing page cannot fail.
    await run_due(world)
    await world.work()
    assert (await client.get(f"{BASE}/sources")).json() == [] and (await find(client, "mill"))["item_count"] == 2


async def test_following_again_waits_and_continues(world: World, web: dict[str, bytes | Exception]) -> None:
    client = await world.sign_up("sam@example.com")
    web[FEED] = rss(("1", "Mill fire", "Two people were hurt."))
    first = (await client.post(f"{BASE}/sources", json={"url": FEED})).json()
    assert (await client.delete(f"{BASE}/sources/{first['id']}")).status_code == 204
    await world.work()
    again = (await client.post(f"{BASE}/sources", json={"url": FEED})).json()
    assert again["id"] == first["id"]
    await world.work()
    assert (await client.get(f"{BASE}/sources")).json()[0]["last_checked"] is None  # Not before 5 minutes are over.
    await run_due(world)
    await world.work()
    assert (await client.get(f"{BASE}/sources")).json()[0]["items"] == 1


async def test_a_reading_that_crashes_is_planned_again(world: World, web: dict[str, bytes | Exception]) -> None:
    client = await world.sign_up("sam@example.com")
    web[FEED] = RuntimeError("bug")
    await client.post(f"{BASE}/sources", json={"url": FEED})
    for _ in range(MAX_ATTEMPTS):
        assert await world.worker.run_one()
        async with world.services.database.transaction() as db:
            await db.execute("UPDATE jobs SET run_at = now() WHERE attempts > 0 AND failed_at IS NULL")
    assert "app failed" in (await client.get(f"{BASE}/sources")).json()[0]["last_error"]
    web[FEED] = rss(("1", "Mill fire", "Two people were hurt."))
    await run_due(world)
    await world.work()
    assert (await client.get(f"{BASE}/sources")).json()[0]["items"] == 1


async def test_addresses_are_refused_without_a_connection(world: World) -> None:
    """This test uses the real fetcher."""
    client = await world.sign_up("sam@example.com")
    for url in ("file:///etc/passwd", "http://[::1]/", "http://a.example:6379/", "http://u:p@a.example/", "a\x00"):
        assert (await client.post(f"{BASE}/sources", json={"url": url})).status_code == 422
    for url in ("http://127.0.0.1/feed", "http://169.254.169.254/latest", "http://localhost/feed"):
        assert (await client.post(f"{BASE}/sources", json={"url": url})).status_code == 202
    await world.work()
    found = (await client.get(f"{BASE}/sources")).json()
    assert len(found) == 3 and {s["last_error"] for s in found} == {"This address is not on the public internet."}


async def test_two_feeds_with_one_title_stay_apart(world: World, web: dict[str, bytes | Exception]) -> None:
    client = await world.sign_up("sam@example.com")
    for host in ("a", "b"):
        web[f"https://{host}.example/feed"] = rss((host, "Mill fire", f"Report of {host}."), title="News")
        await client.post(f"{BASE}/sources", json={"url": f"https://{host}.example/feed"})
        await world.work()
    assert [s["name"] for s in (await client.get(f"{BASE}/sources")).json()] == ["News", "News (b.example)"]


async def test_bad_files_say_why(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    bomb = b"<!DOCTYPE x [<!ENTITY a 'aaaa'><!ENTITY b '&a;&a;'>]><rss><channel><title>&b;</title></channel></rss>"
    files = [("files", (f"{n}.xml", data, "text/xml")) for n, data in enumerate((bomb, b"<html/>"))]
    added = (await client.post(f"{BASE}/files", files=files)).json()
    assert [f["status"] for f in added] == ["working", "working"]
    await world.work()
    after = [(await client.get(f"{BASE}/files/{f['id']}")).json() for f in added]
    assert [f["status"] for f in after] == ["failed", "failed"] and "DTD" in after[0]["error"]
    many = [("files", (f"{n}.xml", b"<rss/>", "text/xml")) for n in range(21)]
    assert (await client.post(f"{BASE}/files", files=many)).status_code == 422


async def test_a_full_desk_makes_room(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    client = await ready(world)
    chess = await find(client, "chess")
    status = {"version": chess["version"], "status": "followed"}
    await client.post(f"{BASE}/stories/{chess['id']}/status", json=status)
    words = [f"w{n}x" for n in range(600)]
    for start in range(0, 600, 150):
        rows = [(w, f"{w} {w}", f"{w} opened.") for w in words[start : start + 150]]
        files = [("files", ("x.xml", rss(*rows, day=10 + start // 150), "text/xml"))]
        await client.post(f"{BASE}/files", files=files)
        await world.work()
    total = sum(s["items"] for s in (await client.get(f"{BASE}/sources")).json())
    assert total <= 500 and (await find(client, "chess"))["status"] == "followed"
    assert await stories(client, q="warehouse") == []
    await client.post(f"{BASE}/files/sample")
    await world.work()
    assert await stories(client, q="warehouse") == []  # Removed items do not return with their old feed.


async def test_search_by_words_and_meaning(world: World) -> None:
    client = await ready(world)
    first = (await client.get(f"{BASE}/search?q=Ferry fares")).json()
    assert first["meaning"] == "pending" and first["results"][0]["found_by"] == ["words"]
    await world.work()
    second = (await client.get(f"{BASE}/search?q=ferry  FARES")).json()
    assert second["meaning"] == "used" and any("meaning" in r["found_by"] for r in second["results"])
    assert not any("chess" in r["title"].lower() for r in second["results"])
    assert (await client.get(f"{BASE}/search?q= ")).status_code == 422


async def brief(world: World, client: httpx.AsyncClient, **body: Any) -> dict[str, Any]:
    started = (await client.post(f"{BASE}/briefings", json=body)).json()
    assert started["status"] == "working"
    await world.work()
    return (await client.get(f"{BASE}/briefings/{started['id']}")).json()


async def test_a_briefing_waits_for_one_editor(world: World) -> None:
    client = await ready(world)
    briefing = await brief(world, client, hours=48)
    assert briefing["status"] == "review" and "reports differ on “people injured”" in briefing["markdown"]
    url = f"{BASE}/briefings/{briefing['id']}"
    assert "NOT APPROVED" in (await client.get(f"{url}/markdown")).text
    program = await program_for(world, client)
    assert (await program.post(f"{url}/review", json={"version": 1, "decision": "approve"})).status_code == 403
    reviews = [{"version": 1, "decision": d} for d in ("approve", "reject", "approve")]
    answers = await asyncio.gather(*(client.post(f"{url}/review", json=r) for r in reviews))
    assert sorted(r.status_code for r in answers) == [200, 409, 409]
    after = (await client.get(url)).json()
    assert after["status"] in ("approved", "rejected") and after["handled_by"] == "sam@example.com"
    assert ("NOT APPROVED" in after["markdown"]) is (after["status"] == "rejected")
    assert (await client.delete(url)).status_code == 204


def answer(text: str) -> dict[str, Any]:
    return {"stories": [{"story": 1, "lines": [
        {"text": "Firefighters evacuated 20 homes.", "items": [1]}, {"text": text, "items": [1]},
    ]}]}


async def test_ai_sentences_are_retried_then_withheld_and_can_be_revised(world: World) -> None:
    client = await ready(world)
    world.model.answers = [answer("Firefighters evacuated 99 homes.")] * 2
    briefing = await brief(world, client, hours=48, use_ai=True)
    assert "99 homes" in world.model.prompts[1] and briefing["withheld"] == 1 and briefing["error"] is None
    top, _, bottom = briefing["markdown"].partition("## Withheld AI sentences")
    assert "20 homes" in top and "99 homes" not in top and "99 homes" in bottom
    url = f"{BASE}/briefings/{briefing['id']}/review"
    assert (await client.post(url, json={"version": 1, "decision": "revise"})).status_code == 422
    revise = {"version": 1, "decision": "revise", "note": "Lead with injuries"}
    world.model.answers = [Unavailable("The AI service is busy.")]
    assert (await client.post(url, json=revise)).json()["status"] == "working"
    assert (await client.post(url, json=revise)).status_code == 409
    await world.work()
    same = (await client.get(f"{BASE}/briefings/{briefing['id']}")).json()
    assert same["status"] == "review" and same["error"] == "The AI service is busy."
    assert same["markdown"] == briefing["markdown"]
    world.model.answers = [answer("No one was injured.")]
    await client.post(url, json=revise | {"version": 2})
    await world.work()
    new = (await client.get(f"{BASE}/briefings/{briefing['id']}")).json()
    assert "Lead with injuries" in world.model.prompts[-1] and "No one was injured" in new["markdown"]
    assert new["withheld"] == 0
    assert (await client.post(url, json={"version": 2, "decision": "approve"})).status_code == 409
    assert (await client.post(url, json={"version": 3, "decision": "approve"})).json()["status"] == "approved"


async def test_briefings_without_ai_or_without_stories(world: World) -> None:
    client = await world.sign_up("sam@example.com")
    assert "no stories" in (await brief(world, client))["error"]
    await client.post(f"{BASE}/files/sample")
    await world.work()
    briefing = await brief(world, client, use_ai=True)
    assert briefing["status"] == "review" and "not switched on" in briefing["error"]
    assert "What changed" in briefing["markdown"] and "Left out" not in briefing["markdown"]
    assert "Left out: 3 more stories" in (await brief(world, client, hours=99, max_stories=1))["markdown"]


async def test_customers_cannot_reach_each_other(world: World, web: dict[str, bytes | Exception]) -> None:
    ann, bob = await ready(world, "ann@example.com"), await world.sign_up("bob@example.com")
    web[FEED] = InvalidInput("no")
    source = (await ann.post(f"{BASE}/sources", json={"url": FEED})).json()["id"]
    upload = (await ann.post(f"{BASE}/files/sample")).json()[0]["id"]
    [term] = (await ann.post(f"{BASE}/watch", json={"term": "fire"})).json()
    await ann.get(f"{BASE}/search?q=fire")
    briefing, story = (await brief(world, ann))["id"], await find(ann, "warehouse fire")
    own, item = f"{BASE}/stories/{story['id']}", story["items"][0]["id"]
    attempts = [
        bob.get(own), bob.get(f"{own}/related"), bob.post(f"{own}/seen", json={"version": story["version"]}),
        bob.post(f"{own}/status", json={"version": story["version"], "status": "archived"}),
        bob.post(f"{own}/merge", json={"into": source}), bob.post(f"{own}/items/{item}/split"),
        bob.delete(f"{BASE}/sources/{source}"), bob.get(f"{BASE}/files/{upload}"),
        bob.delete(f"{BASE}/watch/{term['id']}"), bob.get(f"{BASE}/briefings/{briefing}"),
        bob.get(f"{BASE}/briefings/{briefing}/markdown"), bob.delete(f"{BASE}/briefings/{briefing}"),
        bob.post(f"{BASE}/briefings/{briefing}/review", json={"version": 1, "decision": "approve"}),
    ]
    assert [r.status_code for r in await asyncio.gather(*attempts)] == [404] * len(attempts)
    for path in ("sources", "stories", "watch", "briefings"):
        assert (await bob.get(f"{BASE}/{path}")).json() == []
    assert (await bob.get(f"{BASE}/search?q=fire")).json()["results"] == []
    async with world.services.database.transaction() as db:
        for table in TABLES:
            row = await (await db.execute(f"SELECT count(*) AS n FROM newsroom_monitor_{table}")).fetchone()
            assert row["n"] == 0
