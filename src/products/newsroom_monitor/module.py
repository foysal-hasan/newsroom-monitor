"""Connects the parts of the newsroom monitor and hands them to the service."""

from __future__ import annotations

from pathlib import Path
from uuid import UUID

from foundation.infrastructure.jobs import Job
from foundation.infrastructure.web_fetch import WebFetch
from foundation.services import ProductModule, Services

from .api.routes import build_router
from .application.briefings import BRIEFING_JOB, PRODUCT, Briefings
from .application.desk import SEARCH_JOB, Desk
from .application.sorting import SORT_JOB, WATCH_JOB, Sorting
from .application.sources import READ_JOB, UPLOAD_JOB, Sources
from .infrastructure.feed_reader import WebFeedReader
from .infrastructure.store import PostgresDeskUnits

DATA = Path(__file__).parent / "data"


def create(services: Services) -> ProductModule:
    units = PostgresDeskUnits(services.database)
    sources = Sources(units, WebFeedReader(WebFetch(services.limiter)), services.limiter)
    sorting, desk = Sorting(units, services.embedder), Desk(units, services.embedder)
    briefings = Briefings(units, services.model)

    async def read_feed(job: Job) -> None:
        await sources.read_feed(_org(job), UUID(job.payload["source_id"]), job.payload["run"])

    async def read_feed_failed(job: Job) -> None:
        await sources.give_up(_org(job), UUID(job.payload["source_id"]), job.payload["run"])

    async def read_file(job: Job) -> None:
        await sources.read_upload(_org(job), UUID(job.payload["upload_id"]))

    async def read_file_failed(job: Job) -> None:
        await sources.give_up_upload(_org(job), UUID(job.payload["upload_id"]))

    async def sort(job: Job) -> None:
        await sorting.sort(_org(job))

    async def watch(job: Job) -> None:
        await sorting.find_watched(_org(job))

    async def search(job: Job) -> None:
        await desk.embed_search(_org(job), job.payload["text"])

    async def search_failed(job: Job) -> None:
        await desk.give_up_search(_org(job), job.payload["text"])

    async def write(job: Job) -> None:
        await briefings.write(_org(job), UUID(job.payload["briefing_id"]), job.payload["run"])

    async def write_failed(job: Job) -> None:
        await briefings.give_up(_org(job), UUID(job.payload["briefing_id"]), job.payload["run"])

    return ProductModule(
        slug=PRODUCT,
        name="Newsroom monitor",
        summary="Follow news feeds, see what each report adds to a story, and brief your editors with sources.",
        router=build_router(sources, desk, briefings, [(f.name, f.read_bytes()) for f in sorted(DATA.glob("*.xml"))]),
        jobs={
            READ_JOB: read_feed, UPLOAD_JOB: read_file, SORT_JOB: sort, WATCH_JOB: watch, SEARCH_JOB: search,
            BRIEFING_JOB: write,
        },
        failed_jobs={
            READ_JOB: read_feed_failed, UPLOAD_JOB: read_file_failed, SEARCH_JOB: search_failed,
            BRIEFING_JOB: write_failed,
        },
    )


def _org(job: Job) -> UUID:
    if job.org_id is None:
        raise ValueError(f"{job.kind} needs an organization")
    return job.org_id
