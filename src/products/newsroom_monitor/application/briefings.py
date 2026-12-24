"""Briefings: a job writes and checks one, then an editor approves, rejects or asks for a change."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from foundation.application.ports import LanguageModel
from foundation.domain.errors import Conflict, InvalidInput, LimitReached, NotFound, Unavailable
from foundation.domain.plans import PLANS
from products.newsroom_monitor.domain.briefing import INSTRUCTIONS, Reply, build_prompt, content, verify
from products.newsroom_monitor.domain.develop import disagreements
from products.newsroom_monitor.domain.items import Briefing, BriefingInfo, BriefingStatus

from .ports import DeskUnits

PRODUCT = "newsroom-monitor"
BRIEFING_JOB = "newsroom_monitor.briefing"
MAX_DRAFTS = 2
NO_BRIEFING = "There is no such briefing."
HANDLED = "This version is not waiting for a review. Open the briefing again."


class Briefings:
    def __init__(self, units: DeskUnits, model: LanguageModel):
        self._units, self._model = units, model

    async def start(self, org_id: UUID, actor: str, hours: int, max_stories: int, use_ai: bool) -> Briefing:
        async with self._units(org_id) as unit:
            await unit.store.lock()
            limit = PLANS[await unit.store.plan()].storage_items
            if await unit.store.count_briefings() >= limit:
                raise LimitReached(f"Your plan keeps {limit:,} briefings. Delete some or upgrade.")
            briefing_id = await unit.store.add_briefing(hours, max_stories, use_ai, actor)
            await unit.jobs.add(BRIEFING_JOB, {"briefing_id": str(briefing_id), "run": 1}, org_id)
        return await self.get(org_id, briefing_id)

    async def get(self, org_id: UUID, briefing_id: UUID) -> Briefing:
        async with self._units(org_id) as unit:
            briefing = await unit.store.briefing(briefing_id)
        if briefing is None:
            raise NotFound(NO_BRIEFING)
        return briefing

    async def list(self, org_id: UUID, before: UUID | None, limit: int) -> list[BriefingInfo]:
        async with self._units(org_id) as unit:
            return await unit.store.briefings(before, limit)

    async def close(self, org_id: UUID, briefing_id: UUID, run: int, approve: bool, actor: str) -> Briefing:
        """`run` is the version that the editor read."""
        await self.get(org_id, briefing_id)
        status = BriefingStatus.APPROVED if approve else BriefingStatus.REJECTED
        async with self._units(org_id) as unit:
            if not await unit.store.close_briefing(briefing_id, run, status, actor):
                raise Conflict(HANDLED)
        return await self.get(org_id, briefing_id)

    async def revise(self, org_id: UUID, briefing_id: UUID, run: int, note: str) -> Briefing:
        if not note.strip():
            raise InvalidInput("Say what to change.")
        await self.get(org_id, briefing_id)
        async with self._units(org_id) as unit:
            following = await unit.store.revise_briefing(briefing_id, run, note.strip())
            if following is None:
                raise Conflict(HANDLED)
            await unit.jobs.add(BRIEFING_JOB, {"briefing_id": str(briefing_id), "run": following}, org_id)
        return await self.get(org_id, briefing_id)

    async def delete(self, org_id: UUID, briefing_id: UUID) -> None:
        async with self._units(org_id) as unit:
            if not await unit.store.delete_briefing(briefing_id):
                raise NotFound(NO_BRIEFING)

    async def write(self, org_id: UUID, briefing_id: UUID, run: int) -> None:
        async with self._units(org_id) as unit:
            briefing, plan = await unit.store.briefing(briefing_id), await unit.store.plan()
        if briefing is None or briefing.status is not BriefingStatus.WORKING or briefing.run != run:
            return
        written = briefing.content or await self._select(org_id, briefing)
        if written is None:
            await self._finish(org_id, briefing, BriefingStatus.FAILED, None, "There are no stories to brief yet.")
            return
        error = None
        if briefing.use_ai:
            lines, error = await self._summarize(org_id, plan, written, briefing.note)
            if lines is not None:
                written = {**written, **lines}
            elif briefing.content:  # A change that did not work leaves the earlier version in review.
                await self._finish(org_id, briefing, BriefingStatus.REVIEW, None, error)
                return
        await self._finish(org_id, briefing, BriefingStatus.REVIEW, written, error)

    async def give_up(self, org_id: UUID, briefing_id: UUID, run: int) -> None:
        async with self._units(org_id) as unit:
            briefing = await unit.store.briefing(briefing_id)
        if briefing and briefing.run == run:
            status = BriefingStatus.REVIEW if briefing.content else BriefingStatus.FAILED
            await self._finish(org_id, briefing, status, None, "The app failed while writing this briefing.")

    async def _select(self, org_id: UUID, briefing: Briefing) -> Mapping[str, Any] | None:
        async with self._units(org_id) as unit:
            found = await unit.store.recent_stories(briefing.hours, briefing.max_stories)
            if found is None:
                return None
            since, total, stories = found
            items = [await unit.store.story_items(story.id) for story in stories]
        return await asyncio.to_thread(
            lambda: content(since, total, [(s, own, disagreements(own)) for s, own in zip(stories, items, strict=True)])
        )

    async def _summarize(
        self, org_id: UUID, plan: str, written: Mapping[str, Any], note: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        """The checked sentences of the last answer, or why there are none."""
        result: dict[str, Any] | None = None
        failed: list[str] = []
        for _ in range(MAX_DRAFTS):
            try:
                reply = await self._model.structured(
                    org_id=org_id, plan=plan, product=PRODUCT, system=INSTRUCTIONS,
                    prompt=build_prompt(written["stories"], note, failed), schema=Reply,
                )
            except (LimitReached, Unavailable) as e:
                return result, e.message if result is None else None
            lines, failed = await asyncio.to_thread(verify, written["stories"], reply)
            result = {"lines": lines, "withheld": failed}
            if not failed:
                break
        return result, None

    async def _finish(
        self, org_id: UUID, briefing: Briefing, status: BriefingStatus, written: Mapping[str, Any] | None,
        error: str | None,
    ) -> None:
        async with self._units(org_id) as unit:
            await unit.store.finish_briefing(briefing.id, briefing.run, status, written, error)
