"""The desk in Postgres. Row-level security limits every query to one organization, and every query names it."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from pgvector import Vector
from psycopg.types.json import Jsonb

from foundation.infrastructure.database import Database, Row
from foundation.infrastructure.jobs import PostgresJobs
from foundation.infrastructure.organization_store import OrganizationStore
from products.newsroom_monitor.application.ports import WordMatch
from products.newsroom_monitor.domain.intake import Known, NewItem, OldStory
from products.newsroom_monitor.domain.items import (
    Briefing,
    BriefingInfo,
    BriefingStatus,
    Development,
    Item,
    Source,
    Story,
    StoryStatus,
    Summary,
    Upload,
    UploadStatus,
    WatchTerm,
)

STORY = """id, status, version, title, first_at, latest_at, item_count, sources, independent_texts, development_count,
           unseen, watch_hits, score"""
ITEM = """SELECT i.id, s.name AS source, i.title, i.summary, i.url, i.published, i.story_id, i.revision, i.seen,
            i.developments
          FROM newsroom_monitor_items i JOIN newsroom_monitor_sources s ON s.id = i.source_id
          WHERE i.org_id = %(org)s"""
SOURCE = """SELECT s.id, s.name, s.url, s.run, s.failures, s.last_checked, s.last_error, i.n AS items, i.latest
            FROM newsroom_monitor_sources s
            LEFT JOIN (SELECT source_id, count(*) AS n, max(published) AS latest FROM newsroom_monitor_items
                       WHERE org_id = %(org)s GROUP BY source_id) i ON i.source_id = s.id
            WHERE s.org_id = %(org)s AND s.active"""
BRIEFING = "id, status, use_ai, created_by, created_at, handled_by"
RECENT = "requested_at IS NULL OR requested_at <= now() - make_interval(secs => %(age)s)"


class PostgresDesk(OrganizationStore):
    async def lock(self) -> None:
        await self._one("SELECT pg_advisory_xact_lock(hashtextextended('newsroom_monitor:' || %(org)s::text, 0))")

    async def _count(self, table: str, condition: str = "") -> int:
        row = await self._one(f"SELECT count(*) AS n FROM {table} WHERE org_id = %(org)s {condition}")  # noqa: S608
        return row["n"] if row else 0

    async def _id(self, sql: str, **values: object) -> UUID:
        row = await self._one(sql, **values)
        assert row is not None  # noqa: S101
        return row["id"]

    # Sources

    async def sources(self) -> list[Source]:
        return [_source(r) for r in await self._all(f"{SOURCE} ORDER BY lower(s.name)")]

    async def source(self, source_id: UUID) -> Source | None:
        row = await self._one(f"{SOURCE} AND s.id = %(id)s", id=source_id)
        return _source(row) if row else None

    async def name_is_free(self, name: str) -> bool:
        return await self._one(
            "SELECT 1 AS found FROM newsroom_monitor_sources WHERE org_id = %(org)s AND lower(name) = lower(%(name)s)",
            name=name,
        ) is None

    async def count_feeds(self) -> int:
        return await self._count("newsroom_monitor_sources", "AND active AND url <> ''")

    async def add_feed(self, name: str, url: str) -> UUID:
        return await self._id(
            """INSERT INTO newsroom_monitor_sources (org_id, name, url) VALUES (%(org)s, %(name)s, %(url)s)
               ON CONFLICT (org_id, url) WHERE url <> '' DO UPDATE SET active = true RETURNING id""",
            name=name, url=url,
        )

    async def add_file_source(self, name: str) -> UUID:
        return await self._id(
            """INSERT INTO newsroom_monitor_sources AS s (org_id, name, url) VALUES (%(org)s, %(name)s, '')
               ON CONFLICT (org_id, lower(name)) DO UPDATE SET active = s.active OR s.url = '' RETURNING id""",
            name=name,
        )

    async def rename_source(self, source_id: UUID, name: str) -> None:
        await self._changed(
            "UPDATE newsroom_monitor_sources SET name = %(name)s WHERE org_id = %(org)s AND id = %(id)s",
            id=source_id, name=name,
        )

    async def request_reading(self, source_id: UUID, min_age_seconds: int) -> tuple[int, int]:
        row = await self._one(
            """UPDATE newsroom_monitor_sources SET run = run + 1,
                 requested_at = greatest(now(), requested_at + make_interval(secs => %(age)s))
               WHERE org_id = %(org)s AND id = %(id)s
               RETURNING run, extract(epoch FROM requested_at - now())::int AS wait""",
            id=source_id, age=min_age_seconds,
        )
        assert row is not None  # noqa: S101
        return row["run"], row["wait"]

    async def request_all(self, min_age_seconds: int) -> list[tuple[UUID, int]]:
        rows = await self._all(
            f"""UPDATE newsroom_monitor_sources SET run = run + 1, requested_at = now()
                WHERE org_id = %(org)s AND active AND url <> '' AND ({RECENT}) RETURNING id, run""",  # noqa: S608
            age=min_age_seconds,
        )
        return [(r["id"], r["run"]) for r in rows]

    async def finish_reading(self, source_id: UUID, run: int, error: str | None) -> int | None:
        row = await self._one(
            """UPDATE newsroom_monitor_sources SET run = run + 1, last_checked = now(), last_error = %(error)s,
                 requested_at = now(), failures = CASE WHEN %(error)s::text IS NULL THEN 0 ELSE failures + 1 END
               WHERE org_id = %(org)s AND id = %(id)s AND run = %(run)s AND active RETURNING run""",
            id=source_id, run=run, error=error,
        )
        return row["run"] if row else None

    async def stop_source(self, source_id: UUID) -> bool:
        return await self._changed(
            """UPDATE newsroom_monitor_sources SET active = false
               WHERE org_id = %(org)s AND id = %(id)s AND active""",
            id=source_id,
        )

    # Items

    async def known_entries(self, source_id: UUID, guids: Sequence[str]) -> dict[str, list[Known]]:
        rows = await self._all(
            """SELECT guid, digest, revision, published FROM newsroom_monitor_items
               WHERE org_id = %(org)s AND source_id = %(id)s AND guid = ANY(%(guids)s)""",
            id=source_id, guids=list(guids),
        )
        known: dict[str, list[Known]] = {}
        for r in rows:
            known.setdefault(r["guid"], []).append(Known(r["digest"], r["revision"], r["published"]))
        return known

    async def removed_until(self, source_id: UUID) -> datetime | None:
        row = await self._one(
            "SELECT removed_until FROM newsroom_monitor_sources WHERE org_id = %(org)s AND id = %(id)s", id=source_id
        )
        return row["removed_until"] if row else None

    async def count_items(self) -> int:
        return await self._count("newsroom_monitor_items")

    async def oldest_stories(self, limit: int) -> list[OldStory]:
        rows = await self._all(
            """SELECT id, item_count AS items, latest_at FROM newsroom_monitor_stories
               WHERE org_id = %(org)s AND status <> 'followed' ORDER BY latest_at, id LIMIT %(limit)s""",
            limit=limit,
        )
        return [OldStory(**r) for r in rows]

    async def add_items(self, source_id: UUID, items: Sequence[NewItem]) -> None:
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                """INSERT INTO newsroom_monitor_items
                     (org_id, source_id, guid, digest, revision, title, summary, url, published, terms)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                [(self._org, source_id, i.guid, i.digest, i.revision, i.title, i.summary, i.url, i.published, i.terms)
                 for i in items],
            )

    async def unsorted_items(self, limit: int) -> list[Item]:
        rows = await self._all(
            f"{ITEM} AND i.story_id IS NULL ORDER BY i.published, i.id LIMIT %(limit)s", limit=limit
        )
        return [_item(r) for r in rows]

    async def stories_of_earlier_versions(self, ids: Sequence[UUID]) -> dict[UUID, UUID]:
        rows = await self._all(
            """SELECT DISTINCT ON (new.id) new.id, old.story_id FROM newsroom_monitor_items new
               JOIN newsroom_monitor_items old ON old.source_id = new.source_id AND old.guid = new.guid
                 AND old.revision < new.revision AND old.story_id IS NOT NULL
               WHERE new.org_id = %(org)s AND old.org_id = %(org)s AND new.id = ANY(%(ids)s)
               ORDER BY new.id, old.revision DESC""",
            ids=list(ids),
        )
        return {r["id"]: r["story_id"] for r in rows}

    async def sorted_items(
        self, after: datetime, before: datetime, limit: int, except_story: UUID | None = None
    ) -> list[Item]:
        rows = await self._all(
            f"""{ITEM} AND i.story_id IS NOT NULL AND i.story_id IS DISTINCT FROM %(story)s::uuid
                AND i.published BETWEEN %(after)s AND %(before)s
                ORDER BY i.published DESC, i.id DESC LIMIT %(limit)s""",
            after=after, before=before, limit=limit, story=except_story,
        )
        return [_item(r) for r in reversed(rows)]

    async def story_items(self, story_id: UUID) -> list[Item]:
        rows = await self._all(f"{ITEM} AND i.story_id = %(story)s ORDER BY i.published, i.id", story=story_id)
        return [_item(r) for r in rows]

    async def items(self, ids: Sequence[UUID]) -> dict[UUID, Item]:
        return {r["id"]: _item(r) for r in await self._all(f"{ITEM} AND i.id = ANY(%(ids)s)", ids=list(ids))}

    async def assign(self, stories: Mapping[UUID, UUID]) -> None:
        await self._changed(
            """UPDATE newsroom_monitor_items i SET story_id = t.story
               FROM unnest(%(items)s::uuid[], %(stories)s::uuid[]) AS t(item, story)
               WHERE i.org_id = %(org)s AND i.id = t.item""",
            items=list(stories), stories=list(stories.values()),
        )

    # Stories

    async def new_story(self) -> UUID:
        return await self._id("INSERT INTO newsroom_monitor_stories (org_id) VALUES (%(org)s) RETURNING id")

    async def story(self, story_id: UUID) -> Story | None:
        row = await self._one(
            f"SELECT {STORY} FROM newsroom_monitor_stories WHERE org_id = %(org)s AND id = %(id)s",  # noqa: S608
            id=story_id,
        )
        return _story(row) if row else None

    async def stories(
        self, status: StoryStatus | None, archived: bool, query: str, before: UUID | None, limit: int
    ) -> list[Story]:
        filters = " AND status = %(status)s" if status else "" if archived else " AND status <> 'archived'"
        if query:
            filters += """ AND EXISTS (SELECT 1 FROM newsroom_monitor_items i WHERE i.org_id = s.org_id
                             AND i.story_id = s.id
                             AND position(lower(%(query)s) IN lower(i.title || '. ' || i.summary)) > 0)"""
        if before:
            filters += """ AND (score, latest_at, id) < (SELECT score, latest_at, id FROM newsroom_monitor_stories
                             WHERE org_id = %(org)s AND id = %(before)s)"""
        rows = await self._all(
            f"""SELECT {STORY} FROM newsroom_monitor_stories s WHERE org_id = %(org)s AND item_count > 0{filters}
                ORDER BY score DESC, latest_at DESC, id DESC LIMIT %(limit)s""",  # noqa: S608
            status=status.value if status else None, query=query, before=before, limit=limit,
        )
        return [_story(r) for r in rows]

    async def recent_stories(self, hours: int, limit: int) -> tuple[datetime, int, list[Story]] | None:
        newest = await self._one(
            """SELECT max(latest_at) - make_interval(hours => %(hours)s) AS since FROM newsroom_monitor_stories
               WHERE org_id = %(org)s AND status <> 'archived' AND item_count > 0""",
            hours=hours,
        )
        if newest is None or newest["since"] is None:
            return None
        rows = await self._all(
            f"""SELECT {STORY}, count(*) OVER () AS total FROM newsroom_monitor_stories
                WHERE org_id = %(org)s AND status <> 'archived' AND item_count > 0 AND latest_at >= %(since)s
                ORDER BY score DESC, latest_at DESC, id DESC LIMIT %(limit)s""",  # noqa: S608
            since=newest["since"], limit=limit,
        )
        total = rows[0]["total"] if rows else 0
        return newest["since"], total, [_story({k: v for k, v in r.items() if k != "total"}) for r in rows]

    async def full_stories(self, size: int) -> set[UUID]:
        rows = await self._all(
            "SELECT id FROM newsroom_monitor_stories WHERE org_id = %(org)s AND item_count >= %(size)s", size=size
        )
        return {r["id"] for r in rows}

    async def save_summary(
        self, story_id: UUID, summary: Summary, developments: Mapping[UUID, Sequence[Mapping[str, str]]]
    ) -> None:
        await self._changed(
            """UPDATE newsroom_monitor_stories SET version = version + 1, title = %(title)s, first_at = %(first_at)s,
                 latest_at = %(latest_at)s, item_count = %(item_count)s, sources = %(sources)s::text[],
                 independent_texts = %(independent_texts)s, development_count = %(development_count)s,
                 unseen = %(unseen)s, watch_hits = %(watch_hits)s::text[]
               WHERE org_id = %(org)s AND id = %(id)s""",
            id=story_id, **vars(summary),
        )
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                """UPDATE newsroom_monitor_items SET developments = %(new)s
                   WHERE org_id = %(org)s AND id = %(id)s AND developments <> %(new)s""",
                [{"org": self._org, "id": key, "new": Jsonb(list(found))} for key, found in developments.items()],
            )

    async def mark_seen(self, story_id: UUID, version: int) -> bool:
        changed = await self._changed(
            """UPDATE newsroom_monitor_stories SET unseen = 0, version = version + 1
               WHERE org_id = %(org)s AND id = %(id)s AND version = %(version)s""",
            id=story_id, version=version,
        )
        if changed:
            await self._changed(
                "UPDATE newsroom_monitor_items SET seen = true WHERE org_id = %(org)s AND story_id = %(id)s",
                id=story_id,
            )
        return changed

    async def set_status(self, story_id: UUID, version: int, status: StoryStatus) -> bool:
        return await self._changed(
            """UPDATE newsroom_monitor_stories SET status = %(status)s, version = version + 1
               WHERE org_id = %(org)s AND id = %(id)s AND version = %(version)s""",
            id=story_id, version=version, status=status.value,
        )

    async def reopen(self, new_items: Sequence[UUID]) -> None:
        await self._changed(
            """UPDATE newsroom_monitor_stories s SET status = 'open' WHERE s.org_id = %(org)s AND s.status = 'archived'
               AND EXISTS (SELECT 1 FROM newsroom_monitor_items i WHERE i.org_id = s.org_id AND i.story_id = s.id
                           AND i.id = ANY(%(ids)s) AND i.developments <> '[]')""",
            ids=list(new_items),
        )

    async def move_items(self, story_id: UUID, into: UUID) -> None:
        await self._changed(
            "UPDATE newsroom_monitor_items SET story_id = %(into)s WHERE org_id = %(org)s AND story_id = %(id)s",
            id=story_id, into=into,
        )
        await self._changed(
            "DELETE FROM newsroom_monitor_stories WHERE org_id = %(org)s AND id = %(id)s", id=story_id
        )

    async def remove_stories(self, ids: Sequence[UUID]) -> None:
        await self._changed(
            """UPDATE newsroom_monitor_sources s SET removed_until = greatest(s.removed_until, i.latest)
               FROM (SELECT source_id, max(published) AS latest FROM newsroom_monitor_items
                     WHERE org_id = %(org)s AND story_id = ANY(%(ids)s) GROUP BY source_id) i
               WHERE s.org_id = %(org)s AND s.id = i.source_id""",
            ids=list(ids),
        )
        await self._changed(
            "DELETE FROM newsroom_monitor_stories WHERE org_id = %(org)s AND id = ANY(%(ids)s)", ids=list(ids)
        )

    # Watch list

    async def watch(self) -> list[WatchTerm]:
        rows = await self._all(
            "SELECT id, term FROM newsroom_monitor_watch WHERE org_id = %(org)s ORDER BY lower(term)"
        )
        return [WatchTerm(**r) for r in rows]

    async def add_watch(self, term: str) -> bool:
        return await self._changed(
            """INSERT INTO newsroom_monitor_watch (org_id, term) VALUES (%(org)s, %(term)s)
               ON CONFLICT (org_id, lower(term)) DO NOTHING""",
            term=term,
        )

    async def remove_watch(self, term_id: UUID) -> bool:
        return await self._changed(
            "DELETE FROM newsroom_monitor_watch WHERE org_id = %(org)s AND id = %(id)s", id=term_id
        )

    async def stories_after(self, story_id: UUID | None, limit: int) -> list[UUID]:
        after = " AND id > %(after)s" if story_id else ""
        rows = await self._all(
            f"""SELECT id FROM newsroom_monitor_stories WHERE org_id = %(org)s{after}
                ORDER BY id LIMIT %(limit)s""",  # noqa: S608
            after=story_id, limit=limit,
        )
        return [r["id"] for r in rows]

    async def save_watch_hits(self, hits: Mapping[UUID, Sequence[str]]) -> None:
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                """UPDATE newsroom_monitor_stories SET watch_hits = %(hits)s::text[]
                   WHERE org_id = %(org)s AND id = %(id)s AND watch_hits <> %(hits)s::text[]""",
                [{"org": self._org, "id": key, "hits": list(found)} for key, found in hits.items()],
            )

    # Search. Plans limit items per organization, so an exact scan is fast.

    async def word_matches(self, words: Sequence[str], limit: int) -> list[WordMatch]:
        rows = await self._all(
            """SELECT id, cardinality(terms) AS length,
                      ARRAY(SELECT t FROM unnest(terms) t WHERE t = ANY(%(words)s::text[])) AS found
               FROM newsroom_monitor_items WHERE org_id = %(org)s AND terms && %(words)s::text[]
               ORDER BY published DESC LIMIT %(limit)s""",
            words=list(words), limit=limit,
        )
        return [WordMatch(**r) for r in rows]

    async def nearest(self, embedding: Any, limit: int) -> list[tuple[UUID, float]]:
        rows = await self._all(
            """SELECT id, 1 - (embedding <=> %(vector)s) AS similarity FROM newsroom_monitor_items
               WHERE org_id = %(org)s AND embedding IS NOT NULL ORDER BY embedding <=> %(vector)s LIMIT %(limit)s""",
            vector=embedding, limit=limit,
        )
        return [(r["id"], r["similarity"]) for r in rows]

    async def item_embedding(self, item_id: UUID) -> Any | None:
        row = await self._one(
            "SELECT embedding FROM newsroom_monitor_items WHERE org_id = %(org)s AND id = %(id)s", id=item_id
        )
        return row["embedding"] if row else None

    async def items_without_embedding(self, limit: int) -> list[Item]:
        return [_item(r) for r in await self._all(
            f"{ITEM} AND i.embedding IS NULL ORDER BY i.id LIMIT %(limit)s", limit=limit
        )]

    async def save_embeddings(self, embeddings: Mapping[UUID, list[float]]) -> None:
        async with self._db.cursor() as cursor:
            await cursor.executemany(
                "UPDATE newsroom_monitor_items SET embedding = %s WHERE org_id = %s AND id = %s",
                [(Vector(vector), self._org, key) for key, vector in embeddings.items()],
            )

    async def search_embedding(self, text: str) -> Any | None:
        row = await self._one(
            "SELECT embedding FROM newsroom_monitor_searches WHERE org_id = %(org)s AND text = %(text)s", text=text
        )
        return row["embedding"] if row else None

    async def want_search(self, text: str, kept: int) -> bool:
        added = await self._changed(
            """INSERT INTO newsroom_monitor_searches (org_id, text) VALUES (%(org)s, %(text)s)
               ON CONFLICT DO NOTHING""",
            text=text,
        )
        if added:
            await self._changed(
                """DELETE FROM newsroom_monitor_searches WHERE org_id = %(org)s AND text IN (
                     SELECT text FROM newsroom_monitor_searches WHERE org_id = %(org)s AND text <> %(text)s
                     ORDER BY created_at DESC OFFSET %(kept)s)""",
                text=text, kept=kept,
            )
        return added

    async def save_search(self, text: str, embedding: list[float]) -> None:
        await self._changed(
            "UPDATE newsroom_monitor_searches SET embedding = %(vector)s WHERE org_id = %(org)s AND text = %(text)s",
            text=text, vector=Vector(embedding),
        )

    async def forget_search(self, text: str) -> None:
        await self._changed(
            """DELETE FROM newsroom_monitor_searches
               WHERE org_id = %(org)s AND text = %(text)s AND embedding IS NULL""",
            text=text,
        )

    # Files

    async def add_upload(self, file_name: str, name: str, data: bytes, kept: int) -> UUID:
        await self._changed(
            """DELETE FROM newsroom_monitor_uploads WHERE org_id = %(org)s AND status <> 'working' AND id IN (
                 SELECT id FROM newsroom_monitor_uploads WHERE org_id = %(org)s ORDER BY id DESC OFFSET %(kept)s)""",
            kept=kept,
        )
        return await self._id(
            """INSERT INTO newsroom_monitor_uploads (org_id, file_name, name, data)
               VALUES (%(org)s, %(file)s, %(name)s, %(data)s) RETURNING id""",
            file=file_name, name=name, data=data,
        )

    async def count_waiting_uploads(self) -> int:
        return await self._count("newsroom_monitor_uploads", "AND status = 'working'")

    async def upload(self, upload_id: UUID) -> Upload | None:
        row = await self._one(
            """SELECT id, file_name, status, source, added, error FROM newsroom_monitor_uploads
               WHERE org_id = %(org)s AND id = %(id)s""",
            id=upload_id,
        )
        return Upload(**{**row, "status": UploadStatus(row["status"])}) if row else None

    async def upload_data(self, upload_id: UUID) -> tuple[str, bytes] | None:
        row = await self._one(
            """SELECT name, data FROM newsroom_monitor_uploads
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'working'""",
            id=upload_id,
        )
        return (row["name"], bytes(row["data"])) if row else None

    async def finish_upload(self, upload_id: UUID, source: str | None, added: int, error: str | None) -> bool:
        return await self._changed(
            """UPDATE newsroom_monitor_uploads SET data = NULL, source = %(source)s, added = %(added)s,
                 error = %(error)s, status = CASE WHEN %(error)s::text IS NULL THEN 'ready' ELSE 'failed' END
               WHERE org_id = %(org)s AND id = %(id)s AND status = 'working'""",
            id=upload_id, source=source, added=added, error=error,
        )

    # Briefings

    async def count_briefings(self) -> int:
        return await self._count("newsroom_monitor_briefings")

    async def add_briefing(self, hours: int, max_stories: int, use_ai: bool, actor: str) -> UUID:
        return await self._id(
            """INSERT INTO newsroom_monitor_briefings (org_id, hours, max_stories, use_ai, created_by)
               VALUES (%(org)s, %(hours)s, %(stories)s, %(ai)s, %(actor)s) RETURNING id""",
            hours=hours, stories=max_stories, ai=use_ai, actor=actor,
        )

    async def briefing(self, briefing_id: UUID) -> Briefing | None:
        row = await self._one(
            f"""SELECT {BRIEFING}, run, hours, max_stories, note, error, content FROM newsroom_monitor_briefings
                WHERE org_id = %(org)s AND id = %(id)s""",  # noqa: S608
            id=briefing_id,
        )
        return Briefing(**_briefing(row)) if row else None

    async def briefings(self, before: UUID | None, limit: int) -> list[BriefingInfo]:
        older = " AND id < %(before)s" if before else ""
        rows = await self._all(
            f"""SELECT {BRIEFING} FROM newsroom_monitor_briefings WHERE org_id = %(org)s{older}
                ORDER BY id DESC LIMIT %(limit)s""",  # noqa: S608
            before=before, limit=limit,
        )
        return [BriefingInfo(**_briefing(r)) for r in rows]

    async def revise_briefing(self, briefing_id: UUID, run: int, note: str) -> int | None:
        row = await self._one(
            """UPDATE newsroom_monitor_briefings
               SET status = 'working', run = run + 1, note = %(note)s, use_ai = true, error = NULL
               WHERE org_id = %(org)s AND id = %(id)s AND run = %(run)s AND status = 'review' RETURNING run""",
            id=briefing_id, run=run, note=note,
        )
        return row["run"] if row else None

    async def close_briefing(self, briefing_id: UUID, run: int, status: BriefingStatus, actor: str) -> bool:
        return await self._changed(
            """UPDATE newsroom_monitor_briefings SET status = %(status)s, handled_by = %(actor)s
               WHERE org_id = %(org)s AND id = %(id)s AND run = %(run)s AND status = 'review'""",
            id=briefing_id, run=run, status=status.value, actor=actor,
        )

    async def finish_briefing(
        self, briefing_id: UUID, run: int, status: BriefingStatus, content: Mapping[str, Any] | None, error: str | None
    ) -> bool:
        return await self._changed(
            """UPDATE newsroom_monitor_briefings SET status = %(status)s, error = %(error)s,
                 content = coalesce(%(content)s, content)
               WHERE org_id = %(org)s AND id = %(id)s AND run = %(run)s AND status = 'working'""",
            id=briefing_id, run=run, status=status.value, error=error,
            content=Jsonb(dict(content)) if content is not None else None,
        )

    async def delete_briefing(self, briefing_id: UUID) -> bool:
        return await self._changed(
            "DELETE FROM newsroom_monitor_briefings WHERE org_id = %(org)s AND id = %(id)s", id=briefing_id
        )


def _source(row: Row) -> Source:
    values: Row = row | {"items": row["items"] or 0}
    return Source(**values)


def _item(row: Row) -> Item:
    values: Row = row | {"developments": [Development(**d) for d in row["developments"]]}
    return Item(**values)


def _story(row: Row) -> Story:
    values: Row = row | {"status": StoryStatus(row["status"])}
    return Story(**values)


def _briefing(row: Row) -> Row:
    return row | {"status": BriefingStatus(row["status"])}


@dataclass(frozen=True)
class DeskSession:
    store: PostgresDesk
    jobs: PostgresJobs


class PostgresDeskUnits:
    def __init__(self, database: Database):
        self._database = database

    @asynccontextmanager
    async def __call__(self, org_id: UUID) -> AsyncIterator[DeskSession]:
        async with self._database.transaction(org_id) as connection:
            yield DeskSession(PostgresDesk(connection, org_id), PostgresJobs(connection))
