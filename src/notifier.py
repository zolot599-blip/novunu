from __future__ import annotations

from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import json
from pathlib import Path
import smtplib
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def send_email(
    subject: str,
    html_body: str,
    text_body: str,
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_password: str,
    recipients: list[str],
) -> None:
    """Send a multipart UTF-8 email (plain text + HTML) via SMTP."""
    clean_recipients = [addr.strip() for addr in recipients if addr.strip()]
    if not clean_recipients:
        raise ValueError("At least one email recipient must be provided")

    msg = MIMEMultipart("alternative")
    msg["Subject"] = str(Header(subject, "utf-8"))
    msg["From"] = smtp_user
    msg["To"] = ", ".join(clean_recipients)

    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=30) as server:
            server.login(smtp_user, smtp_password)
            server.sendmail(smtp_user, clean_recipients, msg.as_string())
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=30) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(smtp_user, smtp_password)
            server.sendmail(smtp_user, clean_recipients, msg.as_string())


def send_telegram(messages: list[str], bot_token: str, chat_id: str) -> None:
    """Send HTML-formatted message chunks to a Telegram chat."""
    api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    for idx, text in enumerate(messages, start=1):
        payload = json.dumps(
            {
                "chat_id": chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        req = Request(
            api_url,
            data=payload,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=20) as resp:
                body = resp.read().decode("utf-8")
                parsed = json.loads(body)
                if not parsed.get("ok"):
                    raise RuntimeError(
                        f"Telegram API returned error on chunk {idx}: {body}"
                    )
        except HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Telegram HTTP {exc.code} on chunk {idx}: {err_body}"
            ) from exc


def save_preview(
    output_dir: str | Path,
    html_body: str,
    text_body: str,
    telegram_messages: list[str],
) -> list[Path]:
    """Write preview artifacts (HTML, plain text, Telegram chunks) in UTF-8."""
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    html_path = target_dir / "digest.html"
    text_path = target_dir / "digest.txt"
    tg_path = target_dir / "digest_telegram.txt"

    html_path.write_text(html_body, encoding="utf-8")
    text_path.write_text(text_body, encoding="utf-8")
    tg_content = "\n\n--- [NEXT TELEGRAM MESSAGE] ---\n\n".join(telegram_messages)
    tg_path.write_text(tg_content, encoding="utf-8")

    return [html_path, text_path, tg_path]
