"""Tests for RSS/web topic discovery, normalization, and dedupe."""

from __future__ import annotations

from datetime import UTC, datetime

import feedparser
import httpx
import pytest

from smm.content.sources import (
    FeedEntry,
    discover_topics,
    fetch_feed_entries,
    topic_hash,
)
from smm.db import init_db, save_post


@pytest.fixture
def db(settings):
    connection = init_db(settings.db_path)
    yield connection
    connection.close()


def _entry(title: str, url: str, published: str) -> FeedEntry:
    return FeedEntry(
        title=title,
        url=url,
        summary="A short free AI tool summary.",
        published_at=datetime.fromisoformat(published),
        source_name="Example News",
    )


def test_topic_hash_is_stable_for_same_normalized_title():
    assert topic_hash("New Free AI Tool!") == topic_hash("new free ai tool")


def test_topic_hash_differs_for_different_titles():
    assert topic_hash("Free AI tool") != topic_hash("Paid AI tool")


def test_discover_topics_filters_recent_hashes(mocker, settings, db):
    entries = [
        _entry("Free AI tool one", "https://example.com/one", "2026-11-29T10:00:00+00:00"),
        _entry("Free AI tool two", "https://example.com/two", "2026-11-29T11:00:00+00:00"),
    ]
    mocker.patch("smm.content.sources.fetch_feed_entries", return_value=entries)
    mocker.patch(
        "smm.content.sources.topic_hash",
        side_effect=lambda title: {
            "Free AI tool one": "same-hash",
            "Free AI tool two": "fresh-hash",
        }[title],
    )
    save_post(
        db,
        topic_hash="same-hash",
        status="published",
        published_at="2026-11-29T10:30:00+00:00",
    )

    topics = discover_topics(settings, db, now="2026-11-29T12:00:00+00:00")

    assert [topic.topic_hash for topic in topics] == ["fresh-hash"]


RSS_XML = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>Example AI News</title>
<item><title>New free AI tool</title>
<link>https://example.com/free?utm_source=feed</link>
<description>&lt;p&gt;A &lt;b&gt;free&lt;/b&gt; tool for prompts.&lt;/p&gt;</description>
<pubDate>Sat, 29 Nov 2026 10:00:00 GMT</pubDate></item>
</channel></rss>"""


def test_fetch_feed_entries_reads_public_feed_without_article_scraping(mocker):
    response = httpx.Response(200, content=RSS_XML.encode("utf-8"), request=httpx.Request("GET", "https://example.com/rss.xml"))
    get_mock = mocker.patch("smm.content.sources.httpx.get", return_value=response)
    parse_mock = mocker.patch("smm.content.sources.feedparser.parse", wraps=feedparser.parse)

    entries = fetch_feed_entries("https://example.com/rss.xml")

    assert get_mock.call_args.args == ("https://example.com/rss.xml",)
    assert get_mock.call_args.kwargs["timeout"] == 15.0
    assert get_mock.call_args.kwargs["follow_redirects"] is True
    assert parse_mock.called
    assert len(entries) == 1
    assert entries[0].title == "New free AI tool"
    assert entries[0].url == "https://example.com/free"
    assert entries[0].summary == "A free tool for prompts."
    assert entries[0].published_at == datetime(2026, 11, 29, 10, 0, tzinfo=UTC)
    assert entries[0].source_name == "Example AI News"


def test_fetch_feed_entries_returns_empty_on_timeout(mocker):
    mocker.patch("smm.content.sources.httpx.get", side_effect=httpx.TimeoutException("timed out"))
    parse_mock = mocker.patch("smm.content.sources.feedparser.parse")

    entries = fetch_feed_entries("https://example.com/rss.xml")

    assert entries == []
    parse_mock.assert_not_called()


def test_discover_topics_normalizes_fields_and_keeps_attribution(mocker, settings, db):
    entries = [
        FeedEntry(
            title="  Free AI  Tool!  ",
            url="https://EXAMPLE.com/path/?utm_source=x&fbclid=abc&id=7#top",
            summary="<p>Short &amp; sweet</p>",
            published_at=datetime(2026, 11, 29, 11, 0, tzinfo=UTC),
            source_name="Example",
        )
    ]
    mocker.patch("smm.content.sources.fetch_feed_entries", return_value=entries)

    topics = discover_topics(settings, db, now="2026-11-29T12:00:00+00:00")

    assert len(topics) == 1
    topic = topics[0]
    assert topic.title == "Free AI Tool!"
    assert topic.source_url == "https://example.com/path?id=7"
    assert topic.summary == "Short & sweet"
    assert topic.source_name == "Example"
    assert topic.published_at == "2026-11-29T11:00:00+00:00"


def test_discover_topics_drops_stale_undated_and_future_entries(mocker, settings, db):
    entries = [
        FeedEntry(title="Old AI news", published_at=datetime(2026, 11, 1, tzinfo=UTC)),
        FeedEntry(title="Undated AI news", published_at=None),
        FeedEntry(title="Future AI news", published_at=datetime(2026, 12, 5, tzinfo=UTC)),
        FeedEntry(
            title="Fresh free AI tool",
            published_at=datetime(2026, 11, 29, 11, 0, tzinfo=UTC),
        ),
    ]
    mocker.patch("smm.content.sources.fetch_feed_entries", return_value=entries)

    topics = discover_topics(settings, db, now="2026-11-29T12:00:00+00:00")

    assert [topic.title for topic in topics] == ["Fresh free AI tool"]


def test_discover_topics_prefers_free_howto_and_excludes_non_ai(mocker, settings, db):
    entries = [
        FeedEntry(
            title="Bakery opens downtown",
            summary="Local news about bread.",
            published_at=datetime(2026, 11, 29, 11, 50, tzinfo=UTC),
        ),
        FeedEntry(
            title="AI regulation bill advances",
            summary="Policy news from Brussels.",
            published_at=datetime(2026, 11, 29, 11, 40, tzinfo=UTC),
        ),
        FeedEntry(
            title="How to use a free open-source AI tool",
            summary="A practical free-tier guide with prompts and tips.",
            published_at=datetime(2026, 11, 29, 11, 0, tzinfo=UTC),
        ),
    ]
    mocker.patch("smm.content.sources.fetch_feed_entries", return_value=entries)

    topics = discover_topics(settings, db, now="2026-11-29T12:00:00+00:00")

    assert [topic.title for topic in topics] == [
        "How to use a free open-source AI tool",
        "AI regulation bill advances",
    ]


def test_discover_topics_deduplicates_same_link_across_feeds(mocker, settings, db):
    entries = [
        FeedEntry(
            title="Free AI tool launch",
            url="https://example.com/launch",
            published_at=datetime(2026, 11, 29, 11, 0, tzinfo=UTC),
        ),
        FeedEntry(
            title="Free AI tool launch (mirror)",
            url="https://example.com/launch?utm_source=other",
            published_at=datetime(2026, 11, 29, 11, 5, tzinfo=UTC),
        ),
    ]
    mocker.patch("smm.content.sources.fetch_feed_entries", return_value=entries)

    topics = discover_topics(settings, db, now="2026-11-29T12:00:00+00:00")

    assert [topic.title for topic in topics] == ["Free AI tool launch"]


def test_discover_topics_caps_results(mocker, settings, db):
    entries = [
        FeedEntry(
            title=f"Free AI tool {index}",
            published_at=datetime(2026, 11, 29, 11, 0, tzinfo=UTC),
        )
        for index in range(12)
    ]
    mocker.patch("smm.content.sources.fetch_feed_entries", return_value=entries)

    topics = discover_topics(settings, db, now="2026-11-29T12:00:00+00:00")

    assert len(topics) == 10


def test_discover_topics_continues_after_one_feed_fails(mocker, monkeypatch, settings, db):
    monkeypatch.setattr(
        settings, "news_feeds", ["https://bad.example/rss", "https://good.example/rss"]
    )
    entries = [
        FeedEntry(
            title="Fresh free AI tool",
            published_at=datetime(2026, 11, 29, 11, 0, tzinfo=UTC),
        )
    ]
    mocker.patch(
        "smm.content.sources.fetch_feed_entries",
        side_effect=[OSError("feed down"), entries],
    )

    topics = discover_topics(settings, db, now="2026-11-29T12:00:00+00:00")

    assert [topic.title for topic in topics] == ["Fresh free AI tool"]


def test_discover_topics_skips_web_search_when_unconfigured(mocker, settings, db):
    mocker.patch("smm.content.sources.fetch_feed_entries", return_value=[])
    post_mock = mocker.patch("smm.content.sources.httpx.post")

    topics = discover_topics(settings, db, now="2026-11-29T12:00:00+00:00")

    assert topics == []
    post_mock.assert_not_called()


def test_discover_topics_includes_web_search_when_configured(mocker, monkeypatch, settings, db):
    monkeypatch.setattr(settings, "search_api_key", "test-search-key")
    monkeypatch.setattr(settings, "search_api_url", "https://search.example/v1")
    mocker.patch("smm.content.sources.fetch_feed_entries", return_value=[])
    post_mock = mocker.patch(
        "smm.content.sources.httpx.post",
        return_value=httpx.Response(
            200,
            request=httpx.Request("POST", "https://search.example/v1"),
            json={
                "results": [
                    {
                        "title": "Free AI prompt guide",
                        "url": "https://example.com/guide?utm_source=search",
                        "snippet": "A free guide.",
                        "published": "2026-11-29T11:30:00+00:00",
                    }
                ]
            },
        ),
    )

    topics = discover_topics(settings, db, now="2026-11-29T12:00:00+00:00")

    assert [topic.title for topic in topics] == ["Free AI prompt guide"]
    assert topics[0].source_url == "https://example.com/guide"
    assert topics[0].source_name == "Web search"
    request = post_mock.call_args
    assert request.kwargs["headers"]["Authorization"] == "Bearer test-search-key"
    assert "free" in request.kwargs["json"]["query"].lower()


def test_discover_topics_keeps_feed_results_when_search_fails(mocker, monkeypatch, settings, db):
    monkeypatch.setattr(settings, "search_api_key", "test-search-key")
    monkeypatch.setattr(settings, "search_api_url", "https://search.example/v1")
    entries = [
        FeedEntry(
            title="Fresh free AI tool",
            published_at=datetime(2026, 11, 29, 11, 0, tzinfo=UTC),
        )
    ]
    mocker.patch("smm.content.sources.fetch_feed_entries", return_value=entries)
    mocker.patch(
        "smm.content.sources.httpx.post",
        side_effect=httpx.TimeoutException("search timed out"),
    )

    topics = discover_topics(settings, db, now="2026-11-29T12:00:00+00:00")

    assert [topic.title for topic in topics] == ["Fresh free AI tool"]
