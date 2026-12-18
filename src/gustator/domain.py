"""Shared data at the boundaries between capture, analysis and the library."""

import math
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Kind = Literal["Article", "PDF", "Podcast", "YouTube", "X", "Media", "Text"]
Origin = Literal[
    "article", "pdf", "post", "caption", "auto-caption", "transcript", "speech", "text"
]
Category = Literal["Argument", "Conclusion", "Open question", "Analysis", "Framing", "Discrepancy"]
WORDS_PER_MINUTE = 238


class GustatorError(Exception):
    """A safe, actionable explanation for the user, never raw provider output."""


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class Segment(Record):
    text: Text
    origin: Origin
    location: Text
    start: float | None = Field(ge=0)
    speaker: Text | None


class Source(Record):
    kind: Kind
    title: Text
    author: Text | None
    published: Text | None
    url: Text | None
    duration: float | None = Field(gt=0)
    coverage: Literal["full", "partial", "preview"]
    notes: list[Text]
    segments: list[Segment]

    @property
    def reading_minutes(self) -> int | None:
        if self.kind not in ("PDF", "Article", "Text", "X") or self.duration:
            return None
        words = sum(len(part.text.split()) for part in self.segments)
        return math.ceil(words / WORDS_PER_MINUTE)


class Citation(Record):
    segment: int = Field(ge=1, description="One-based index in the source")
    quote: Text


class Finding(Record):
    category: Category
    text: Text
    citations: list[Citation] = Field(min_length=1)


class Brief(Record):
    summary: Text
    topics: list[Text]
    findings: list[Finding] = Field(min_length=1)

    @property
    def text(self) -> str:
        return "\n".join([self.summary, *self.topics, *(f.text for f in self.findings)])

    @property
    def words(self) -> int:
        return len(self.text.split())


class Jump(Record):
    seconds: int = Field(ge=0)
    label: Text


class Preview(Record):
    summary: Text
    topics: list[Text]
    jumps: list[Jump]

    @property
    def text(self) -> str:
        return "\n".join([self.summary, *self.topics, *(j.label for j in self.jumps)])

    @property
    def words(self) -> int:
        return len(self.text.split())


class Submission(Record):
    url: str | None
    text: str | None
    post: str | None
    file_name: str | None
    episode: str | None


class Episode(Record):
    title: Text
    key: Text


class ChooseEpisode(GustatorError):
    def __init__(self, episodes: list[Episode]):
        super().__init__("Select an episode from this feed.")
        self.episodes = episodes
