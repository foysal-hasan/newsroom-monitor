"""Request and response shapes."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from foundation.api.text import Text
from products.newsroom_monitor.application.desk import Hit, OpenStory
from products.newsroom_monitor.domain.briefing import MAX_STORIES, render
from products.newsroom_monitor.domain.items import Briefing, BriefingStatus, StoryStatus, UploadStatus


class FromObject(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class SourceIn(BaseModel):
    url: Text = Field(min_length=1, max_length=2000, description="An RSS or Atom feed on the public internet")
    name: Text = Field(default="", max_length=200, description="Without a name, the feed's own title is used")


class SourceOut(FromObject):
    id: UUID
    name: str
    url: str = Field(description="Empty for a source that comes from files")
    items: int
    latest: datetime | None
    last_checked: datetime | None
    last_error: str | None


class RefreshOut(BaseModel):
    feeds: int = Field(description="Feeds that are read now. Those read in the last 5 minutes are left out")


class UploadOut(FromObject):
    id: UUID
    file_name: str
    status: UploadStatus
    source: str | None
    added: int
    error: str | None


class StoryInfoOut(FromObject):
    id: UUID
    status: StoryStatus
    version: int
    title: str
    first_at: datetime
    latest_at: datetime
    item_count: int
    sources: list[str]
    independent_texts: int = Field(description="Texts that are left when near copies count once")
    development_count: int
    unseen: int
    watch_hits: list[str]
    score: int
    why: list[str] = Field(description="The parts of the score")


class DevelopmentOut(FromObject):
    kind: Literal["figure", "status", "name"]
    message: str


class ItemOut(FromObject):
    id: UUID
    source: str
    title: str
    summary: str
    url: str
    published: datetime
    revision: int
    seen: bool
    developments: list[DevelopmentOut]


class ReportOut(FromObject):
    source: str
    value: str
    item_id: UUID
    published: datetime


class DisagreementOut(FromObject):
    label: str
    reports: list[ReportOut]


class StoryOut(StoryInfoOut):
    items: list[ItemOut]
    disagreements: list[DisagreementOut]

    @classmethod
    def of(cls, opened: OpenStory) -> StoryOut:
        return cls(
            **StoryInfoOut.model_validate(opened.story).model_dump(),
            items=[ItemOut.model_validate(i) for i in opened.items],
            disagreements=[DisagreementOut.model_validate(d) for d in opened.disagreements],
        )


class SeenIn(BaseModel):
    version: int = Field(ge=0, le=2**31 - 1, description="The version you read. A newer one gives 409")


class StatusIn(SeenIn):
    status: StoryStatus


class MergeIn(BaseModel):
    into: UUID


class RelatedOut(FromObject):
    id: UUID
    title: str
    words: float | None = Field(description="Word similarity")
    meaning: float | None = Field(description="Similarity of meaning")


class WatchIn(BaseModel):
    term: Text = Field(min_length=2, max_length=100)


class WatchOut(FromObject):
    id: UUID
    term: str


class HitOut(BaseModel):
    id: UUID
    story_id: UUID | None
    source: str
    title: str
    summary: str
    published: datetime
    found_by: list[Literal["words", "meaning"]]

    @classmethod
    def of(cls, hit: Hit) -> HitOut:
        return cls(**{**vars(hit.item), "found_by": hit.found_by})


class SearchOut(BaseModel):
    meaning: Literal["used", "pending"] = Field(description="`pending`: ask again in a moment for more results")
    results: list[HitOut]


class BriefingIn(BaseModel):
    hours: int = Field(default=24, ge=1, le=24 * 365, description="Counted back from the newest item")
    max_stories: int = Field(default=8, ge=1, le=MAX_STORIES)
    use_ai: bool = Field(default=False, description="Add summaries. Sends the items to Anthropic")


class ReviewIn(BaseModel):
    version: int = Field(ge=1, le=2**31 - 1, description="The version you read. A newer one gives 409")
    decision: Literal["approve", "reject", "revise"]
    note: Text = Field(default="", max_length=2000, description="For `revise`: what the AI should change")


class BriefingInfoOut(FromObject):
    id: UUID
    status: BriefingStatus
    use_ai: bool
    created_by: str
    created_at: datetime
    handled_by: str | None


class BriefingOut(BriefingInfoOut):
    version: int
    error: str | None = Field(description="Why there is no AI summary or no new version")
    withheld: int = Field(description="AI sentences that failed the checks. They are listed at the end")
    markdown: str

    @classmethod
    def of(cls, briefing: Briefing) -> BriefingOut:
        written = briefing.content
        return cls(
            **BriefingInfoOut.model_validate(briefing).model_dump(), version=briefing.run, error=briefing.error,
            withheld=len(written.get("withheld", [])), markdown=markdown_of(briefing),
        )


def markdown_of(briefing: Briefing) -> str:
    return render(briefing.content, briefing.status is BriefingStatus.APPROVED) if briefing.content else ""
