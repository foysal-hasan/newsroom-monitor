"""HTTP routes. They translate between JSON and the use cases, and nothing else."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, File, Form, Query, Response, UploadFile

from foundation.api.dependencies import PrincipalDep
from foundation.api.text import Text
from products.newsroom_monitor.application.briefings import Briefings
from products.newsroom_monitor.application.desk import Desk
from products.newsroom_monitor.application.sources import Sources

from .schemas import (
    BriefingIn,
    BriefingInfoOut,
    BriefingOut,
    HitOut,
    MergeIn,
    RefreshOut,
    RelatedOut,
    ReviewIn,
    SearchOut,
    SeenIn,
    SourceIn,
    SourceOut,
    StatusIn,
    StoryInfoOut,
    StoryOut,
    UploadOut,
    WatchIn,
    WatchOut,
    markdown_of,
)

Limit = Annotated[int, Query(ge=1, le=100)]
Before = Annotated[UUID | None, Query(description="The last id of the page before this one")]


def build_router(
    sources: Sources, desk: Desk, briefings: Briefings, sample: Sequence[tuple[str, bytes]]
) -> APIRouter:
    router = APIRouter(tags=["Newsroom monitor"])

    # Sources

    @router.get("/sources")
    async def list_sources(who: PrincipalDep) -> list[SourceOut]:
        """Feeds that are followed and sources that came from files."""
        return [SourceOut.model_validate(s) for s in await sources.all(who.org_id)]

    @router.post("/sources", status_code=202)
    async def follow(body: SourceIn, who: PrincipalDep) -> SourceOut:
        """The feed is read in the background now and then every 30 minutes. If it cannot be read, `last_error`
        says why."""
        return SourceOut.model_validate(await sources.follow(who.org_id, body.url, body.name))

    @router.delete("/sources/{source_id}", status_code=204)
    async def stop(source_id: UUID, who: PrincipalDep) -> None:
        """Its items stay on the desk."""
        await sources.stop(who.org_id, source_id)

    @router.post("/refresh", status_code=202)
    async def refresh(who: PrincipalDep) -> RefreshOut:
        """Reads all feeds now, except those that were read in the last 5 minutes."""
        return RefreshOut(feeds=await sources.refresh(who.org_id))

    @router.post("/files", status_code=202)
    async def add_files(
        files: Annotated[list[UploadFile], File()], who: PrincipalDep,
        name: Annotated[Text, Form(max_length=200)] = "",
    ) -> list[UploadOut]:
        """Saved RSS or Atom files, up to 5 MB together. Read each file until its status is not `working`."""
        data = [(f.filename or "", await f.read()) for f in files]
        return [UploadOut.model_validate(u) for u in await sources.upload(who.org_id, data, name)]

    @router.post("/files/sample", status_code=202)
    async def add_sample(who: PrincipalDep) -> list[UploadOut]:
        """Two days of news from an invented town."""
        return [UploadOut.model_validate(u) for u in await sources.upload(who.org_id, sample, "")]

    @router.get("/files/{file_id}")
    async def get_file(file_id: UUID, who: PrincipalDep) -> UploadOut:
        """Whether a file was read, and how many new items it had."""
        return UploadOut.model_validate(await sources.get_upload(who.org_id, file_id))

    # Stories

    @router.get("/stories")
    async def list_stories(
        who: PrincipalDep, view: Literal["active", "open", "followed", "archived", "all"] = "active",
        q: Annotated[Text, Query(max_length=200)] = "", before: Before = None, limit: Limit = 50,
    ) -> list[StoryInfoOut]:
        """Highest score first. `why` lists the parts of the score."""
        return [StoryInfoOut.model_validate(s) for s in await desk.stories(who.org_id, view, q, before, limit)]

    @router.get("/stories/{story_id}")
    async def get_story(story_id: UUID, who: PrincipalDep) -> StoryOut:
        """A story with its items, what each one added, and the figures on which sources differ."""
        return StoryOut.of(await desk.open(who.org_id, story_id))

    @router.get("/stories/{story_id}/related")
    async def related(story_id: UUID, who: PrincipalDep) -> list[RelatedOut]:
        """Other stories that may be about the same event."""
        return [RelatedOut.model_validate(r) for r in await desk.related(who.org_id, story_id)]

    @router.post("/stories/{story_id}/seen")
    async def seen(story_id: UUID, body: SeenIn, who: PrincipalDep) -> StoryOut:
        """Marks everything in the version you read as seen, for the whole team."""
        await desk.mark_seen(who.org_id, story_id, body.version)
        return StoryOut.of(await desk.open(who.org_id, story_id))

    @router.post("/stories/{story_id}/status")
    async def set_status(story_id: UUID, body: StatusIn, who: PrincipalDep) -> StoryOut:
        """Follows, archives or reopens a story. A new development also reopens an archived one."""
        await desk.set_status(who.org_id, story_id, body.version, body.status)
        return StoryOut.of(await desk.open(who.org_id, story_id))

    @router.post("/stories/{story_id}/merge")
    async def merge(story_id: UUID, body: MergeIn, who: PrincipalDep) -> StoryOut:
        """Moves all items into the other story and returns it."""
        await desk.merge(who.org_id, story_id, body.into)
        return StoryOut.of(await desk.open(who.org_id, body.into))

    @router.post("/stories/{story_id}/items/{item_id}/split")
    async def split(story_id: UUID, item_id: UUID, who: PrincipalDep) -> StoryOut:
        """Moves one item to a new story and returns that."""
        return StoryOut.of(await desk.open(who.org_id, await desk.split(who.org_id, story_id, item_id)))

    # Watch list and search

    @router.get("/watch")
    async def list_watch(who: PrincipalDep) -> list[WatchOut]:
        """Terms that move a story up."""
        return [WatchOut.model_validate(w) for w in await desk.watch(who.org_id)]

    @router.post("/watch", status_code=201)
    async def add_watch(body: WatchIn, who: PrincipalDep) -> list[WatchOut]:
        """Adds a term and returns the whole list. Stories are marked in the background."""
        return [WatchOut.model_validate(w) for w in await desk.add_watch(who.org_id, body.term)]

    @router.delete("/watch/{term_id}", status_code=204)
    async def remove_watch(term_id: UUID, who: PrincipalDep) -> None:
        """Stories that contain it lose the mark in the background."""
        await desk.remove_watch(who.org_id, term_id)

    @router.get("/search")
    async def search(
        who: PrincipalDep, q: Annotated[Text, Query(min_length=1, max_length=300)], limit: Limit = 20
    ) -> SearchOut:
        """Finds items by their words, and by meaning once the search text has been read in the background."""
        hits, meaning = await desk.search(who.org_id, q, limit)
        return SearchOut(meaning=meaning.value, results=[HitOut.of(h) for h in hits])

    # Briefings

    @router.post("/briefings", status_code=202)
    async def write_briefing(body: BriefingIn, who: PrincipalDep) -> BriefingOut:
        """Written in the background. Read it until its status is not `working`; then it waits for a review."""
        briefing = await briefings.start(who.org_id, who.actor, body.hours, body.max_stories, body.use_ai)
        return BriefingOut.of(briefing)

    @router.get("/briefings")
    async def list_briefings(who: PrincipalDep, before: Before = None, limit: Limit = 50) -> list[BriefingInfoOut]:
        """Newest first, without their text."""
        return [BriefingInfoOut.model_validate(b) for b in await briefings.list(who.org_id, before, limit)]

    @router.get("/briefings/{briefing_id}")
    async def get_briefing(briefing_id: UUID, who: PrincipalDep) -> BriefingOut:
        """One briefing as Markdown, with its status."""
        return BriefingOut.of(await briefings.get(who.org_id, briefing_id))

    @router.get("/briefings/{briefing_id}/markdown", response_class=Response)
    async def download(briefing_id: UUID, who: PrincipalDep) -> Response:
        """A version that is not approved says so at the top."""
        text = markdown_of(await briefings.get(who.org_id, briefing_id))
        headers = {"Content-Disposition": f'attachment; filename="briefing-{briefing_id}.md"'}
        return Response(text, media_type="text/markdown; charset=utf-8", headers=headers)

    @router.post("/briefings/{briefing_id}/review")
    async def review(briefing_id: UUID, body: ReviewIn, who: PrincipalDep) -> BriefingOut:
        """Approves, rejects or revises the version you read. `revise` sends the items to Anthropic. Only a person can
        approve, so API keys get 403."""
        if body.decision == "revise":
            return BriefingOut.of(await briefings.revise(who.org_id, briefing_id, body.version, body.note))
        approve = body.decision == "approve"
        if approve:
            who.require_person()
        return BriefingOut.of(await briefings.close(who.org_id, briefing_id, body.version, approve, who.actor))

    @router.delete("/briefings/{briefing_id}", status_code=204)
    async def delete_briefing(briefing_id: UUID, who: PrincipalDep) -> None:
        await briefings.delete(who.org_id, briefing_id)

    return router
