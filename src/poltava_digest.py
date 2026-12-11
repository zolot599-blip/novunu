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
from src.formatter import _format_tg_sources, _split_oversized_block
from src.models import AppConfig, Article, BriefItem, DigestItem, FetchStats
from src.notifier import save_preview, send_email, send_telegram
from src.summarizer import DEFAULT_MODELS, _default_gemini_caller, _resolve_sources

logger = logging.getLogger(__name__)

_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


@dataclass(frozen=True)
class PoltavaDigestReport:
    """Complete structured daily digest for Poltava and Poltava Oblast."""

    headline_summary: str
    safety_and_utilities: list[DigestItem]
    poltava_city: list[DigestItem]
    oblast_communities: list[DigestItem]
    one_line_briefs: list[BriefItem]
    model_used: str


def build_poltava_prompt(
    articles_by_region: dict[str, list[Article]],
    config: AppConfig,
    date_str: str,
) -> tuple[str, dict[int, Article]]:
    """Build Ukrainian editorial prompt focused on Poltava and Poltava Oblast."""
    id_map: dict[int, Article] = {}
    next_id = 1
    blocks: list[str] = []

    for region in config.regions:
        articles = articles_by_region.get(region.id, [])
        if not articles:
            continue
        lines: list[str] = [f"### Категорія: {region.name}"]
        for article in articles:
            article.article_id = next_id
            id_map[next_id] = article
            summary_part = f" | Опис: {article.summary}" if article.summary else ""
            lines.append(
                f"[{next_id}] ({article.source_name}) {article.title}{summary_part}"
            )
            next_id += 1
        blocks.append("\n".join(lines))

    articles_text = "\n\n".join(blocks)

    prompt = f"""Ти — уважний місцевий редактор новин Полтави та Полтавської області.
Сьогодні {date_str}. Нижче наведено свіжі регіональні новини з числовими ID у квадратних дужках [ID].

Твоє завдання — підготувати короткий, корисний ранковий дайджест українською мовою (на 3–4 хвилини читання) виключно для мешканця Полтави та Полтавщини.

Правила:
1. Відбирай ТІЛЬКИ новини, що стосуються Полтави, Кременчука, Миргорода, Лубен, Горішніх Плавнів та інших громад Полтавської області. Відкидай загальноукраїнський спам або дрібний кримінал без суспільної ваги.
2. Пиши чітко, практично, нейтрально й без води — з акцентом на те, що реально впливає на життя людей (безпека/ППО/ДСНС, графіки світла/тепла/води, транспорт, дороги, рішення влади, бізнес/освіта/медицина).
3. Не дублюй одну й ту саму новину в різних розділах. Якщо подію висвітлюють кілька медіа, об'єднай її в один пункт і вкажи до 3 ID у `source_ids`.
4. Посилайся ВИКЛЮЧНО на числові ID зі списку нижче через поле `source_ids` (масив цілих чисел). Не вигадуй URL або джерела.
5. Поверни ТІЛЬКИ валідний JSON (без жодного тексту поза JSON) за такою схемою:

{{
  "headline_summary": "1-2 речення про головну картину дня в Полтаві та області.",
  "safety_and_utilities": [
    {{
      "location": "Полтава / Полтавщина / Кременчук",
      "title": "Короткий заголовок",
      "summary": "1-2 речення: що сталося, які наслідки або що важливо знати мешканцям.",
      "source_ids": [1, 2]
    }}
  ],
  "poltava_city": [
    {{
      "location": "Полтава",
      "title": "Короткий заголовок про місто",
      "summary": "1-2 стислі речення з конкретними фактами/цифрами/адресами.",
      "source_ids": [3]
    }}
  ],
  "oblast_communities": [
    {{
      "location": "Кременчук / Миргород / Лубни / Полтавщина",
      "title": "Короткий заголовок про область або громаду",
      "summary": "1-2 стислі речення.",
      "source_ids": [5]
    }}
  ],
  "one_line_briefs": [
    {{
      "location": "Місто/Район",
      "text": "Один короткий факт одним рядком.",
      "source_ids": [8]
    }}
  ]
}}

Обсяг:
- `safety_and_utilities`: 2–4 найважливіші пункти (безпека, ППО, ДСНС, енергетика, вода, опалення).
- `poltava_city`: 3–4 головні новини міста Полтава.
- `oblast_communities`: 3–4 важливі новини з громад Полтавської області (Кременчук, Миргород, Лубни, Горішні Плавні тощо).
- `one_line_briefs`: 3–5 коротких фактів одним рядком, які не увійшли вище.

Ось зібрані новини:

{articles_text}
"""
    return prompt, id_map


def _parse_poltava_item(raw: Any, id_map: dict[int, Article]) -> DigestItem | None:
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title", "")).strip()
    summary = str(raw.get("summary", "")).strip()
    location = str(raw.get("location") or raw.get("country") or "").strip() or "Полтавщина"
    if not title or not summary:
        return None
    return DigestItem(
        country=location,
        title=title,
        summary=summary,
        sources=_resolve_sources(raw.get("source_ids"), id_map),
    )


def parse_poltava_json(
    raw_text: str, id_map: dict[int, Article], model_used: str
) -> PoltavaDigestReport:
    """Parse Gemini JSON response for Poltava digest and verify all source URLs."""
    cleaned = _JSON_FENCE_RE.sub("", raw_text.strip()).strip()
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("Poltava digest JSON root must be an object")

    headline_summary = str(data.get("headline_summary", "")).strip()

    safety_and_utilities: list[DigestItem] = []
    for raw_item in data.get("safety_and_utilities") or []:
        parsed = _parse_poltava_item(raw_item, id_map)
        if parsed is not None:
            safety_and_utilities.append(parsed)

    poltava_city: list[DigestItem] = []
    for raw_item in data.get("poltava_city") or []:
        parsed = _parse_poltava_item(raw_item, id_map)
        if parsed is not None:
            poltava_city.append(parsed)

    oblast_communities: list[DigestItem] = []
    for raw_item in data.get("oblast_communities") or []:
        parsed = _parse_poltava_item(raw_item, id_map)
        if parsed is not None:
            oblast_communities.append(parsed)

    one_line_briefs: list[BriefItem] = []
    for raw_brief in data.get("one_line_briefs") or []:
        if not isinstance(raw_brief, dict):
            continue
        location = (
            str(raw_brief.get("location") or raw_brief.get("country") or "").strip()
            or "Полтавщина"
        )
        text = str(raw_brief.get("text", "")).strip()
        if not text:
            continue
        one_line_briefs.append(
            BriefItem(
                country=location,
                text=text,
                sources=_resolve_sources(raw_brief.get("source_ids"), id_map),
            )
        )

    if not safety_and_utilities and not poltava_city and not oblast_communities:
        raise ValueError("Poltava digest JSON contained no news items")

    return PoltavaDigestReport(
        headline_summary=headline_summary,
        safety_and_utilities=safety_and_utilities,
        poltava_city=poltava_city,
        oblast_communities=oblast_communities,
        one_line_briefs=one_line_briefs,
        model_used=model_used,
    )


def summarize_poltava_news(
    articles_by_region: dict[str, list[Article]],
    config: AppConfig,
    date_str: str,
    api_key: str | None = None,
    preferred_model: str | None = None,
    generate_fn: Callable[[str, str], str] | None = None,
) -> PoltavaDigestReport:
    """Summarize Poltava & Poltava Oblast articles into a structured report via Gemini."""
    prompt, id_map = build_poltava_prompt(articles_by_region, config, date_str)
    if not id_map:
        raise ValueError("Cannot summarize empty Poltava article collection")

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
            logger.info("Generating Poltava digest with model %s...", model_name)
            raw_text = caller(model_name, prompt)
            if not raw_text or not raw_text.strip():
                raise ValueError("Empty response from model")
            return parse_poltava_json(raw_text, id_map, model_used=model_name)
        except Exception as exc:
            logger.warning("Model %s failed: %s", model_name, exc)
            errors.append(f"{model_name}: {exc}")

    raise RuntimeError(
        "All Gemini models failed to produce a valid Poltava digest: "
        + " | ".join(errors)
    )


def _format_tg_section(title: str, items: list[DigestItem]) -> str:
    lines = [f"<b>{html.escape(title)}</b>"]
    for item in items:
        src_html = _format_tg_sources(item.sources)
        src_suffix = f" ({src_html})" if src_html else ""
        lines.append(
            f"• <b>[{html.escape(item.country)}] {html.escape(item.title)}</b> — "
            f"{html.escape(item.summary)}{src_suffix}"
        )
    return "\n\n".join(lines)


def format_poltava_telegram_messages(
    report: PoltavaDigestReport, date_str: str, max_length: int = 4000
) -> list[str]:
    """Format Poltava digest into tag-safe Telegram HTML chunks within max_length."""
    blocks: list[str] = []

    header = [f"<b>🏛 Полтава та Полтавщина — {html.escape(date_str)}</b>"]
    if report.headline_summary:
        header.append(f"<i>{html.escape(report.headline_summary)}</i>")
    blocks.append("\n\n".join(header))

    if report.safety_and_utilities:
        blocks.append(
            _format_tg_section(
                "⚡ Безпека, світло та комунальне", report.safety_and_utilities
            )
        )
    if report.poltava_city:
        blocks.append(_format_tg_section("🏙 Полтава", report.poltava_city))
    if report.oblast_communities:
        blocks.append(
            _format_tg_section("🗺 Область та громади", report.oblast_communities)
        )

    if report.one_line_briefs:
        brief_lines = ["<b>📌 Коротко одним рядком</b>"]
        for brief in report.one_line_briefs:
            src_html = _format_tg_sources(brief.sources)
            src_suffix = f" ({src_html})" if src_html else ""
            brief_lines.append(
                f"• <b>{html.escape(brief.country)}:</b> {html.escape(brief.text)}{src_suffix}"
            )
        blocks.append("\n".join(brief_lines))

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


def format_poltava_text(
    report: PoltavaDigestReport, date_str: str, stats: FetchStats
) -> str:
    """Render plain text version of the Poltava digest."""
    lines = [f"ПОЛТАВА ТА ПОЛТАВЩИНА — {date_str}", "=" * 48]
    if report.headline_summary:
        lines.extend(["", report.headline_summary])

    for heading, items in [
        ("БЕЗПЕКА, СВІТЛО ТА КОМУНАЛЬНЕ", report.safety_and_utilities),
        ("ПОЛТАВА", report.poltava_city),
        ("ОБЛАСТЬ ТА ГРОМАДИ", report.oblast_communities),
    ]:
        if not items:
            continue
        lines.extend(["", heading, "-" * 24])
        for item in items:
            src = ", ".join(f"{s.name}: {s.url}" for s in item.sources)
            lines.append(f"• [{item.country}] {item.title} — {item.summary}")
            if src:
                lines.append(f"  Джерела: {src}")

    if report.one_line_briefs:
        lines.extend(["", "КОРОТКО ОДНИМ РЯДКОМ", "-" * 24])
        for brief in report.one_line_briefs:
            src = ", ".join(f"{s.name}: {s.url}" for s in brief.sources)
            suffix = f" ({src})" if src else ""
            lines.append(f"• {brief.country}: {brief.text}{suffix}")

    lines.extend(
        [
            "",
            "-" * 48,
            f"Джерел: {stats.feeds_ok}/{stats.feeds_total} | Статей: {stats.articles_collected} | Модель: {report.model_used}",
        ]
    )
    return "\n".join(lines) + "\n"


def format_poltava_html(
    report: PoltavaDigestReport, date_str: str, stats: FetchStats
) -> str:
    """Render HTML preview/email version of the Poltava digest."""
    escaped_date = html.escape(date_str)
    tg_blocks = format_poltava_telegram_messages(report, date_str, max_length=100000)
    body_html = "<br><br>".join(tg_blocks).replace("\n", "<br>\n")
    return f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Полтава та Полтавщина — {escaped_date}</title>
</head>
<body style="margin:0;padding:16px;background:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;color:#0f172a;">
  <div style="max-width:700px;margin:0 auto;background:#ffffff;border-radius:10px;padding:24px;line-height:1.55;">
    {body_html}
    <div style="margin-top:24px;padding-top:12px;border-top:1px solid #e2e8f0;font-size:12px;color:#64748b;">
      Джерел: {stats.feeds_ok}/{stats.feeds_total} · Статей: {stats.articles_collected} · Модель: {html.escape(report.model_used)}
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
        description="Poltava & Poltava Oblast News Digest Bot"
    )
    parser.add_argument(
        "--config",
        default="config/poltava_sources.yaml",
        help="Path to Poltava YAML sources config (default: config/poltava_sources.yaml)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Write preview files to output/poltava without sending",
    )
    parser.add_argument(
        "--max-age-hours",
        type=int,
        default=None,
        help="Override max article age in hours",
    )
    parser.add_argument(
        "--output-dir",
        default="output/poltava",
        help="Directory for preview output files (default: output/poltava)",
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
    logger.info("Fetching Poltava feeds across %d categories...", len(config.regions))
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

    report = summarize_poltava_news(
        articles_by_region=articles_by_region,
        config=config,
        date_str=date_str,
        generate_fn=generate_fn,
    )

    html_body = format_poltava_html(report, date_str, stats)
    text_body = format_poltava_text(report, date_str, stats)
    telegram_messages = format_poltava_telegram_messages(report, date_str)

    if dry_run:
        paths = save_preview(args.output_dir, html_body, text_body, telegram_messages)
        logger.info(
            "Poltava digest dry-run complete. Preview saved to: %s",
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
        subject = f"🏛 Новини Полтави та Полтавщини — {date_str}"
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
        logger.info("Poltava email digest sent to %s", recipients)

    if tg_configured:
        send_telegram(telegram_messages, bot_token=tg_token, chat_id=tg_chat_id)
        logger.info(
            "Poltava Telegram digest sent (%d messages).", len(telegram_messages)
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
