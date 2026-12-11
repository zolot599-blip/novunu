from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class FeedSource:
    """Single RSS/Atom/RDF news feed configuration."""

    name: str
    url: str


@dataclass(frozen=True)
class RegionConfig:
    """World region with a list of configured news feeds."""

    id: str
    name: str
    sources: list[FeedSource]


@dataclass(frozen=True)
class AppConfig:
    """Application settings and region feed definitions."""

    max_age_hours: int
    max_items_per_feed: int
    max_items_per_region: int
    language: str
    regions: list[RegionConfig]


@dataclass
class Article:
    """Normalized article collected from an RSS/Atom/RDF feed."""

    title: str
    url: str
    summary: str
    source_name: str
    region_id: str
    region_name: str
    published_at: datetime | None
    article_id: int = 0


@dataclass
class FetchStats:
    """Summary of feed fetching outcome."""

    feeds_total: int
    feeds_ok: int
    feeds_failed: int
    articles_collected: int
    failed_sources: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SourceRef:
    """Verified reference back to an original news article."""

    name: str
    url: str


@dataclass(frozen=True)
class DigestItem:
    """Single summarized news item with verified source links."""

    country: str
    title: str
    summary: str
    sources: list[SourceRef]


@dataclass(frozen=True)
class RegionDigest:
    """Summarized news items grouped by world region."""

    region_name: str
    items: list[DigestItem]


@dataclass(frozen=True)
class BriefItem:
    """One-line world news brief."""

    country: str
    text: str
    sources: list[SourceRef]


@dataclass(frozen=True)
class DigestReport:
    """Complete structured daily world news digest."""

    headline_summary: str
    top_stories: list[DigestItem]
    regions: list[RegionDigest]
    one_line_briefs: list[BriefItem]
    model_used: str
