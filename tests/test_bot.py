from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import tempfile
import unittest

from src.config import load_config
from src.fetcher import clean_text, fetch_all_news, normalize_url, parse_feed_xml
from src.formatter import (
    format_email_html,
    format_email_text,
    format_telegram_messages,
)
from src.main import main
from src.models import (
    AppConfig,
    Article,
    BriefItem,
    DigestItem,
    DigestReport,
    FeedSource,
    FetchStats,
    RegionConfig,
    RegionDigest,
    SourceRef,
)
from src.summarizer import build_prompt, parse_digest_json, should_use_vertexai, summarize_news

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class ConfigTests(unittest.TestCase):
    def test_load_real_sources_yaml(self) -> None:
        cfg = load_config(PROJECT_ROOT / "config" / "sources.yaml")
        self.assertEqual(len(cfg.regions), 9)
        self.assertEqual(cfg.language, "uk")
        self.assertGreater(cfg.max_age_hours, 0)
        for region in cfg.regions:
            self.assertTrue(region.id)
            self.assertTrue(region.name)
            self.assertGreaterEqual(len(region.sources), 2)
            for src in region.sources:
                self.assertTrue(
                    src.url.startswith("http://") or src.url.startswith("https://"),
                    f"Invalid URL: {src.url}",
                )


class FetcherTests(unittest.TestCase):
    def setUp(self) -> None:
        self.region = RegionConfig(
            id="europe",
            name="Європа",
            sources=[FeedSource(name="TestFeed", url="https://example.com/rss")],
        )
        self.source = self.region.sources[0]

    def test_clean_text_and_normalize_url(self) -> None:
        cleaned = clean_text("<p>Hello &amp; <b>world</b>!</p>   extra\n\tspaces", max_len=50)
        self.assertEqual(cleaned, "Hello & world! extra spaces")

        long_text = clean_text("word " * 80, max_len=40)
        self.assertLessEqual(len(long_text), 40)
        self.assertTrue(long_text.endswith("…"))

        self.assertEqual(
            normalize_url("https://Example.com/news/story/?utm_source=rss&id=5#top"),
            "https://example.com/news/story?id=5",
        )

    def test_parse_rss2_atom_and_rdf_feeds(self) -> None:
        rss2 = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0">
          <channel>
            <item>
              <title>EU Summit Reaches &amp; Approves Deal</title>
              <link>https://example.com/eu-deal</link>
              <description>&lt;p&gt;Leaders agreed on new energy package.&lt;/p&gt;</description>
              <pubDate>Fri, 11 Dec 2026 05:00:00 GMT</pubDate>
            </item>
          </channel>
        </rss>"""
        rss_articles = parse_feed_xml(rss2, self.source, self.region)
        self.assertEqual(len(rss_articles), 1)
        self.assertEqual(rss_articles[0].title, "EU Summit Reaches & Approves Deal")
        self.assertEqual(rss_articles[0].summary, "Leaders agreed on new energy package.")
        self.assertEqual(
            rss_articles[0].published_at,
            datetime(2026, 12, 11, 5, 0, tzinfo=timezone.utc),
        )

        atom = b"""<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>Tokyo Markets Rally</title>
            <link rel="alternate" href="https://example.com/tokyo-rally" />
            <summary>Tech shares rose 2.5 percent.</summary>
            <updated>2026-12-11T04:15:00Z</updated>
          </entry>
        </feed>"""
        atom_articles = parse_feed_xml(atom, self.source, self.region)
        self.assertEqual(len(atom_articles), 1)
        self.assertEqual(atom_articles[0].url, "https://example.com/tokyo-rally")
        self.assertEqual(
            atom_articles[0].published_at,
            datetime(2026, 12, 11, 4, 15, tzinfo=timezone.utc),
        )

        rdf = b"""<?xml version="1.0" encoding="UTF-8"?>
        <rdf:RDF
          xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
          xmlns="http://purl.org/rss/1.0/"
          xmlns:dc="http://purl.org/dc/elements/1.1/">
          <item rdf:about="https://example.com/rdf-1">
            <title>African Union Trade Accord</title>
            <link>https://example.com/rdf-1</link>
            <description>Cross-border tariffs lowered.</description>
            <dc:date>2026-12-11T03:00:00Z</dc:date>
          </item>
        </rdf:RDF>"""
        rdf_articles = parse_feed_xml(rdf, self.source, self.region)
        self.assertEqual(len(rdf_articles), 1)
        self.assertEqual(rdf_articles[0].title, "African Union Trade Accord")

    def test_fetch_all_news_dedup_age_filter_and_resilience(self) -> None:
        now = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)
        cfg = AppConfig(
            max_age_hours=24,
            max_items_per_feed=10,
            max_items_per_region=10,
            language="uk",
            regions=[
                RegionConfig(
                    id="europe",
                    name="Європа",
                    sources=[
                        FeedSource("GoodFeed1", "https://good1.example/rss"),
                        FeedSource("BrokenFeed", "https://broken.example/rss"),
                    ],
                ),
                RegionConfig(
                    id="asia",
                    name="Азія",
                    sources=[FeedSource("GoodFeed2", "https://good2.example/rss")],
                ),
            ],
        )

        def fake_loader(source: FeedSource, region: RegionConfig) -> list[Article]:
            if source.name == "BrokenFeed":
                raise ConnectionError("timeout")
            if source.name == "GoodFeed1":
                return [
                    Article(
                        title="Fresh EU Story",
                        url="https://news.example/eu?utm_source=feed",
                        summary="Fresh",
                        source_name=source.name,
                        region_id=region.id,
                        region_name=region.name,
                        published_at=now - timedelta(hours=2),
                    ),
                    Article(
                        title="Fresh EU Story Duplicate URL",
                        url="https://news.example/eu/",
                        summary="Dup URL",
                        source_name=source.name,
                        region_id=region.id,
                        region_name=region.name,
                        published_at=now - timedelta(hours=3),
                    ),
                    Article(
                        title="Too Old Story",
                        url="https://news.example/old",
                        summary="Old",
                        source_name=source.name,
                        region_id=region.id,
                        region_name=region.name,
                        published_at=now - timedelta(hours=40),
                    ),
                ]
            return [
                Article(
                    title="Fresh EU Story",  # duplicate title across regions
                    url="https://other.example/eu",
                    summary="Dup title",
                    source_name=source.name,
                    region_id=region.id,
                    region_name=region.name,
                    published_at=now - timedelta(hours=1),
                ),
                Article(
                    title="ASEAN Infrastructure Deal",
                    url="https://asia.example/asean",
                    summary="Ports and rail.",
                    source_name=source.name,
                    region_id=region.id,
                    region_name=region.name,
                    published_at=now - timedelta(hours=4),
                ),
            ]

        by_region, stats = fetch_all_news(cfg, now=now, feed_loader=fake_loader)
        self.assertEqual(stats.feeds_total, 3)
        self.assertEqual(stats.feeds_ok, 2)
        self.assertEqual(stats.feeds_failed, 1)
        self.assertEqual(stats.articles_collected, 2)
        self.assertEqual([a.title for a in by_region["europe"]], ["Fresh EU Story"])
        self.assertEqual(
            [a.title for a in by_region["asia"]], ["ASEAN Infrastructure Deal"]
        )


class SummarizerTests(unittest.TestCase):
    def _sample_config_and_articles(self) -> tuple[AppConfig, dict[str, list[Article]]]:
        cfg = AppConfig(
            max_age_hours=24,
            max_items_per_feed=10,
            max_items_per_region=10,
            language="uk",
            regions=[
                RegionConfig("europe", "Європа", [FeedSource("BBC", "https://bbc.test/rss")]),
                RegionConfig("africa", "Африка", [FeedSource("AllAfrica", "https://af.test/rss")]),
            ],
        )
        now = datetime(2026, 12, 11, 7, 0, tzinfo=timezone.utc)
        articles = {
            "europe": [
                Article(
                    title="EU energy grid upgrade",
                    url="https://bbc.test/eu-grid",
                    summary="Grid expansion announced.",
                    source_name="BBC",
                    region_id="europe",
                    region_name="Європа",
                    published_at=now,
                )
            ],
            "africa": [
                Article(
                    title="Kenya solar plant opens",
                    url="https://af.test/kenya-solar",
                    summary="New 200MW capacity.",
                    source_name="AllAfrica",
                    region_id="africa",
                    region_name="Африка",
                    published_at=now,
                )
            ],
        }
        return cfg, articles

    def test_build_prompt_and_parse_digest_json_filters_invalid_ids(self) -> None:
        cfg, articles = self._sample_config_and_articles()
        prompt, id_map = build_prompt(articles, cfg, "2026-12-11")
        self.assertIn("[1] (BBC) EU energy grid upgrade", prompt)
        self.assertIn("[2] (AllAfrica) Kenya solar plant opens", prompt)

        fenced_json = """```json
        {
          "headline_summary": "Енергетичний перехід у Європі та Африці.",
          "top_stories": [
            {
              "country": "ЄС",
              "title": "ЄС оновлює енергомережі",
              "summary": "Оголошено масштабне розширення мереж.",
              "source_ids": [1, 999, 1]
            }
          ],
          "regions": [
            {
              "region_name": "Африка",
              "items": [
                {
                  "country": "Кенія",
                  "title": "Нова сонячна станція",
                  "summary": "Запущено 200 МВт потужностей.",
                  "source_ids": [2]
                }
              ]
            }
          ],
          "one_line_briefs": [
            {
              "country": "Світ",
              "text": "Короткий факт.",
              "source_ids": [2]
            }
          ]
        }
        ```"""
        report = parse_digest_json(fenced_json, id_map, model_used="gemini-3.8-flash")
        self.assertEqual(len(report.top_stories), 1)
        self.assertEqual(
            report.top_stories[0].sources,
            [SourceRef(name="BBC", url="https://bbc.test/eu-grid")],
        )
        self.assertEqual(report.regions[0].items[0].country, "Кенія")

    def test_summarize_news_falls_back_to_next_model(self) -> None:
        cfg, articles = self._sample_config_and_articles()
        calls: list[str] = []

        def fake_generate(model_name: str, _prompt: str) -> str:
            calls.append(model_name)
            if len(calls) == 1:
                raise RuntimeError("429 quota exceeded")
            return json.dumps(
                {
                    "headline_summary": "Короткий огляд дня.",
                    "top_stories": [
                        {
                            "country": "ЄС",
                            "title": "Енергомережі ЄС",
                            "summary": "Деталі оновлення.",
                            "source_ids": [1],
                        }
                    ],
                    "regions": [],
                    "one_line_briefs": [],
                },
                ensure_ascii=False,
            )

        report = summarize_news(
            articles,
            cfg,
            "2026-12-11",
            preferred_model="gemini-3.8-flash",
            generate_fn=fake_generate,
        )
        self.assertEqual(calls, ["gemini-3.8-flash", "gemini-3-flash-preview"])
        self.assertEqual(report.model_used, "gemini-3-flash-preview")

    def test_should_use_vertexai_detection(self) -> None:
        prev = os.environ.pop("GOOGLE_GENAI_USE_VERTEXAI", None)
        try:
            self.assertFalse(should_use_vertexai("AQ.testkey123"))
            self.assertFalse(should_use_vertexai("AIzaTestKey123"))
            os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "true"
            self.assertTrue(should_use_vertexai("AQ.testkey123"))
        finally:
            if prev is None:
                os.environ.pop("GOOGLE_GENAI_USE_VERTEXAI", None)
            else:
                os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = prev


class FormatterAndMainTests(unittest.TestCase):
    def _sample_report(self) -> DigestReport:
        return DigestReport(
            headline_summary="Головні події дня з усіх континентів.",
            top_stories=[
                DigestItem(
                    country="Бразилія <script>alert(1)</script>",
                    title="Саміт у Ріо",
                    summary="Лідери обговорили клімат & торгівлю.",
                    sources=[SourceRef("MercoPress", "https://en.mercopress.com/1")],
                )
            ],
            regions=[
                RegionDigest(
                    region_name="Азія",
                    items=[
                        DigestItem(
                            country="Японія",
                            title="Нові інвестиції в чипи",
                            summary="Уряд схвалив пакет підтримки.",
                            sources=[SourceRef("BBC Asia", "https://bbc.test/asia-1")],
                        )
                    ],
                )
            ],
            one_line_briefs=[
                BriefItem(
                    country="Австралія",
                    text="Запущено нову лінію електропередач.",
                    sources=[SourceRef("ABC", "https://abc.test/1")],
                )
            ],
            model_used="gemini-3.8-flash",
        )

    def test_formatters_escape_html_and_split_telegram_chunks(self) -> None:
        report = self._sample_report()
        stats = FetchStats(feeds_total=27, feeds_ok=26, feeds_failed=1, articles_collected=110)

        html_out = format_email_html(report, "2026-12-11", stats)
        self.assertIn("Головне у світі", html_out)
        self.assertIn("Коротко одним рядком", html_out)
        self.assertIn("https://en.mercopress.com/1", html_out)
        self.assertNotIn("<script>alert(1)</script>", html_out)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_out)

        text_out = format_email_text(report, "2026-12-11", stats)
        self.assertIn("ГОЛОВНЕ У СВІТІ", text_out)
        self.assertIn("https://bbc.test/asia-1", text_out)

        # Stress test Telegram chunking with many items
        large_report = DigestReport(
            headline_summary="Огляд " * 40,
            top_stories=report.top_stories * 8,
            regions=[
                RegionDigest(
                    region_name=f"Регіон {i}",
                    items=[
                        DigestItem(
                            country="Країна",
                            title=f"Подія {i}-{j}",
                            summary="Докладний опис важливої міжнародної події. " * 6,
                            sources=[SourceRef("Джерело", f"https://example.com/{i}/{j}")],
                        )
                        for j in range(5)
                    ],
                )
                for i in range(6)
            ],
            one_line_briefs=report.one_line_briefs * 10,
            model_used="gemini-3.8-flash",
        )
        chunks = format_telegram_messages(large_report, "2026-12-11", max_length=4000)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 4000)
            self._assert_balanced_html(chunk)

    def _assert_balanced_html(self, snippet: str) -> None:
        stack: list[str] = []

        class Checker(HTMLParser):
            def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
                stack.append(tag)

            def handle_endtag(self, tag: str) -> None:
                if not stack or stack[-1] != tag:
                    raise AssertionError(f"Mismatched end tag </{tag}>; stack={stack}")
                stack.pop()

        Checker(convert_charrefs=False).feed(snippet)
        self.assertEqual(stack, [], f"Unclosed tags {stack} in chunk: {snippet}")

    def test_end_to_end_main_dry_run(self) -> None:
        def fake_loader(source: FeedSource, region: RegionConfig) -> list[Article]:
            return [
                Article(
                    title=f"Headline from {source.name}",
                    url=f"https://news.example/{region.id}/{source.name.replace(' ', '_')}",
                    summary="Important regional update.",
                    source_name=source.name,
                    region_id=region.id,
                    region_name=region.name,
                    published_at=datetime.now(timezone.utc) - timedelta(hours=1),
                )
            ]

        def fake_generate(model_name: str, _prompt: str) -> str:
            return json.dumps(
                {
                    "headline_summary": "Світовий огляд готовий.",
                    "top_stories": [
                        {
                            "country": "Україна",
                            "title": "Головна подія",
                            "summary": "Короткий підсумок.",
                            "source_ids": [1],
                        }
                    ],
                    "regions": [
                        {
                            "region_name": "Африка",
                            "items": [
                                {
                                    "country": "Нігерія",
                                    "title": "Регіональна новина",
                                    "summary": "Короткий опис.",
                                    "source_ids": [2],
                                }
                            ],
                        }
                    ],
                    "one_line_briefs": [],
                },
                ensure_ascii=False,
            )

        with tempfile.TemporaryDirectory() as tmp_dir:
            code = main(
                [
                    "--config",
                    str(PROJECT_ROOT / "config" / "sources.yaml"),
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
            out_path = Path(tmp_dir)
            self.assertTrue((out_path / "digest.html").exists())
            self.assertTrue((out_path / "digest.txt").exists())
            self.assertTrue((out_path / "digest_telegram.txt").exists())
            html_content = (out_path / "digest.html").read_text(encoding="utf-8")
            self.assertIn("Світовий огляд готовий.", html_content)


if __name__ == "__main__":
    unittest.main()
