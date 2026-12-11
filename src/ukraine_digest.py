from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import html
import json
import logging
import os
from pathlib import Path
import re
from typing import Any, Callable
from zoneinfo import ZoneInfo

from src.config import load_config, load_env_file
from src.fetcher import fetch_all_news
from src.formatter import _is_safe_http_url, _split_oversized_block
from src.markets import PredictionMarket, fetch_all_ukraine_markets
from src.models import AppConfig, Article, DigestItem, FetchStats, SourceRef
from src.notifier import save_preview, send_email, send_telegram
from src.summarizer import DEFAULT_MODELS, _default_gemini_caller, _resolve_sources

logger = logging.getLogger(__name__)

_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


@dataclass(frozen=True)
class PerspectivePoint:
    """Single international or domestic viewpoint on a Ukraine topic."""

    viewpoint: str
    summary: str
    sources: list[SourceRef]


@dataclass(frozen=True)
class PerspectiveTopic:
    """Topic comparing differing global viewpoints around Ukraine."""

    topic: str
    comparison: str
    viewpoints: list[PerspectivePoint]


@dataclass(frozen=True)
class PeaceOutlook:
    """Balanced summary of prospects for ending the war."""

    assessment: str
    optimistic_signals: list[str]
    skeptical_signals: list[str]
    sources: list[SourceRef]


@dataclass(frozen=True)
class MarketHighlight:
    """Verified prediction market highlight with Ukrainian translation and note."""

    platform: str
    question_uk: str
    odds: str
    note: str
    url: str
    volume_usd: float | None


@dataclass(frozen=True)
class UkraineDigestReport:
    """Complete structured Ukraine-focused global perspectives & markets digest."""

    headline_summary: str
    world_perspectives: list[PerspectiveTopic]
    peace_outlook: PeaceOutlook
    market_summary: str
    market_highlights: list[MarketHighlight]
    key_developments: list[DigestItem]
    model_used: str


def build_ukraine_prompt(
    articles_by_region: dict[str, list[Article]],
    config: AppConfig,
    markets: list[PredictionMarket],
    date_str: str,
) -> tuple[str, dict[int, Article], dict[str, PredictionMarket]]:
    """Build Ukrainian editorial prompt covering world perspectives and prediction markets."""
    id_map: dict[int, Article] = {}
    next_id = 1
    article_blocks: list[str] = []

    for region in config.regions:
        articles = articles_by_region.get(region.id, [])
        if not articles:
            continue
        lines: list[str] = [f"### Група джерел: {region.name}"]
        for article in articles:
            article.article_id = next_id
            id_map[next_id] = article
            summary_part = f" | Опис: {article.summary}" if article.summary else ""
            lines.append(
                f"[{next_id}] ({article.source_name}) {article.title}{summary_part}"
            )
            next_id += 1
        article_blocks.append("\n".join(lines))

    market_map: dict[str, PredictionMarket] = {}
    market_lines: list[str] = []
    for idx, market in enumerate(markets, start=1):
        mid = f"M{idx}"
        market_map[mid] = market
        vol_str = f" | Обсяг: ${market.volume_usd:,.0f}" if market.volume_usd else ""
        end_str = f" | Дата: {market.end_date}" if market.end_date else ""
        market_lines.append(
            f"[{mid}] ({market.platform}) {market.question} | Коефіцієнти: {market.odds_text}{vol_str}{end_str}"
        )

    articles_text = "\n\n".join(article_blocks) if article_blocks else "(Новини не знайдено)"
    markets_text = (
        "\n".join(market_lines)
        if market_lines
        else "(Дані бірж прогнозів тимчасово недоступні)"
    )

    prompt = f"""Ти — нейтральний міжнародний політичний аналітик і редактор, який готує щоденний огляд виключно про Україну очима всього світу.
Сьогодні {date_str}. Нижче наведено статті з різних країн і політичних таборів (з ID виду [1], [2]...) та реальні дані з бірж прогнозів (з ID виду [M1], [M2]...).

Твоє завдання — скласти чесний, збалансований аналітичний дайджест українською мовою (на 4–5 хвилин читання), щоб читач бачив:
1. Як про Україну зараз пишуть у різних частинах світу і в чому саме розходяться різні точки зору (США мейнстрім vs консерватори/скептики, Європа, Глобальний Південь/Азія, трактування позиції Москви в міжнародних медіа, український погляд).
2. Які реальні перспективи щодо переговорів та закінчення війни проглядаються сьогодні (аргументи «за» швидке просування до миру та скептичні аргументи/ризики затягування).
3. Що про Україну та припинення вогню показують біржі прогнозів (Polymarket, Manifold Markets, Metaculus).

Суворі правила:
- Пиши нейтрально, без пропаганди й прикрашання; не приховуй незручні або скептичні закордонні оцінки — навпаки, чітко зіставляй їх із позицією союзників і України.
- Посилайся на статті ВИКЛЮЧНО через цілі числа в `source_ids`, а на ринки прогнозів — ВИКЛЮЧНО через рядкові ID (`"M1"`, `"M2"`) у `market_id`. Не вигадуй URL, числа й імовірності!
- Для `odds` у `market_highlights` точно перенеси/переклади цифри коефіцієнтів саме з відповідного рядка `[M...]`.
- Поверни ТІЛЬКИ валідний JSON (без тексту поза JSON) за такою схемою:

{{
  "headline_summary": "2 речення: загальна картина дня щодо України у світових медіа та на ринках прогнозів.",
  "world_perspectives": [
    {{
      "topic": "Назва теми зіставлення (напр. Переговори та гарантії безпеки / Військова та фінансова підтримка)",
      "comparison": "1-2 речення про головну розбіжність між таборами чи регіонами.",
      "viewpoints": [
        {{
          "viewpoint": "Назва табору/регіону (напр. США: мейнстрім / США: скептики / Європа / Азія та Глобальний Південь / Позиція РФ у західних медіа / Україна)",
          "summary": "1-2 речення з їхніми аргументами та акцентами.",
          "source_ids": [1, 3]
        }}
      ]
    }}
  ],
  "peace_outlook": {{
    "assessment": "2 речення: твереза оцінка поточних шансів на припинення вогню чи мирну угоду.",
    "optimistic_signals": ["Конкретний сигнал чи фактор на користь наближення переговорів/перемир'я"],
    "skeptical_signals": ["Конкретна перешкода чи ризик затягування війни"],
    "source_ids": [4, 7]
  }},
  "market_summary": "1-2 речення про загальні настрої на біржах прогнозів щодо України та миру.",
  "market_highlights": [
    {{
      "market_id": "M1",
      "question_uk": "Точний переклад питання ринку українською",
      "odds": "Точні відсотки з [M1] (напр. Так: 34% / Ні: 66%)",
      "note": "1 коротке речення, що означає цей коефіцієнт у контексті новин."
    }}
  ],
  "key_developments": [
    {{
      "country": "Країна/Світ",
      "title": "Короткий факт дня",
      "summary": "1-2 речення про важливу подію, яка не увійшла вище.",
      "source_ids": [10]
    }}
  ]
}}

Обсяг:
- `world_perspectives`: 2–3 теми, у кожній по 3–4 різні точки зору (`viewpoints`).
- `optimistic_signals`: 2–3 пункти; `skeptical_signals`: 2–3 пункти.
- `market_highlights`: 4–6 найцікавіших активних ринків із наданого списку `[M...]` (або порожній масив, якщо ринків немає).
- `key_developments`: 3–4 пункти.

ОСЬ СТАТТІ З РІЗНИХ РЕГІОНІВ ТА ТОЧОК ЗОРУ:

{articles_text}

ОСЬ ДАНІ БІРЖ ПРОГНОЗІВ:

{markets_text}
"""
    return prompt, id_map, market_map


def _clean_str_list(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if str(item).strip()]


def parse_ukraine_json(
    raw_text: str,
    id_map: dict[int, Article],
    market_map: dict[str, PredictionMarket],
    model_used: str,
) -> UkraineDigestReport:
    """Parse Gemini JSON response and verify all article and prediction market links."""
    cleaned = _JSON_FENCE_RE.sub("", raw_text.strip()).strip()
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("Ukraine digest JSON root must be an object")

    headline_summary = str(data.get("headline_summary", "")).strip()

    world_perspectives: list[PerspectiveTopic] = []
    for raw_topic in data.get("world_perspectives") or []:
        if not isinstance(raw_topic, dict):
            continue
        topic_name = str(raw_topic.get("topic", "")).strip()
        comparison = str(raw_topic.get("comparison", "")).strip()
        viewpoints: list[PerspectivePoint] = []
        for raw_vp in raw_topic.get("viewpoints") or []:
            if not isinstance(raw_vp, dict):
                continue
            vp_name = str(raw_vp.get("viewpoint", "")).strip()
            vp_summary = str(raw_vp.get("summary", "")).strip()
            if not vp_name or not vp_summary:
                continue
            viewpoints.append(
                PerspectivePoint(
                    viewpoint=vp_name,
                    summary=vp_summary,
                    sources=_resolve_sources(raw_vp.get("source_ids"), id_map),
                )
            )
        if topic_name and viewpoints:
            world_perspectives.append(
                PerspectiveTopic(
                    topic=topic_name,
                    comparison=comparison,
                    viewpoints=viewpoints,
                )
            )

    raw_peace = data.get("peace_outlook") or {}
    if not isinstance(raw_peace, dict):
        raw_peace = {}
    peace_outlook = PeaceOutlook(
        assessment=str(raw_peace.get("assessment", "")).strip(),
        optimistic_signals=_clean_str_list(raw_peace.get("optimistic_signals")),
        skeptical_signals=_clean_str_list(raw_peace.get("skeptical_signals")),
        sources=_resolve_sources(raw_peace.get("source_ids"), id_map),
    )

    market_summary = str(data.get("market_summary", "")).strip()
    market_highlights: list[MarketHighlight] = []
    seen_market_ids: set[str] = set()
    for raw_mh in data.get("market_highlights") or []:
        if not isinstance(raw_mh, dict):
            continue
        mid = str(raw_mh.get("market_id", "")).strip().upper()
        if not mid or mid in seen_market_ids or mid not in market_map:
            continue
        seen_market_ids.add(mid)
        market_obj = market_map[mid]
        question_uk = str(raw_mh.get("question_uk", "")).strip() or market_obj.question
        odds = str(raw_mh.get("odds", "")).strip() or market_obj.odds_text
        note = str(raw_mh.get("note", "")).strip()
        market_highlights.append(
            MarketHighlight(
                platform=market_obj.platform,
                question_uk=question_uk,
                odds=odds,
                note=note,
                url=market_obj.url,
                volume_usd=market_obj.volume_usd,
            )
        )

    key_developments: list[DigestItem] = []
    for raw_dev in data.get("key_developments") or []:
        if not isinstance(raw_dev, dict):
            continue
        title = str(raw_dev.get("title", "")).strip()
        summary = str(raw_dev.get("summary", "")).strip()
        country = str(raw_dev.get("country", "")).strip() or "Світ"
        if not title or not summary:
            continue
        key_developments.append(
            DigestItem(
                country=country,
                title=title,
                summary=summary,
                sources=_resolve_sources(raw_dev.get("source_ids"), id_map),
            )
        )

    if not world_perspectives and not peace_outlook.assessment and not key_developments:
        raise ValueError("Ukraine digest JSON contained no analytical sections")

    return UkraineDigestReport(
        headline_summary=headline_summary,
        world_perspectives=world_perspectives,
        peace_outlook=peace_outlook,
        market_summary=market_summary,
        market_highlights=market_highlights,
        key_developments=key_developments,
        model_used=model_used,
    )


def summarize_ukraine_news(
    articles_by_region: dict[str, list[Article]],
    config: AppConfig,
    markets: list[PredictionMarket],
    date_str: str,
    api_key: str | None = None,
    preferred_model: str | None = None,
    generate_fn: Callable[[str, str], str] | None = None,
) -> UkraineDigestReport:
    """Summarize Ukraine multi-perspective news and prediction markets via Gemini."""
    prompt, id_map, market_map = build_ukraine_prompt(
        articles_by_region, config, markets, date_str
    )
    if not id_map:
        raise ValueError("Cannot summarize empty Ukraine article collection")

    if generate_fn is None:
        resolved_key = (api_key or os.getenv("GEMINI_API_KEY") or "").strip()
        if not resolved_key:
            raise RuntimeError(
                "GEMINI_API_KEY is missing. Set it in .env or GitHub Secrets."
            )
        caller = _default_gemini_caller(resolved_key)
    else:
        caller = generate_fn

    pref = (preferred_model or os.getenv("GEMINI_MODEL") or "").strip()
    candidates: list[str] = []
    for name in ([pref] if pref else []) + DEFAULT_MODELS:
        if name and name not in candidates:
            candidates.append(name)

    errors: list[str] = []
    for model_name in candidates:
        try:
            logger.info("Generating Ukraine digest with model %s...", model_name)
            raw_text = caller(model_name, prompt)
            if not raw_text or not raw_text.strip():
                raise ValueError("Empty response from model")
            return parse_ukraine_json(
                raw_text, id_map, market_map, model_used=model_name
            )
        except Exception as exc:
            logger.warning("Model %s failed: %s", model_name, exc)
            errors.append(f"{model_name}: {exc}")

    raise RuntimeError(
        "All Gemini models failed to produce a valid Ukraine digest: "
        + " | ".join(errors)
    )


def _format_tg_sources(sources: list[SourceRef]) -> str:
    if not sources:
        return ""
    parts: list[str] = []
    for src in sources:
        name = html.escape(src.name)
        if _is_safe_http_url(src.url):
            href = html.escape(src.url.strip(), quote=True)
            parts.append(f'<a href="{href}">{name}</a>')
        else:
            parts.append(name)
    return ", ".join(parts)


def format_ukraine_telegram_messages(
    report: UkraineDigestReport,
    date_str: str,
    max_length: int = 4000,
) -> list[str]:
    """Format Ukraine perspectives & prediction markets digest into Telegram HTML chunks."""
    blocks: list[str] = []

    header = [f"<b>🇺🇦 Україна очима світу — {html.escape(date_str)}</b>"]
    if report.headline_summary:
        header.append(f"<i>{html.escape(report.headline_summary)}</i>")
    blocks.append("\n\n".join(header))

    if report.world_perspectives:
        for idx, topic in enumerate(report.world_perspectives):
            lines: list[str] = []
            if idx == 0:
                lines.append("<b>🧭 Різні точки зору у світі</b>")
            topic_head = f"<b>{html.escape(topic.topic)}</b>"
            if topic.comparison:
                topic_head += f"\n<i>{html.escape(topic.comparison)}</i>"
            lines.append(topic_head)

            for vp in topic.viewpoints:
                src_html = _format_tg_sources(vp.sources)
                src_suffix = f" ({src_html})" if src_html else ""
                lines.append(
                    f"• <b>{html.escape(vp.viewpoint)}:</b> {html.escape(vp.summary)}{src_suffix}"
                )
            blocks.append("\n\n".join(lines))

    peace = report.peace_outlook
    if peace.assessment or peace.optimistic_signals or peace.skeptical_signals:
        peace_lines = ["<b>🕊 Перспективи закінчення війни</b>"]
        if peace.assessment:
            src_html = _format_tg_sources(peace.sources)
            src_suffix = f" ({src_html})" if src_html else ""
            peace_lines.append(f"{html.escape(peace.assessment)}{src_suffix}")
        if peace.optimistic_signals:
            peace_lines.append(
                "<b>Сигнали на користь миру:</b>\n"
                + "\n".join(f"+ {html.escape(s)}" for s in peace.optimistic_signals)
            )
        if peace.skeptical_signals:
            peace_lines.append(
                "<b>Ризики затягування:</b>\n"
                + "\n".join(f"− {html.escape(s)}" for s in peace.skeptical_signals)
            )
        blocks.append("\n\n".join(peace_lines))

    if report.market_highlights or report.market_summary:
        mkt_lines = ["<b>📊 Біржі прогнозів</b>"]
        if report.market_summary:
            mkt_lines.append(f"<i>{html.escape(report.market_summary)}</i>")
        for mh in report.market_highlights:
            platform_esc = html.escape(mh.platform)
            if _is_safe_http_url(mh.url):
                platform_tag = (
                    f'<a href="{html.escape(mh.url, quote=True)}">{platform_esc}</a>'
                )
            else:
                platform_tag = platform_esc
            vol_part = f" · обсяг ${mh.volume_usd:,.0f}" if mh.volume_usd else ""
            note_part = f"\n{html.escape(mh.note)}" if mh.note else ""
            mkt_lines.append(
                f"• <b>{html.escape(mh.question_uk)}</b>\n"
                f"Коефіцієнти: <b>{html.escape(mh.odds)}</b> ({platform_tag}{vol_part}){note_part}"
            )
        blocks.append("\n\n".join(mkt_lines))

    if report.key_developments:
        dev_lines = ["<b>📌 Ключові події дня</b>"]
        for item in report.key_developments:
            src_html = _format_tg_sources(item.sources)
            src_suffix = f" ({src_html})" if src_html else ""
            dev_lines.append(
                f"• <b>[{html.escape(item.country)}] {html.escape(item.title)}</b> — "
                f"{html.escape(item.summary)}{src_suffix}"
            )
        blocks.append("\n\n".join(dev_lines))

    messages: list[str] = []
    current = ""
    for block in blocks:
        for sub_block in _split_oversized_block(block, max_length):
            candidate = f"{current}\n\n{sub_block}" if current else sub_block
            if len(candidate) <= max_length:
                current = candidate
            else:
                if current:
                    messages.append(current)
                current = sub_block
    if current:
        messages.append(current)
    return messages


def format_ukraine_text(
    report: UkraineDigestReport, date_str: str, stats: FetchStats, market_count: int
) -> str:
    """Render plain text preview of the Ukraine digest."""
    lines = [f"УКРАЇНА ОЧИМА СВІТУ — {date_str}", "=" * 48]
    if report.headline_summary:
        lines.extend(["", report.headline_summary])

    if report.world_perspectives:
        lines.extend(["", "РІЗНІ ТОЧКИ ЗОРУ У СВІТІ", "-" * 24])
        for topic in report.world_perspectives:
            lines.append(f"\n* {topic.topic}")
            if topic.comparison:
                lines.append(f"  {topic.comparison}")
            for vp in topic.viewpoints:
                src = ", ".join(f"{s.name}: {s.url}" for s in vp.sources)
                lines.append(f"  - {vp.viewpoint}: {vp.summary}" + (f" ({src})" if src else ""))

    peace = report.peace_outlook
    if peace.assessment or peace.optimistic_signals or peace.skeptical_signals:
        lines.extend(["", "ПЕРСПЕКТИВИ ЗАКІНЧЕННЯ ВІЙНИ", "-" * 24])
        if peace.assessment:
            lines.append(peace.assessment)
        for sig in peace.optimistic_signals:
            lines.append(f"  + {sig}")
        for sig in peace.skeptical_signals:
            lines.append(f"  - {sig}")

    if report.market_highlights or report.market_summary:
        lines.extend(["", "БІРЖІ ПРОГНОЗІВ", "-" * 24])
        if report.market_summary:
            lines.append(report.market_summary)
        for mh in report.market_highlights:
            lines.append(f"  • {mh.question_uk} | {mh.odds} [{mh.platform}] {mh.url}")
            if mh.note:
                lines.append(f"    {mh.note}")

    if report.key_developments:
        lines.extend(["", "КЛЮЧОВІ ПОДІЇ ДНЯ", "-" * 24])
        for item in report.key_developments:
            lines.append(f"  • [{item.country}] {item.title} — {item.summary}")

    lines.extend(
        [
            "",
            "-" * 48,
            f"Джерел: {stats.feeds_ok}/{stats.feeds_total} | Статей: {stats.articles_collected} | Ринків: {market_count} | Модель: {report.model_used}",
        ]
    )
    return "\n".join(lines) + "\n"


def format_ukraine_html(
    report: UkraineDigestReport, date_str: str, stats: FetchStats, market_count: int
) -> str:
    """Render clean HTML preview/email for the Ukraine digest."""
    escaped_date = html.escape(date_str)
    tg_blocks = format_ukraine_telegram_messages(report, date_str, max_length=100000)
    body_html = "<br><br>".join(tg_blocks).replace("\n", "<br>\n")
    return f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Україна очима світу — {escaped_date}</title>
</head>
<body style="margin:0;padding:16px;background:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;color:#0f172a;">
  <div style="max-width:700px;margin:0 auto;background:#ffffff;border-radius:10px;padding:24px;line-height:1.55;">
    {body_html}
    <div style="margin-top:24px;padding-top:12px;border-top:1px solid #e2e8f0;font-size:12px;color:#64748b;">
      Джерел: {stats.feeds_ok}/{stats.feeds_total} · Статей: {stats.articles_collected} · Ринків прогнозів: {market_count} · Модель: {html.escape(report.model_used)}
    </div>
  </div>
</body>
</html>
"""


def _is_truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _default_date_str() -> str:
    try:
        return datetime.now(ZoneInfo("Europe/Kyiv")).strftime("%Y-%m-%d")
    except Exception:
        return datetime.now().strftime("%Y-%m-%d")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Ukraine Perspectives & Prediction Markets Digest Bot"
    )
    parser.add_argument(
        "--config",
        default="config/ukraine_sources.yaml",
        help="Path to Ukraine YAML sources config (default: config/ukraine_sources.yaml)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Write preview files to output/ukraine without sending",
    )
    parser.add_argument(
        "--max-age-hours",
        type=int,
        default=None,
        help="Override max article age in hours",
    )
    parser.add_argument(
        "--output-dir",
        default="output/ukraine",
        help="Directory for preview output files (default: output/ukraine)",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Override digest date string (YYYY-MM-DD)",
    )
    return parser.parse_args(argv)


def main(
    argv: list[str] | None = None,
    *,
    feed_loader=None,
    market_loader=None,
    generate_fn=None,
) -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    load_env_file()
    args = parse_args(argv)

    dry_run = args.dry_run or _is_truthy(os.getenv("DRY_RUN"))
    date_str = args.date or _default_date_str()

    config = load_config(Path(args.config))
    logger.info("Fetching Ukraine perspectives across %d groups...", len(config.regions))
    articles_by_region, stats = fetch_all_news(
        config,
        max_age_hours=args.max_age_hours,
        feed_loader=feed_loader,
    )
    logger.info(
        "Fetched %d articles (%d/%d feeds OK).",
        stats.articles_collected,
        stats.feeds_ok,
        stats.feeds_total,
    )

    if market_loader is not None:
        markets, market_errors = market_loader()
    else:
        markets, market_errors = fetch_all_ukraine_markets()
    logger.info(
        "Fetched %d prediction markets (errors: %d).",
        len(markets),
        len(market_errors),
    )

    report = summarize_ukraine_news(
        articles_by_region=articles_by_region,
        config=config,
        markets=markets,
        date_str=date_str,
        generate_fn=generate_fn,
    )

    html_body = format_ukraine_html(report, date_str, stats, len(markets))
    text_body = format_ukraine_text(report, date_str, stats, len(markets))
    telegram_messages = format_ukraine_telegram_messages(report, date_str)

    if dry_run:
        paths = save_preview(args.output_dir, html_body, text_body, telegram_messages)
        logger.info(
            "Ukraine digest dry-run complete. Preview saved to: %s",
            [str(p) for p in paths],
        )
        return 0

    smtp_user = (os.getenv("SMTP_USER") or "").strip()
    smtp_password = (os.getenv("SMTP_PASSWORD") or "").strip()
    email_configured = bool(smtp_user and smtp_password)

    tg_token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    tg_chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    tg_configured = bool(tg_token and tg_chat_id)

    if not email_configured and not tg_configured:
        save_preview(args.output_dir, html_body, text_body, telegram_messages)
        raise RuntimeError(
            "No delivery channel configured. Set TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID "
            "and/or SMTP_USER + SMTP_PASSWORD, or run with --dry-run."
        )

    if email_configured:
        smtp_host = (os.getenv("SMTP_HOST") or "smtp.gmail.com").strip()
        smtp_port = int((os.getenv("SMTP_PORT") or "465").strip())
        raw_to = (os.getenv("EMAIL_TO") or smtp_user).strip()
        recipients = [addr.strip() for addr in raw_to.split(",") if addr.strip()]
        subject = f"🇺🇦 Україна очима світу та біржі прогнозів — {date_str}"
        send_email(
            subject=subject,
            html_body=html_body,
            text_body=text_body,
            smtp_host=smtp_host,
            smtp_port=smtp_port,
            smtp_user=smtp_user,
            smtp_password=smtp_password,
            recipients=recipients,
        )
        logger.info("Ukraine email digest sent to %s", recipients)

    if tg_configured:
        send_telegram(telegram_messages, bot_token=tg_token, chat_id=tg_chat_id)
        logger.info(
            "Ukraine Telegram digest sent (%d messages).", len(telegram_messages)
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
