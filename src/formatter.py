from __future__ import annotations

import html
import re

from src.models import DigestReport, FetchStats, SourceRef

_TG_TOKEN_RE = re.compile(
    r"<a\b[^>]*>.*?</a>|<b>.*?</b>|<i>.*?</i>|\S+\s*|\s+",
    re.DOTALL,
)
_ANY_TAG_RE = re.compile(r"<[^>]+>")


def _is_safe_http_url(url: str) -> bool:
    lowered = url.strip().lower()
    return lowered.startswith("http://") or lowered.startswith("https://")


def _format_html_sources(sources: list[SourceRef]) -> str:
    if not sources:
        return ""
    parts: list[str] = []
    for src in sources:
        name = html.escape(src.name, quote=True)
        if _is_safe_http_url(src.url):
            href = html.escape(src.url.strip(), quote=True)
            parts.append(
                f'<a href="{href}" style="color:#1d4ed8;text-decoration:none;">{name}</a>'
            )
        else:
            parts.append(name)
    return " · ".join(parts)


def format_email_html(report: DigestReport, date_str: str, stats: FetchStats) -> str:
    """Render a clean, mobile-friendly inline-CSS HTML email digest."""
    escaped_date = html.escape(date_str)
    headline_html = (
        f'<p style="margin:12px 0 0;font-size:15px;line-height:1.55;color:#e2e8f0;">'
        f"{html.escape(report.headline_summary)}</p>"
        if report.headline_summary
        else ""
    )

    top_blocks: list[str] = []
    for item in report.top_stories:
        sources_html = _format_html_sources(item.sources)
        sources_line = (
            f'<div style="margin-top:6px;font-size:12px;color:#64748b;">Джерела: {sources_html}</div>'
            if sources_html
            else ""
        )
        top_blocks.append(
            f"""
            <div style="margin-bottom:14px;padding:14px 16px;background:#f8fafc;border-left:4px solid #2563eb;border-radius:6px;">
              <div style="font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:0.04em;color:#1e40af;margin-bottom:4px;">
                {html.escape(item.country)}
              </div>
              <div style="font-size:16px;font-weight:700;color:#0f172a;margin-bottom:6px;line-height:1.35;">
                {html.escape(item.title)}
              </div>
              <div style="font-size:14px;color:#334155;line-height:1.55;">
                {html.escape(item.summary)}
              </div>
              {sources_line}
            </div>
            """
        )

    region_blocks: list[str] = []
    for region in report.regions:
        item_rows: list[str] = []
        for item in region.items:
            sources_html = _format_html_sources(item.sources)
            sources_line = (
                f' <span style="font-size:12px;color:#64748b;">({sources_html})</span>'
                if sources_html
                else ""
            )
            item_rows.append(
                f"""
                <li style="margin-bottom:12px;line-height:1.55;color:#1e293b;">
                  <span style="display:inline-block;background:#e0e7ff;color:#1e3a8a;font-size:11px;font-weight:700;padding:1px 7px;border-radius:10px;margin-right:6px;">
                    {html.escape(item.country)}
                  </span>
                  <strong>{html.escape(item.title)}</strong> — {html.escape(item.summary)}{sources_line}
                </li>
                """
            )
        region_blocks.append(
            f"""
            <div style="margin-top:22px;">
              <h2 style="font-size:17px;color:#0f172a;border-bottom:2px solid #e2e8f0;padding-bottom:6px;margin:0 0 12px;">
                {html.escape(region.region_name)}
              </h2>
              <ul style="padding-left:18px;margin:0;">
                {"".join(item_rows)}
              </ul>
            </div>
            """
        )

    briefs_section = ""
    if report.one_line_briefs:
        brief_rows: list[str] = []
        for brief in report.one_line_briefs:
            sources_html = _format_html_sources(brief.sources)
            src_suffix = f" ({sources_html})" if sources_html else ""
            brief_rows.append(
                f'<li style="margin-bottom:8px;font-size:14px;line-height:1.5;color:#334155;">'
                f"<strong>{html.escape(brief.country)}:</strong> {html.escape(brief.text)}{src_suffix}</li>"
            )
        briefs_section = f"""
        <div style="margin-top:24px;padding:14px 16px;background:#f1f5f9;border-radius:8px;">
          <h2 style="font-size:16px;color:#0f172a;margin:0 0 10px;">Коротко одним рядком</h2>
          <ul style="padding-left:18px;margin:0;">
            {"".join(brief_rows)}
          </ul>
        </div>
        """

    top_section = ""
    if top_blocks:
        top_section = f"""
        <div style="margin-top:4px;">
          <h2 style="font-size:18px;color:#0f172a;margin:0 0 12px;">Головне у світі</h2>
          {"".join(top_blocks)}
        </div>
        """

    return f"""<!DOCTYPE html>
<html lang="uk">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Світовий дайджест новин — {escaped_date}</title>
</head>
<body style="margin:0;padding:16px;background:#f1f5f9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Arial,sans-serif;color:#0f172a;">
  <div style="max-width:680px;margin:0 auto;background:#ffffff;border-radius:10px;overflow:hidden;box-shadow:0 1px 4px rgba(15,23,42,0.08);">
    <div style="background:#0f172a;color:#ffffff;padding:22px 24px;">
      <div style="font-size:12px;text-transform:uppercase;letter-spacing:0.08em;color:#93c5fd;font-weight:700;">
        Ранковий світовий дайджест
      </div>
      <h1 style="margin:6px 0 0;font-size:22px;line-height:1.25;">Новини світу за {escaped_date}</h1>
      {headline_html}
    </div>
    <div style="padding:22px 24px;">
      {top_section}
      {"".join(region_blocks)}
      {briefs_section}
      <div style="margin-top:26px;padding-top:14px;border-top:1px solid #e2e8f0;font-size:12px;color:#64748b;line-height:1.5;">
        Оброблено джерел: {stats.feeds_ok}/{stats.feeds_total} · Зібрано статей: {stats.articles_collected} · Модель: {html.escape(report.model_used)}
      </div>
    </div>
  </div>
</body>
</html>
"""


def _format_text_sources(sources: list[SourceRef]) -> str:
    if not sources:
        return ""
    return ", ".join(f"{s.name}: {s.url}" for s in sources)


def format_email_text(report: DigestReport, date_str: str, stats: FetchStats) -> str:
    """Render a clean UTF-8 plain text email digest."""
    lines: list[str] = [
        f"СВІТОВИЙ ДАЙДЖЕСТ НОВИН — {date_str}",
        "=" * 48,
    ]
    if report.headline_summary:
        lines.extend(["", report.headline_summary])

    if report.top_stories:
        lines.extend(["", "ГОЛОВНЕ У СВІТІ", "-" * 24])
        for idx, item in enumerate(report.top_stories, start=1):
            lines.append(f"{idx}. [{item.country}] {item.title}")
            lines.append(f"   {item.summary}")
            src_txt = _format_text_sources(item.sources)
            if src_txt:
                lines.append(f"   Джерела: {src_txt}")

    for region in report.regions:
        lines.extend(["", region.region_name.upper(), "-" * 24])
        for item in region.items:
            lines.append(f"• [{item.country}] {item.title} — {item.summary}")
            src_txt = _format_text_sources(item.sources)
            if src_txt:
                lines.append(f"  Джерела: {src_txt}")

    if report.one_line_briefs:
        lines.extend(["", "КОРОТКО ОДНИМ РЯДКОМ", "-" * 24])
        for brief in report.one_line_briefs:
            src_txt = _format_text_sources(brief.sources)
            suffix = f" ({src_txt})" if src_txt else ""
            lines.append(f"• {brief.country}: {brief.text}{suffix}")

    lines.extend(
        [
            "",
            "-" * 48,
            f"Джерел: {stats.feeds_ok}/{stats.feeds_total} | Статей: {stats.articles_collected} | Модель: {report.model_used}",
        ]
    )
    return "\n".join(lines) + "\n"


def _format_tg_sources(sources: list[SourceRef], max_sources: int = 3) -> str:
    if not sources:
        return ""
    parts: list[str] = []
    for src in sources[:max_sources]:
        name = html.escape(src.name)
        if _is_safe_http_url(src.url):
            href = html.escape(src.url.strip(), quote=True)
            parts.append(f'<a href="{href}">{name}</a>')
        else:
            parts.append(name)
    return ", ".join(parts)


def _split_long_line_safely(line: str, max_length: int) -> list[str]:
    """Split an oversized HTML line into <= max_length chunks without breaking tags."""
    tokens = _TG_TOKEN_RE.findall(line)
    chunks: list[str] = []
    current = ""

    for token in tokens:
        if len(token) > max_length:
            if current:
                chunks.append(current.rstrip())
                current = ""
            plain = html.unescape(_ANY_TAG_RE.sub("", token))
            step = max(1, max_length // 2)
            idx = 0
            while idx < len(plain):
                piece = plain[idx : idx + max_length]
                escaped = html.escape(piece)
                while len(escaped) > max_length and len(piece) > 1:
                    piece = piece[: max(1, len(piece) - max(1, step // 4))]
                    escaped = html.escape(piece)
                chunks.append(escaped)
                idx += len(piece)
            continue

        candidate = f"{current}{token}" if current else token
        if len(candidate) <= max_length:
            current = candidate
        else:
            if current:
                chunks.append(current.rstrip())
            current = token.lstrip()

    if current.strip():
        chunks.append(current.rstrip())
    return chunks


def _split_oversized_block(block: str, max_length: int) -> list[str]:
    if len(block) <= max_length:
        return [block]
    chunks: list[str] = []
    current = ""
    for line in block.splitlines():
        if len(line) > max_length:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(_split_long_line_safely(line, max_length))
            continue
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) <= max_length:
            current = candidate
        else:
            chunks.append(current)
            current = line
    if current:
        chunks.append(current)
    return chunks


def format_telegram_messages(
    report: DigestReport, date_str: str, max_length: int = 4000
) -> list[str]:
    """Format digest into Telegram HTML chunks strictly within max_length."""
    blocks: list[str] = []

    header_parts = [f"<b>🌍 Світовий дайджест новин — {html.escape(date_str)}</b>"]
    if report.headline_summary:
        header_parts.append(f"<i>{html.escape(report.headline_summary)}</i>")
    blocks.append("\n\n".join(header_parts))

    if report.top_stories:
        top_lines = ["<b>🔥 Головне у світі</b>"]
        for item in report.top_stories:
            src_html = _format_tg_sources(item.sources)
            src_line = f"\nДжерела: {src_html}" if src_html else ""
            top_lines.append(
                f"<b>[{html.escape(item.country)}] {html.escape(item.title)}</b>\n"
                f"{html.escape(item.summary)}{src_line}"
            )
        blocks.append("\n\n".join(top_lines))

    for region in report.regions:
        reg_lines = [f"<b>📍 {html.escape(region.region_name)}</b>"]
        for item in region.items:
            src_html = _format_tg_sources(item.sources)
            src_suffix = f" ({src_html})" if src_html else ""
            reg_lines.append(
                f"• <b>[{html.escape(item.country)}] {html.escape(item.title)}</b> — "
                f"{html.escape(item.summary)}{src_suffix}"
            )
        blocks.append("\n\n".join(reg_lines))

    if report.one_line_briefs:
        brief_lines = ["<b>⚡ Коротко одним рядком</b>"]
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
