from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import json
from pathlib import Path
import tempfile
import unittest

from src.config import load_config
from src.models import AppConfig, Article, BriefItem, DigestItem, FeedSource, RegionConfig, SourceRef
from src.poltava_digest import (
    PoltavaDigestReport,
    build_poltava_prompt,
    format_poltava_telegram_messages,
    main as poltava_main,
    parse_poltava_json,
    summarize_poltava_news,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class PoltavaDigestTests(unittest.TestCase):
    def test_load_poltava_sources_yaml(self) -> None:
        cfg = load_config(PROJECT_ROOT / "config" / "poltava_sources.yaml")
        self.assertEqual(len(cfg.regions), 5)
        self.assertEqual(cfg.language, "uk")
        for region in cfg.regions:
            self.assertGreaterEqual(len(region.sources), 1)
            for src in region.sources:
                self.assertTrue(
                    src.url.startswith("http://") or src.url.startswith("https://"),
                    f"Invalid URL: {src.url}",
                )

    def test_prompt_parse_fallback_and_tag_safe_telegram_chunking(self) -> None:
        cfg = AppConfig(
            max_age_hours=30,
            max_items_per_feed=10,
            max_items_per_region=18,
            language="uk",
            regions=[
                RegionConfig(
                    "poltava_city",
                    "Полтава",
                    [FeedSource("Суспільне Полтава", "https://suspilne.test/rss")],
                ),
                RegionConfig(
                    "poltava_oblast",
                    "Полтавщина",
                    [FeedSource("Кременчуцький Телеграф", "https://telegraf.test/feed")],
                ),
            ],
        )
        now = datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc)
        articles = {
            "poltava_city": [
                Article(
                    title="У Полтаві оновили рух тролейбусів",
                    url="https://suspilne.test/poltava-trolley",
                    summary="Зміни стосуються кільцевих маршрутів.",
                    source_name="Суспільне Полтава",
                    region_id="poltava_city",
                    region_name="Полтава",
                    published_at=now,
                )
            ],
            "poltava_oblast": [
                Article(
                    title="У Кременчуці відновили теплопостачання",
                    url="https://telegraf.test/kremenchuk-heat",
                    summary="Комунальники завершили ремонт.",
                    source_name="Кременчуцький Телеграф",
                    region_id="poltava_oblast",
                    region_name="Полтавщина",
                    published_at=now,
                )
            ],
        }

        prompt, id_map = build_poltava_prompt(articles, cfg, "2026-12-11")
        self.assertIn("[1] (Суспільне Полтава)", prompt)
        self.assertIn("[2] (Кременчуцький Телеграф)", prompt)

        calls: list[str] = []

        def fake_generate(model_name: str, _prompt: str) -> str:
            calls.append(model_name)
            if len(calls) == 1:
                raise RuntimeError("429 quota exceeded")
            return json.dumps(
                {
                    "headline_summary": "Головні події Полтави та області.",
                    "safety_and_utilities": [
                        {
                            "location": "Кременчук",
                            "title": "Теплопостачання відновлено",
                            "summary": "Бригади завершили ремонт мережі <script>x</script>.",
                            "source_ids": [2, 999],
                        }
                    ],
                    "poltava_city": [
                        {
                            "location": "Полтава",
                            "title": "Оновлення маршрутів транспорту",
                            "summary": "Кільцеві тролейбуси працюють за новим графіком.",
                            "source_ids": [1],
                        }
                    ],
                    "oblast_communities": [],
                    "one_line_briefs": [
                        {
                            "location": "Полтавщина",
                            "text": "Планові роботи тривають.",
                            "source_ids": [2],
                        }
                    ],
                },
                ensure_ascii=False,
            )

        report = summarize_poltava_news(
            articles,
            cfg,
            "2026-12-11",
            preferred_model="gemini-3.8-flash",
            generate_fn=fake_generate,
        )
        self.assertEqual(calls, ["gemini-3.8-flash", "gemini-3-flash-preview"])
        self.assertEqual(report.model_used, "gemini-3-flash-preview")
        self.assertEqual(
            report.safety_and_utilities[0].sources,
            [SourceRef("Кременчуцький Телеграф", "https://telegraf.test/kremenchuk-heat")],
        )

        # Stress test Telegram chunking with long Google News URLs & long text
        long_sources = [
            SourceRef(
                name=f"Полтавське медіа {i}",
                url=f"https://news.google.com/rss/articles/{'B' * 380}_{i}",
            )
            for i in range(10)
        ]
        stress_report = PoltavaDigestReport(
            headline_summary="Огляд Полтавщини.",
            safety_and_utilities=[
                DigestItem(
                    country="Полтава",
                    title="Енергетика та графіки",
                    summary=("Детальний опис ситуації зі світлом і теплом у громадах. " * 90).strip(),
                    sources=long_sources,
                )
            ],
            poltava_city=report.poltava_city * 4,
            oblast_communities=report.safety_and_utilities * 4,
            one_line_briefs=[
                BriefItem("Миргород", "Оголошено про ремонт дороги.", long_sources)
            ],
            model_used="gemini-3.8-flash",
        )
        chunks = format_poltava_telegram_messages(
            stress_report, "2026-12-11", max_length=4000
        )
        self.assertGreater(len(chunks), 2)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 4000)
            stack: list[str] = []

            class Checker(HTMLParser):
                def handle_starttag(
                    self, tag: str, attrs: list[tuple[str, str | None]]
                ) -> None:
                    stack.append(tag)

                def handle_endtag(self, tag: str) -> None:
                    if not stack or stack[-1] != tag:
                        raise AssertionError(f"Mismatched </{tag}>; stack={stack}")
                    stack.pop()

            Checker(convert_charrefs=False).feed(chunk)
            self.assertEqual(stack, [], f"Unclosed tags {stack} in chunk: {chunk}")

        # Verify fenced JSON parsing as well
        fenced = "```json\n" + fake_generate("m", "p") + "\n```"
        rep2 = parse_poltava_json(fenced, id_map, model_used="m")
        self.assertEqual(len(rep2.poltava_city), 1)

    def test_end_to_end_poltava_main_dry_run(self) -> None:
        def fake_loader(source: FeedSource, region: RegionConfig) -> list[Article]:
            return [
                Article(
                    title=f"Полтавська новина від {source.name}",
                    url=f"https://poltava.example/{region.id}/{abs(hash(source.name)) % 1000}",
                    summary="Важливе повідомлення для мешканців області.",
                    source_name=source.name,
                    region_id=region.id,
                    region_name=region.name,
                    published_at=datetime.now(timezone.utc) - timedelta(hours=1),
                )
            ]

        def fake_generate(_model: str, _prompt: str) -> str:
            return json.dumps(
                {
                    "headline_summary": "Спокійний ранок на Полтавщині.",
                    "safety_and_utilities": [
                        {
                            "location": "Полтавщина",
                            "title": "Графіки світла без змін",
                            "summary": "Електропостачання стабільне.",
                            "source_ids": [1],
                        }
                    ],
                    "poltava_city": [
                        {
                            "location": "Полтава",
                            "title": "Засідання міськради",
                            "summary": "Ухвалено бюджетні зміни.",
                            "source_ids": [2],
                        }
                    ],
                    "oblast_communities": [],
                    "one_line_briefs": [],
                },
                ensure_ascii=False,
            )

        with tempfile.TemporaryDirectory() as tmp_dir:
            code = poltava_main(
                [
                    "--config",
                    str(PROJECT_ROOT / "config" / "poltava_sources.yaml"),
                    "--dry-run",
                    "--output-dir",
                    tmp_dir,
                    "--date",
                    "2026-12-11",
                ],
                feed_loader=fake_loader,
                generate_fn=fake_generate,
            )
            self.assertEqual(code, 0)
            out = Path(tmp_dir)
            self.assertTrue((out / "digest.html").exists())
            self.assertTrue((out / "digest.txt").exists())
            self.assertTrue((out / "digest_telegram.txt").exists())
            tg_txt = (out / "digest_telegram.txt").read_text(encoding="utf-8")
            self.assertIn("Полтава та Полтавщина", tg_txt)


if __name__ == "__main__":
    unittest.main()
