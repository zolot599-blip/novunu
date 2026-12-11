from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Callable

from src.models import (
    AppConfig,
    Article,
    BriefItem,
    DigestItem,
    DigestReport,
    RegionDigest,
    SourceRef,
)

logger = logging.getLogger(__name__)

DEFAULT_MODELS = [
    "gemini-3.8-flash",
    "gemini-3-flash-preview",
    "gemini-2.5-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
]

_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def build_prompt(
    articles_by_region: dict[str, list[Article]],
    config: AppConfig,
    date_str: str,
) -> tuple[str, dict[int, Article]]:
    """Build a structured Ukrainian editorial prompt and map article IDs."""
    id_map: dict[int, Article] = {}
    next_id = 1
    region_blocks: list[str] = []

    for region in config.regions:
        articles = articles_by_region.get(region.id, [])
        if not articles:
            continue
        lines: list[str] = [f"### Регіон: {region.name}"]
        for article in articles:
            article.article_id = next_id
            id_map[next_id] = article
            summary_part = f" | Опис: {article.summary}" if article.summary else ""
            lines.append(
                f"[{next_id}] ({article.source_name}) {article.title}{summary_part}"
            )
            next_id += 1
        region_blocks.append("\n".join(lines))

    articles_text = "\n\n".join(region_blocks)

    prompt = f"""Ти — досвідчений нейтральний редактор міжнародних новин.
Сьогодні {date_str}. Нижче наведено свіжі новини з різних регіонів світу, кожна має числовий ID у квадратних дужках [ID].

Твоє завдання — підготувати короткий, змістовний ранковий світовий дайджест українською мовою (на 4–5 хвилин читання), щоб читач розумів, що найважливішого відбулося у світі за останню добу.

Правила:
1. Пиши чіткою, живою, нейтральною українською мовою без клікбейту, канцеляризмів і води.
2. Забезпеч географічний баланс: обов'язково покрий усі представлені регіони (не дозволяй новинам США чи Європи витіснити Азію, Африку, Латинську Америку, Близький Схід чи Океанію).
3. Якщо одну подію описують кілька джерел, об'єднай її в один пункт і вкажи всі відповідні ID в `source_ids`. Не дублюй одну й ту саму новину в `top_stories` і в `regions`.
4. Для кожного пункту вказуй реальну країну або регіон, про яку йдеться в новині (українською).
5. Посилайся ВИКЛЮЧНО на числові ID зі списку нижче через поле `source_ids` (масив цілих чисел). Не вигадуй URL або джерела.
6. Поверни ТІЛЬКИ валідний JSON (без жодного тексту поза JSON) за такою схемою:

{{
  "headline_summary": "1-2 речення про головну картину дня у світі.",
  "top_stories": [
    {{
      "country": "Країна/Світ",
      "title": "Короткий інформативний заголовок українською",
      "summary": "2-3 речення: що сталося, чому це важливо, ключові факти/цифри.",
      "source_ids": [1, 2]
    }}
  ],
  "regions": [
    {{
      "region_name": "Назва регіону українською",
      "items": [
        {{
          "country": "Країна",
          "title": "Короткий заголовок",
          "summary": "1-2 стислі речення з суттю події.",
          "source_ids": [5]
        }}
      ]
    }}
  ],
  "one_line_briefs": [
    {{
      "country": "Країна",
      "text": "Одне коротке речення про важливу подію з інших країн.",
      "source_ids": [12]
    }}
  ]
}}

Обсяг:
- `top_stories`: рівно 3 найголовніші світові події дня.
- `regions`: по 1–2 ключові події для кожного з представлених регіонів (крім подій, що вже увійшли в `top_stories`).
- `one_line_briefs`: 3–5 коротких фактів одним рядком із різних країн, які не увійшли вище.

Ось зібрані новини:

{articles_text}
"""
    return prompt, id_map


def _resolve_sources(raw_ids: Any, id_map: dict[int, Article]) -> list[SourceRef]:
    if not isinstance(raw_ids, list):
        return []
    refs: list[SourceRef] = []
    seen_urls: set[str] = set()
    for item in raw_ids:
        try:
            idx = int(item)
        except (TypeError, ValueError):
            continue
        article = id_map.get(idx)
        if article is None:
            continue
        if article.url in seen_urls:
            continue
        seen_urls.add(article.url)
        refs.append(SourceRef(name=article.source_name, url=article.url))
    return refs


def _parse_digest_item(raw: Any, id_map: dict[int, Article]) -> DigestItem | None:
    if not isinstance(raw, dict):
        return None
    title = str(raw.get("title", "")).strip()
    summary = str(raw.get("summary", "")).strip()
    country = str(raw.get("country", "")).strip() or "Світ"
    if not title or not summary:
        return None
    return DigestItem(
        country=country,
        title=title,
        summary=summary,
        sources=_resolve_sources(raw.get("source_ids"), id_map),
    )


def parse_digest_json(
    raw_text: str, id_map: dict[int, Article], model_used: str
) -> DigestReport:
    """Parse Gemini JSON response and resolve verified source references."""
    cleaned = _JSON_FENCE_RE.sub("", raw_text.strip()).strip()
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("Digest JSON root must be an object")

    headline_summary = str(data.get("headline_summary", "")).strip()

    top_stories: list[DigestItem] = []
    for raw_item in data.get("top_stories") or []:
        parsed = _parse_digest_item(raw_item, id_map)
        if parsed is not None:
            top_stories.append(parsed)

    regions: list[RegionDigest] = []
    for raw_region in data.get("regions") or []:
        if not isinstance(raw_region, dict):
            continue
        region_name = str(raw_region.get("region_name", "")).strip()
        if not region_name:
            continue
        items: list[DigestItem] = []
        for raw_item in raw_region.get("items") or []:
            parsed = _parse_digest_item(raw_item, id_map)
            if parsed is not None:
                items.append(parsed)
        if items:
            regions.append(RegionDigest(region_name=region_name, items=items))

    one_line_briefs: list[BriefItem] = []
    for raw_brief in data.get("one_line_briefs") or []:
        if not isinstance(raw_brief, dict):
            continue
        country = str(raw_brief.get("country", "")).strip() or "Світ"
        text = str(raw_brief.get("text", "")).strip()
        if not text:
            continue
        one_line_briefs.append(
            BriefItem(
                country=country,
                text=text,
                sources=_resolve_sources(raw_brief.get("source_ids"), id_map),
            )
        )

    if not top_stories and not regions:
        raise ValueError("Digest JSON did not contain any top_stories or regions")

    return DigestReport(
        headline_summary=headline_summary,
        top_stories=top_stories,
        regions=regions,
        one_line_briefs=one_line_briefs,
        model_used=model_used,
    )


def should_use_vertexai(api_key: str) -> bool:
    """Return True only when Vertex AI mode is explicitly enabled via env var."""
    override = (os.getenv("GOOGLE_GENAI_USE_VERTEXAI") or "").strip().lower()
    return override in {"1", "true", "yes", "on"}


def _default_gemini_caller(api_key: str) -> Callable[[str, str], str]:
    from google import genai
    from google.genai import types

    if should_use_vertexai(api_key):
        logger.info("Using Vertex AI Express Mode client.")
        client = genai.Client(vertexai=True, api_key=api_key)
    else:
        client = genai.Client(api_key=api_key)

    def _call(model_name: str, prompt: str) -> str:
        response = client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.2,
            ),
        )
        return response.text or ""

    return _call


def summarize_news(
    articles_by_region: dict[str, list[Article]],
    config: AppConfig,
    date_str: str,
    api_key: str | None = None,
    preferred_model: str | None = None,
    generate_fn: Callable[[str, str], str] | None = None,
) -> DigestReport:
    """Summarize collected regional articles into a structured DigestReport using Gemini."""
    prompt, id_map = build_prompt(articles_by_region, config, date_str)
    if not id_map:
        raise ValueError("Cannot summarize empty article collection")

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
            logger.info("Generating digest with model %s...", model_name)
            raw_text = caller(model_name, prompt)
            if not raw_text or not raw_text.strip():
                raise ValueError("Empty response from model")
            return parse_digest_json(raw_text, id_map, model_used=model_name)
        except Exception as exc:
            logger.warning("Model %s failed: %s", model_name, exc)
            errors.append(f"{model_name}: {exc}")

    raise RuntimeError(
        "All Gemini models failed to produce a valid digest: " + " | ".join(errors)
    )
