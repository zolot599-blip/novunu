from __future__ import annotations

from dataclasses import dataclass
import gzip
import json
import logging
from typing import Any, Callable
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

_INCLUDE_KEYWORDS = (
    "ukraine",
    "ukrainian",
    "zelensky",
    "zelenskyy",
    "kyiv",
    "kiev",
    "donbas",
    "donetsk",
    "luhansk",
    "crimea",
    "kharkiv",
    "kherson",
    "zaporizhzhia",
    "ceasefire",
    "russia-ukraine",
    "ukrainian-russian",
)

_EXCLUDE_KEYWORDS = (
    "world cup",
    "eurovision",
    "uefa",
    "fifa",
    "olympics",
    "champions league",
    "boxing",
    "tennis",
    "nba",
    "nfl",
    "football match",
    "win against",
    "qualify for",
    "premier league",
    "euro 20",
    "medal",
)


@dataclass(frozen=True)
class PredictionMarket:
    """Normalized prediction market entry related to Ukraine."""

    platform: str
    question: str
    odds_text: str
    volume_usd: float | None
    url: str
    end_date: str | None = None


def _is_relevant_ukraine_market(title: str) -> bool:
    lowered = title.lower()
    if not any(kw in lowered for kw in _INCLUDE_KEYWORDS):
        return False
    if any(kw in lowered for kw in _EXCLUDE_KEYWORDS):
        return False
    return True


def _parse_json_list(val: Any) -> list[Any]:
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        text = val.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return parsed
        except ValueError:
            return []
    return []


def _http_get_json(url: str, timeout: int = 15) -> Any:
    req = Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (compatible; WorldNewsDigestBot/1.0; "
                "+https://github.com/world-news-digest-bot)"
            ),
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        },
    )
    with urlopen(req, timeout=timeout) as resp:
        payload = resp.read()
        encoding = (resp.headers.get("Content-Encoding") or "").lower()
        if encoding == "gzip" or payload[:2] == b"\x1f\x8b":
            payload = gzip.decompress(payload)
    return json.loads(payload.decode("utf-8"))


def _format_pct(prob: float) -> str:
    pct = max(0.0, min(100.0, prob * 100.0))
    if pct < 1.0 and pct > 0.0:
        return f"{pct:.1f}%"
    return f"{round(pct):.0f}%"


def _extract_yes_prob(outcomes: list[Any], prices: list[Any]) -> float | None:
    if not outcomes or not prices or len(outcomes) != len(prices):
        return None
    for idx, outcome in enumerate(outcomes):
        if str(outcome).strip().lower() == "yes":
            try:
                return float(prices[idx])
            except (TypeError, ValueError):
                return None
    try:
        return float(prices[0])
    except (TypeError, ValueError):
        return None


def parse_polymarket_payload(
    data: dict[str, Any], limit: int = 10
) -> list[PredictionMarket]:
    """Parse Polymarket Gamma /public-search payload into PredictionMarket entries."""
    events = data.get("events") or []
    candidates: list[tuple[float, PredictionMarket]] = []

    for event in events:
        if not isinstance(event, dict):
            continue
        title = str(event.get("title") or "").strip()
        slug = str(event.get("slug") or "").strip()
        if not title or not slug:
            continue
        if event.get("closed") is True:
            continue
        if not _is_relevant_ukraine_market(title):
            continue

        try:
            volume_usd = float(event.get("volume")) if event.get("volume") is not None else None
        except (TypeError, ValueError):
            volume_usd = None

        end_date_raw = event.get("endDate")
        end_date = str(end_date_raw)[:10] if end_date_raw else None

        markets = [
            m
            for m in (event.get("markets") or [])
            if isinstance(m, dict) and m.get("closed") is not True
        ]
        if not markets:
            continue

        if len(markets) == 1:
            m = markets[0]
            outcomes = _parse_json_list(m.get("outcomes"))
            prices = _parse_json_list(m.get("outcomePrices"))
            yes_p = _extract_yes_prob(outcomes, prices)
            if yes_p is not None and len(outcomes) == 2 and {
                str(o).strip().lower() for o in outcomes
            } == {"yes", "no"}:
                odds_text = f"Так: {_format_pct(yes_p)} / Ні: {_format_pct(1.0 - yes_p)}"
            elif outcomes and prices and len(outcomes) == len(prices):
                parts: list[str] = []
                for o, p in list(zip(outcomes, prices))[:4]:
                    try:
                        parts.append(f"{o}: {_format_pct(float(p))}")
                    except (TypeError, ValueError):
                        continue
                odds_text = " | ".join(parts)
            else:
                continue
        else:
            sub_items: list[tuple[float, str]] = []
            for m in markets:
                outcomes = _parse_json_list(m.get("outcomes"))
                prices = _parse_json_list(m.get("outcomePrices"))
                yes_p = _extract_yes_prob(outcomes, prices)
                if yes_p is None:
                    continue
                label = str(m.get("groupItemTitle") or m.get("question") or "").strip()
                if not label:
                    continue
                if len(label) > 42:
                    label = label[:39].rstrip() + "…"
                sub_items.append((yes_p, f"{label}: {_format_pct(yes_p)}"))
            if not sub_items:
                continue
            odds_text = " | ".join(text for _, text in sub_items[:4])

        if not odds_text:
            continue

        market_obj = PredictionMarket(
            platform="Polymarket",
            question=title,
            odds_text=odds_text,
            volume_usd=volume_usd,
            url=f"https://polymarket.com/event/{slug}",
            end_date=end_date,
        )
        candidates.append((volume_usd or 0.0, market_obj))

    candidates.sort(key=lambda item: item[0], reverse=True)
    return [m for _, m in candidates[:limit]]


def fetch_polymarket_ukraine(
    limit: int = 10, timeout: int = 15
) -> list[PredictionMarket]:
    """Fetch active Ukraine prediction markets from Polymarket Gamma API."""
    url = (
        "https://gamma-api.polymarket.com/public-search"
        "?q=Ukraine&events_status=active&limit_per_type=25"
    )
    data = _http_get_json(url, timeout=timeout)
    if not isinstance(data, dict):
        return []
    return parse_polymarket_payload(data, limit=limit)


def parse_manifold_payload(
    data: list[dict[str, Any]], limit: int = 6
) -> list[PredictionMarket]:
    """Parse Manifold /v0/search-markets payload into PredictionMarket entries."""
    results: list[PredictionMarket] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        if item.get("isResolved") is True:
            continue
        question = str(item.get("question") or "").strip()
        url = str(item.get("url") or "").strip()
        if not question or not url:
            continue
        if not _is_relevant_ukraine_market(question):
            continue

        odds_text = ""
        prob = item.get("probability")
        if prob is not None:
            try:
                odds_text = f"Так: {_format_pct(float(prob))}"
            except (TypeError, ValueError):
                odds_text = ""
        elif isinstance(item.get("answers"), list) and item["answers"]:
            ans_parts: list[str] = []
            sorted_ans = sorted(
                [a for a in item["answers"] if isinstance(a, dict)],
                key=lambda a: float(a.get("probability") or 0.0),
                reverse=True,
            )
            for ans in sorted_ans[:3]:
                txt = str(ans.get("text") or "").strip()
                p = ans.get("probability")
                if txt and p is not None:
                    try:
                        ans_parts.append(f"{txt[:30]}: {_format_pct(float(p))}")
                    except (TypeError, ValueError):
                        continue
            odds_text = " | ".join(ans_parts)

        if not odds_text:
            continue

        try:
            volume = float(item.get("volume")) if item.get("volume") is not None else None
        except (TypeError, ValueError):
            volume = None

        results.append(
            PredictionMarket(
                platform="Manifold Markets",
                question=question,
                odds_text=odds_text,
                volume_usd=volume,
                url=url,
            )
        )
        if len(results) >= limit:
            break
    return results


def fetch_manifold_ukraine(
    limit: int = 6, timeout: int = 15
) -> list[PredictionMarket]:
    """Fetch open Ukraine prediction markets from Manifold Markets."""
    url = (
        "https://api.manifold.markets/v0/search-markets"
        "?term=Ukraine&filter=open&sort=liquidity&limit=15"
    )
    data = _http_get_json(url, timeout=timeout)
    if not isinstance(data, list):
        return []
    return parse_manifold_payload(data, limit=limit)


def parse_metaculus_payload(
    data: dict[str, Any], limit: int = 5
) -> list[PredictionMarket]:
    """Parse Metaculus /api/posts/ payload into PredictionMarket entries."""
    posts = data.get("results") or []
    results: list[PredictionMarket] = []

    for post in posts:
        if not isinstance(post, dict):
            continue
        post_id = post.get("id")
        title = str(post.get("title") or "").strip()
        if not title or post_id is None:
            continue
        if not _is_relevant_ukraine_market(title):
            continue

        question = post.get("question")
        if not isinstance(question, dict):
            continue

        prob_val: float | None = None
        aggregations = question.get("aggregations")
        if isinstance(aggregations, dict):
            rw = aggregations.get("recency_weighted")
            if isinstance(rw, dict):
                latest = rw.get("latest")
                if isinstance(latest, dict):
                    centers = latest.get("centers")
                    if isinstance(centers, list) and centers:
                        try:
                            prob_val = float(centers[0])
                        except (TypeError, ValueError):
                            prob_val = None

        if prob_val is None:
            cp = question.get("community_prediction")
            if isinstance(cp, dict):
                full = cp.get("full")
                if isinstance(full, dict) and full.get("q2") is not None:
                    try:
                        prob_val = float(full["q2"])
                    except (TypeError, ValueError):
                        prob_val = None

        if prob_val is None:
            continue

        q_type = str(question.get("type") or "").lower()
        if q_type == "binary" or 0.0 <= prob_val <= 1.0:
            odds_text = f"Прогноз спільноти: {_format_pct(prob_val)}"
        else:
            odds_text = f"Медіана спільноти: {prob_val:.2f}"

        results.append(
            PredictionMarket(
                platform="Metaculus",
                question=title,
                odds_text=odds_text,
                volume_usd=None,
                url=f"https://www.metaculus.com/questions/{post_id}/",
            )
        )
        if len(results) >= limit:
            break

    return results


def fetch_metaculus_ukraine(
    limit: int = 5, timeout: int = 15
) -> list[PredictionMarket]:
    """Fetch open Ukraine forecasts from Metaculus public API."""
    url = (
        "https://www.metaculus.com/api/posts/"
        "?search=Ukraine&statuses=open&limit=10&with_cp=true"
    )
    data = _http_get_json(url, timeout=timeout)
    if not isinstance(data, dict):
        return []
    return parse_metaculus_payload(data, limit=limit)


def fetch_all_ukraine_markets(
    fetchers: list[tuple[str, Callable[[], list[PredictionMarket]]]] | None = None,
) -> tuple[list[PredictionMarket], list[str]]:
    """Fetch Ukraine prediction markets across platforms without failing on single errors."""
    active_fetchers = fetchers or [
        ("Polymarket", fetch_polymarket_ukraine),
        ("Manifold Markets", fetch_manifold_ukraine),
        ("Metaculus", fetch_metaculus_ukraine),
    ]

    markets: list[PredictionMarket] = []
    errors: list[str] = []
    seen_urls: set[str] = set()

    for name, fn in active_fetchers:
        try:
            items = fn()
            for item in items:
                if item.url in seen_urls:
                    continue
                seen_urls.add(item.url)
                markets.append(item)
        except Exception as exc:
            logger.warning("Failed prediction market %s: %s", name, exc)
            errors.append(f"{name}: {exc}")

    return markets, errors
