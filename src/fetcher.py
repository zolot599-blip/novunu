from __future__ import annotations

import calendar
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import gzip
import html
import logging
import re
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from src.models import AppConfig, Article, FeedSource, FetchStats, RegionConfig

try:
    import feedparser  # type: ignore
except ImportError:  # pragma: no cover - fallback used in minimal environments
    feedparser = None

logger = logging.getLogger(__name__)

_BLOCK_TAG_RE = re.compile(
    r"</?(?:p|div|br|li|ul|ol|h[1-6]|tr|td|th|blockquote|article|section)[^>]*>",
    re.IGNORECASE,
)
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_TRACKING_PARAM_PREFIXES = ("utm_",)
_TRACKING_PARAMS = {"fbclid", "gclid", "mc_cid", "mc_eid"}

_ATOM_NS = "{http://www.w3.org/2005/Atom}"
_RDF_NS = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
_RSS1_NS = "{http://purl.org/rss/1.0/}"
_DC_NS = "{http://purl.org/dc/elements/1.1/}"
_CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}"


def clean_text(raw: str, max_len: int = 280) -> str:
    """Strip HTML tags, unescape entities, collapse whitespace, and truncate cleanly."""
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    with_breaks = _BLOCK_TAG_RE.sub(" ", unescaped)
    no_tags = _TAG_RE.sub("", with_breaks)
    normalized = _WS_RE.sub(" ", html.unescape(no_tags)).strip()
    if max_len > 0 and len(normalized) > max_len:
        cut = normalized[: max_len - 1].rsplit(" ", 1)[0].rstrip(",;:")
        if not cut:
            cut = normalized[: max_len - 1]
        return f"{cut}…"
    return normalized


def normalize_url(url: str) -> str:
    """Normalize a URL by removing tracking params, fragment, and trailing slash."""
    raw = url.strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith(_TRACKING_PARAM_PREFIXES)
        and k.lower() not in _TRACKING_PARAMS
    ]
    clean_path = parsed.path.rstrip("/") or "/"
    return urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            clean_path,
            parsed.params,
            urlencode(filtered_query),
            "",
        )
    )


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None

    try:
        dt = parsedate_to_datetime(text)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError, IndexError):
        pass

    iso_candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _parse_with_feedparser(
    xml_bytes: bytes, source: FeedSource, region: RegionConfig
) -> list[Article]:
    parsed = feedparser.parse(xml_bytes)
    articles: list[Article] = []
    for entry in getattr(parsed, "entries", []):
        title = clean_text(str(entry.get("title", "")), max_len=220)
        link = str(entry.get("link", "")).strip()
        if not title or not link:
            continue

        raw_summary = entry.get("summary") or entry.get("description") or ""
        if not raw_summary and entry.get("content"):
            content_list = entry.get("content")
            if isinstance(content_list, list) and content_list:
                raw_summary = content_list[0].get("value", "")

        published_dt: datetime | None = None
        time_struct = entry.get("published_parsed") or entry.get("updated_parsed")
        if time_struct is not None:
            try:
                published_dt = datetime.fromtimestamp(
                    calendar.timegm(time_struct), tz=timezone.utc
                )
            except (TypeError, ValueError, OverflowError):
                published_dt = None
        if published_dt is None:
            published_dt = _parse_datetime(
                entry.get("published") or entry.get("updated")
            )

        articles.append(
            Article(
                title=title,
                url=link,
                summary=clean_text(str(raw_summary), max_len=280),
                source_name=source.name,
                region_id=region.id,
                region_name=region.name,
                published_at=published_dt,
            )
        )
    return articles


def _find_child_text(elem: ET.Element, tags: tuple[str, ...]) -> str:
    for tag in tags:
        child = elem.find(tag)
        if child is not None and child.text:
            return child.text
    return ""


def _parse_with_stdlib_xml(
    xml_bytes: bytes, source: FeedSource, region: RegionConfig
) -> list[Article]:
    root = ET.fromstring(xml_bytes)
    articles: list[Article] = []

    if root.tag.endswith("feed"):
        entries = root.findall(f"{_ATOM_NS}entry") or root.findall("entry")
        for entry in entries:
            title = clean_text(
                _find_child_text(entry, (f"{_ATOM_NS}title", "title")), max_len=220
            )
            link = ""
            for link_el in entry.findall(f"{_ATOM_NS}link") + entry.findall("link"):
                rel = link_el.attrib.get("rel", "alternate")
                href = link_el.attrib.get("href", "").strip()
                if href and rel in ("alternate", ""):
                    link = href
                    break
                if href and not link:
                    link = href

            raw_summary = _find_child_text(
                entry,
                (
                    f"{_ATOM_NS}summary",
                    "summary",
                    f"{_ATOM_NS}content",
                    "content",
                ),
            )
            raw_date = _find_child_text(
                entry,
                (
                    f"{_ATOM_NS}published",
                    "published",
                    f"{_ATOM_NS}updated",
                    "updated",
                ),
            )
            if title and link:
                articles.append(
                    Article(
                        title=title,
                        url=link,
                        summary=clean_text(raw_summary, max_len=280),
                        source_name=source.name,
                        region_id=region.id,
                        region_name=region.name,
                        published_at=_parse_datetime(raw_date),
                    )
                )
        return articles

    items = (
        root.findall(".//item")
        or root.findall(f".//{_RSS1_NS}item")
        or root.findall(f"{_RDF_NS}item")
    )
    for item in items:
        title = clean_text(
            _find_child_text(item, ("title", f"{_RSS1_NS}title")), max_len=220
        )
        link = _find_child_text(item, ("link", f"{_RSS1_NS}link")).strip()
        if not link:
            guid = _find_child_text(item, ("guid",)).strip()
            if guid.startswith("http://") or guid.startswith("https://"):
                link = guid

        raw_summary = _find_child_text(
            item,
            (
                "description",
                f"{_RSS1_NS}description",
                f"{_CONTENT_NS}encoded",
            ),
        )
        raw_date = _find_child_text(
            item,
            (
                "pubDate",
                f"{_DC_NS}date",
                "updated",
            ),
        )
        if title and link:
            articles.append(
                Article(
                    title=title,
                    url=link,
                    summary=clean_text(raw_summary, max_len=280),
                    source_name=source.name,
                    region_id=region.id,
                    region_name=region.name,
                    published_at=_parse_datetime(raw_date),
                )
            )
    return articles


def parse_feed_xml(
    xml_bytes: bytes, source: FeedSource, region: RegionConfig
) -> list[Article]:
    """Parse RSS 2.0, Atom, or RDF 1.0 feed bytes into normalized Article objects."""
    if feedparser is not None:
        return _parse_with_feedparser(xml_bytes, source, region)
    return _parse_with_stdlib_xml(xml_bytes, source, region)


def fetch_single_feed(
    source: FeedSource, region: RegionConfig, timeout: int = 15
) -> list[Article]:
    """Download and parse a single RSS/Atom/RDF feed."""
    req = Request(
        source.url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (compatible; WorldNewsDigestBot/1.0; "
                "+https://github.com/world-news-digest-bot)"
            ),
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
            "Accept-Encoding": "gzip",
        },
    )
    with urlopen(req, timeout=timeout) as resp:
        payload = resp.read()
        encoding = (resp.headers.get("Content-Encoding") or "").lower()
        if encoding == "gzip" or payload[:2] == b"\x1f\x8b":
            payload = gzip.decompress(payload)
    return parse_feed_xml(payload, source, region)


def fetch_all_news(
    config: AppConfig,
    max_age_hours: int | None = None,
    now: datetime | None = None,
    feed_loader: Callable[[FeedSource, RegionConfig], list[Article]] | None = None,
) -> tuple[dict[str, list[Article]], FetchStats]:
    """Concurrently fetch, filter, and deduplicate articles across all regions."""
    age_hours = max_age_hours if max_age_hours is not None else config.max_age_hours
    reference_now = now or datetime.now(timezone.utc)
    cutoff = reference_now - timedelta(hours=age_hours)
    loader = feed_loader or fetch_single_feed

    tasks: list[tuple[RegionConfig, FeedSource]] = [
        (region, source) for region in config.regions for source in region.sources
    ]

    raw_by_region: dict[str, list[Article]] = {r.id: [] for r in config.regions}
    feeds_ok = 0
    failed_sources: list[str] = []

    with ThreadPoolExecutor(max_workers=8) as pool:
        future_map = {
            pool.submit(loader, source, region): (region, source)
            for region, source in tasks
        }
        for future in as_completed(future_map):
            region, source = future_map[future]
            try:
                feed_articles = future.result()
                feeds_ok += 1
            except Exception as exc:
                logger.warning("Failed feed %s (%s): %s", source.name, source.url, exc)
                failed_sources.append(f"{source.name}: {exc}")
                continue

            kept: list[Article] = []
            undated_count = 0
            for article in feed_articles:
                if article.published_at is not None:
                    if article.published_at < cutoff:
                        continue
                else:
                    if undated_count >= 5:
                        continue
                    undated_count += 1
                kept.append(article)
                if len(kept) >= config.max_items_per_feed:
                    break

            raw_by_region[region.id].extend(kept)

    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    articles_by_region: dict[str, list[Article]] = {}
    total_articles = 0

    for region in config.regions:
        candidates = raw_by_region[region.id]
        candidates.sort(
            key=lambda a: a.published_at or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
        deduped: list[Article] = []
        for article in candidates:
            norm_url = normalize_url(article.url)
            norm_title = article.title.strip().lower()
            if norm_url in seen_urls or norm_title in seen_titles:
                continue
            seen_urls.add(norm_url)
            seen_titles.add(norm_title)
            deduped.append(article)
            if len(deduped) >= config.max_items_per_region:
                break

        if deduped:
            articles_by_region[region.id] = deduped
            total_articles += len(deduped)

    stats = FetchStats(
        feeds_total=len(tasks),
        feeds_ok=feeds_ok,
        feeds_failed=len(failed_sources),
        articles_collected=total_articles,
        failed_sources=sorted(failed_sources),
    )

    if total_articles == 0:
        raise RuntimeError(
            f"No recent articles collected across {len(tasks)} feeds "
            f"(failed: {len(failed_sources)})."
        )

    return articles_by_region, stats
