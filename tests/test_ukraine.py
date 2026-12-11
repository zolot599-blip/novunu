from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import json
from pathlib import Path
import tempfile
import unittest

from src.config import load_config
from src.markets import (
    PredictionMarket,
    fetch_all_ukraine_markets,
    parse_manifold_payload,
    parse_metaculus_payload,
    parse_polymarket_payload,
)
from src.models import AppConfig, Article, FeedSource, RegionConfig, SourceRef
from src.ukraine_digest import (
    PeaceOutlook,
    PerspectivePoint,
    PerspectiveTopic,
    UkraineDigestReport,
    build_ukraine_prompt,
    format_ukraine_telegram_messages,
    main as ukraine_main,
    parse_ukraine_json,
    summarize_ukraine_news,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class UkraineConfigAndMarketsTests(unittest.TestCase):
    def test_load_ukraine_sources_yaml(self) -> None:
        cfg = load_config(PROJECT_ROOT / "config" / "ukraine_sources.yaml")
        self.assertEqual(len(cfg.regions), 6)
        self.assertEqual(cfg.language, "uk")
        for region in cfg.regions:
            self.assertGreaterEqual(len(region.sources), 2)
            for src in region.sources:
                self.assertTrue(
                    src.url.startswith("http://") or src.url.startswith("https://"),
                    f"Invalid URL: {src.url}",
                )

    def test_polymarket_single_multi_and_noise_filter(self) -> None:
        payload = {
            "events": [
                {
                    "title": "Ukraine ceasefire in 2026?",
                    "slug": "ukraine-ceasefire-2026",
                    "volume": 2500000,
                    "endDate": "2026-12-31T23:59:59Z",
                    "closed": False,
                    "markets": [
                        {
                            "groupItemTitle": "By June 30",
                            "outcomes": '["Yes", "No"]',
                            "outcomePrices": '["0.28", "0.72"]',
                            "closed": False,
                        },
                        {
                            "groupItemTitle": "By Dec 31",
                            "outcomes": ["Yes", "No"],
                            "outcomePrices": [0.54, 0.46],
                            "closed": False,
                        },
                    ],
                },
                {
                    "title": "Will Zelenskyy visit Brussels this month?",
                    "slug": "zelenskyy-brussels",
                    "volume": 100000,
                    "closed": False,
                    "markets": [
                        {
                            "outcomes": '["Yes", "No"]',
                            "outcomePrices": '["0.65", "0.35"]',
                            "closed": False,
                        }
                    ],
                },
                {
                    "title": "Ukraine to qualify for World Cup 2026?",
                    "slug": "ukraine-world-cup",
                    "volume": 9000000,
                    "closed": False,
                    "markets": [
                        {
                            "outcomes": '["Yes", "No"]',
                            "outcomePrices": '["0.40", "0.60"]',
                            "closed": False,
                        }
                    ],
                },
            ]
        }
        parsed = parse_polymarket_payload(payload, limit=10)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0].platform, "Polymarket")
        self.assertEqual(parsed[0].odds_text, "By June 30: 28% | By Dec 31: 54%")
        self.assertEqual(
            parsed[0].url, "https://polymarket.com/event/ukraine-ceasefire-2026"
        )
        self.assertEqual(parsed[1].odds_text, "Так: 65% / Ні: 35%")

    def test_manifold_metaculus_and_resilience(self) -> None:
        manifold_data = [
            {
                "question": "Will Ukraine join the EU before 2030?",
                "url": "https://manifold.markets/user/ukraine-eu-2030",
                "probability": 0.31,
                "volume": 4200,
                "isResolved": False,
            },
            {
                "question": "Ukraine wins Eurovision 2026?",
                "url": "https://manifold.markets/user/eurovision",
                "probability": 0.15,
                "isResolved": False,
            },
        ]
        manifold = parse_manifold_payload(manifold_data)
        self.assertEqual(len(manifold), 1)
        self.assertEqual(manifold[0].odds_text, "Так: 31%")

        metaculus_data = {
            "results": [
                {
                    "id": 12345,
                    "title": "Russia-Ukraine bilateral ceasefire before 2027?",
                    "question": {
                        "type": "binary",
                        "aggregations": {
                            "recency_weighted": {"latest": {"centers": [0.42]}}
                        },
                    },
                }
            ]
        }
        metaculus = parse_metaculus_payload(metaculus_data)
        self.assertEqual(len(metaculus), 1)
        self.assertEqual(metaculus[0].odds_text, "Прогноз спільноти: 42%")
        self.assertEqual(
            metaculus[0].url, "https://www.metaculus.com/questions/12345/"
        )

        def failing_fetcher() -> list[PredictionMarket]:
            raise TimeoutError("API down")

        def ok_fetcher() -> list[PredictionMarket]:
            return manifold

        combined, errors = fetch_all_ukraine_markets(
            fetchers=[("Polymarket", failing_fetcher), ("Manifold", ok_fetcher)]
        )
        self.assertEqual(len(combined), 1)
        self.assertEqual(len(errors), 1)


class UkraineDigestTests(unittest.TestCase):
    def _sample_inputs(
        self,
    ) -> tuple[AppConfig, dict[str, list[Article]], list[PredictionMarket]]:
        cfg = AppConfig(
            max_age_hours=48,
            max_items_per_feed=8,
            max_items_per_region=14,
            language="uk",
            regions=[
                RegionConfig(
                    "us_mainstream",
                    "США: мейнстрім",
                    [FeedSource("NYT", "https://nyt.test/rss")],
                ),
                RegionConfig(
                    "us_conservative_and_skeptics",
                    "США: скептики",
                    [FeedSource("WSJ", "https://wsj.test/rss")],
                ),
            ],
        )
        now = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)
        articles = {
            "us_mainstream": [
                Article(
                    title="US and EU discuss security guarantees for Ukraine",
                    url="https://nyt.test/guarantees",
                    summary="Talks focus on long-term defense commitments.",
                    source_name="NYT",
                    region_id="us_mainstream",
                    region_name="США: мейнстрім",
                    published_at=now,
                )
            ],
            "us_conservative_and_skeptics": [
                Article(
                    title="Lawmakers debate conditions for Ukraine funding",
                    url="https://wsj.test/funding-debate",
                    summary="Skeptics push for clearer negotiation roadmap.",
                    source_name="WSJ",
                    region_id="us_conservative_and_skeptics",
                    region_name="США: скептики",
                    published_at=now,
                )
            ],
        }
        markets = [
            PredictionMarket(
                platform="Polymarket",
                question="Ukraine ceasefire by Q3 2026?",
                odds_text="Так: 38% / Ні: 62%",
                volume_usd=1200000.0,
                url="https://polymarket.com/event/ukraine-ceasefire-q3",
            )
        ]
        return cfg, articles, markets

    def test_prompt_parse_verification_fallback_and_telegram_formatting(self) -> None:
        cfg, articles, markets = self._sample_inputs()
        prompt, id_map, market_map = build_ukraine_prompt(
            articles, cfg, markets, "2026-12-11"
        )
        self.assertIn("[1] (NYT)", prompt)
        self.assertIn("[M1] (Polymarket)", prompt)

        calls: list[str] = []

        def fake_generate(model_name: str, _prompt: str) -> str:
            calls.append(model_name)
            if len(calls) == 1:
                raise RuntimeError("503 unavailable")
            return json.dumps(
                {
                    "headline_summary": "Світові медіа порівнюють сценарії переговорів <script>x</script>.",
                    "world_perspectives": [
                        {
                            "topic": "Гарантії безпеки та умови допомоги",
                            "comparison": "Мейнстрім наполягає на довгій підтримці, скептики вимагають чітких умов переговорів.",
                            "viewpoints": [
                                {
                                    "viewpoint": "США: мейнстрім",
                                    "summary": "Акцент на посиленні позиції Києва.",
                                    "source_ids": [1, 999],
                                },
                                {
                                    "viewpoint": "США: скептики",
                                    "summary": "Заклик прив'язати допомогу до плану переговорів.",
                                    "source_ids": [2],
                                },
                            ],
                        }
                    ],
                    "peace_outlook": {
                        "assessment": "Переговори обговорюються активніше, але ключові умови досі не узгоджені.",
                        "optimistic_signals": ["Дипломатичні контакти у Європі"],
                        "skeptical_signals": ["Розбіжності щодо гарантій безпеки"],
                        "source_ids": [1, 2],
                    },
                    "market_summary": "Ринки оцінюють імовірність перемир'я помірковано.",
                    "market_highlights": [
                        {
                            "market_id": "M1",
                            "question_uk": "Перемир'я в Україні до 3 кварталу 2026?",
                            "odds": "Так: 38% / Ні: 62%",
                            "note": "Трейдери заклали помірні шанси на швидку паузу.",
                        },
                        {
                            "market_id": "M99",
                            "question_uk": "Вигаданий ринок",
                            "odds": "99%",
                            "note": "Має бути відфільтровано.",
                        },
                    ],
                    "key_developments": [
                        {
                            "country": "США",
                            "title": "Дебати щодо фінансування",
                            "summary": "Тривають дискусії в Конгресі.",
                            "source_ids": [2],
                        }
                    ],
                },
                ensure_ascii=False,
            )

        report = summarize_ukraine_news(
            articles,
            cfg,
            markets,
            "2026-12-11",
            preferred_model="gemini-3.8-flash",
            generate_fn=fake_generate,
        )
        self.assertEqual(calls, ["gemini-3.8-flash", "gemini-3-flash-preview"])
        self.assertEqual(report.model_used, "gemini-3-flash-preview")
        self.assertEqual(len(report.market_highlights), 1)
        self.assertEqual(
            report.market_highlights[0].url,
            "https://polymarket.com/event/ukraine-ceasefire-q3",
        )
        self.assertEqual(len(report.world_perspectives[0].viewpoints[0].sources), 1)

        chunks = format_ukraine_telegram_messages(report, "2026-12-11", max_length=4000)
        self.assertGreaterEqual(len(chunks), 1)
        joined = "\n".join(chunks)
        self.assertIn("Біржі прогнозів", joined)
        self.assertIn("https://polymarket.com/event/ukraine-ceasefire-q3", joined)
        self.assertNotIn("<script>x</script>", joined)
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", joined)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 4000)

        # Also test parse_ukraine_json with fenced JSON
        fenced = "```json\n" + fake_generate("m", "p") + "\n```"
        rep2 = parse_ukraine_json(fenced, id_map, market_map, model_used="m")
        self.assertEqual(len(rep2.market_highlights), 1)

    def test_end_to_end_ukraine_main_dry_run(self) -> None:
        def fake_loader(source: FeedSource, region: RegionConfig) -> list[Article]:
            return [
                Article(
                    title=f"Ukraine update from {source.name}",
                    url=f"https://news.example/{region.id}/{abs(hash(source.name)) % 1000}",
                    summary="Discussion of peace talks and aid.",
                    source_name=source.name,
                    region_id=region.id,
                    region_name=region.name,
                    published_at=datetime.now(timezone.utc) - timedelta(hours=2),
                )
            ]

        def fake_markets() -> tuple[list[PredictionMarket], list[str]]:
            return (
                [
                    PredictionMarket(
                        platform="Polymarket",
                        question="Ukraine ceasefire in 2026?",
                        odds_text="Так: 45% / Ні: 55%",
                        volume_usd=500000.0,
                        url="https://polymarket.com/event/ukraine-ceasefire-2026",
                    )
                ],
                [],
            )

        def fake_generate(_model: str, _prompt: str) -> str:
            return json.dumps(
                {
                    "headline_summary": "Тестовий огляд України.",
                    "world_perspectives": [
                        {
                            "topic": "Мирні переговори",
                            "comparison": "Різні підходи до умов.",
                            "viewpoints": [
                                {
                                    "viewpoint": "Європа",
                                    "summary": "Підтримка гарантій.",
                                    "source_ids": [1],
                                }
                            ],
                        }
                    ],
                    "peace_outlook": {
                        "assessment": "Обережні дипломатичні сигнали.",
                        "optimistic_signals": ["Нові консультації"],
                        "skeptical_signals": ["Жорсткі вимоги сторін"],
                        "source_ids": [1],
                    },
                    "market_summary": "Ставки збалансовані.",
                    "market_highlights": [
                        {
                            "market_id": "M1",
                            "question_uk": "Перемир'я в Україні у 2026?",
                            "odds": "Так: 45% / Ні: 55%",
                            "note": "Ринок оцінює шанси як близькі до 50/50.",
                        }
                    ],
                    "key_developments": [],
                },
                ensure_ascii=False,
            )

        with tempfile.TemporaryDirectory() as tmp_dir:
            code = ukraine_main(
                [
                    "--config",
                    str(PROJECT_ROOT / "config" / "ukraine_sources.yaml"),
                    "--dry-run",
                    "--output-dir",
                    tmp_dir,
                    "--date",
                    "2026-12-11",
                ],
                feed_loader=fake_loader,
                market_loader=fake_markets,
                generate_fn=fake_generate,
            )
            self.assertEqual(code, 0)
            out = Path(tmp_dir)
            self.assertTrue((out / "digest.html").exists())
            self.assertTrue((out / "digest.txt").exists())
            self.assertTrue((out / "digest_telegram.txt").exists())
            tg_txt = (out / "digest_telegram.txt").read_text(encoding="utf-8")
            plain_txt = (out / "digest.txt").read_text(encoding="utf-8")
            self.assertIn("Перемир&#x27;я в Україні у 2026?", tg_txt)
            self.assertIn("Перемир'я в Україні у 2026?", plain_txt)

    def test_telegram_chunking_keeps_tags_balanced_with_long_urls(self) -> None:
        long_sources = [
            SourceRef(
                name=f"Google News Source {i}",
                url=f"https://news.google.com/rss/articles/{'A' * 390}_{i}",
            )
            for i in range(12)
        ]
        report = UkraineDigestReport(
            headline_summary="Огляд дня.",
            world_perspectives=[
                PerspectiveTopic(
                    topic="Довга тема зіставлення",
                    comparison="Детальне порівняння поглядів.",
                    viewpoints=[
                        PerspectivePoint(
                            viewpoint="США та Європа",
                            summary=("Дуже довгий аналітичний текст із багатьма деталями. " * 90).strip(),
                            sources=long_sources,
                        )
                    ],
                )
            ],
            peace_outlook=PeaceOutlook(
                assessment=("Оцінка шансів на мирні переговори. " * 130).strip(),
                optimistic_signals=["Сигнал 1"],
                skeptical_signals=["Ризик 1"],
                sources=long_sources,
            ),
            market_summary="Ринки активні.",
            market_highlights=[],
            key_developments=[],
            model_used="gemini-3.8-flash",
        )
        chunks = format_ukraine_telegram_messages(report, "2026-12-11", max_length=4000)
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


if __name__ == "__main__":
    unittest.main()
