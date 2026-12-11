from __future__ import annotations

import argparse
from datetime import datetime
import logging
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from src.config import load_config, load_env_file
from src.fetcher import fetch_all_news
from src.formatter import (
    format_email_html,
    format_email_text,
    format_telegram_messages,
)
from src.notifier import save_preview, send_email, send_telegram
from src.summarizer import summarize_news

logger = logging.getLogger(__name__)


def _is_truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def _default_date_str() -> str:
    try:
        return datetime.now(ZoneInfo("Europe/Kyiv")).strftime("%Y-%m-%d")
    except Exception:
        return datetime.now().strftime("%Y-%m-%d")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="World News Digest Bot: fetch global RSS, summarize via Gemini, and deliver."
    )
    parser.add_argument(
        "--config",
        default="config/sources.yaml",
        help="Path to YAML sources configuration (default: config/sources.yaml)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate preview files in output/ without sending email or Telegram",
    )
    parser.add_argument(
        "--max-age-hours",
        type=int,
        default=None,
        help="Override max article age in hours",
    )
    parser.add_argument(
        "--output-dir",
        default="output",
        help="Directory for preview output files (default: output)",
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
    logger.info("Fetching feeds across %d regions...", len(config.regions))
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

    report = summarize_news(
        articles_by_region=articles_by_region,
        config=config,
        date_str=date_str,
        generate_fn=generate_fn,
    )

    html_body = format_email_html(report, date_str, stats)
    text_body = format_email_text(report, date_str, stats)
    telegram_messages = format_telegram_messages(report, date_str)

    if dry_run:
        paths = save_preview(args.output_dir, html_body, text_body, telegram_messages)
        logger.info("Dry-run complete. Preview saved to: %s", [str(p) for p in paths])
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
            "No delivery channel configured. Set SMTP_USER + SMTP_PASSWORD (for Gmail) "
            "and/or TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID, or run with --dry-run."
        )

    if email_configured:
        smtp_host = (os.getenv("SMTP_HOST") or "smtp.gmail.com").strip()
        smtp_port = int((os.getenv("SMTP_PORT") or "465").strip())
        raw_to = (os.getenv("EMAIL_TO") or smtp_user).strip()
        recipients = [addr.strip() for addr in raw_to.split(",") if addr.strip()]
        subject = f"🌍 Світовий дайджест новин — {date_str}"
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
        logger.info("Email digest sent to %s", recipients)

    if tg_configured:
        send_telegram(telegram_messages, bot_token=tg_token, chat_id=tg_chat_id)
        logger.info("Telegram digest sent (%d messages).", len(telegram_messages))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
