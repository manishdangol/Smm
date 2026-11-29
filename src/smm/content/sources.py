"""AI news and free-tool topic discovery from public sources.

Only public RSS/Atom feeds (and an optionally configured search API) are read.
Article bodies are never fetched: each candidate carries a short, attributable
summary and its source URL so downstream drafting can cite without scraping.
"""

from __future__ import annotations

import calendar
import hashlib
import html
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from logging import getLogger
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import httpx

FEED_TIMEOUT_SECONDS = 15.0

from smm.db import has_recent_post
from smm.models import TopicCandidate

logger = getLogger(__name__)

MAX_TOPIC_AGE_DAYS = 7
MAX_TOPICS_PER_RUN = 10
FEED_ENTRY_LIMIT = 20
SUMMARY_MAX_CHARS = 240

_TRACKING_PARAMS = frozenset({"fbclid", "gclid", "ref", "ref_src", "source"})

AI_TERMS = (
    "ai",
    "artificial intelligence",
    "llm",
    "machine learning",
    "model",
    "gpt",
    "gemini",
    "claude",
    "openai",
    "anthropic",
    "hugging face",
    "stable diffusion",
    "generative",
    "chatbot",
    "copilot",
)
FREE_TERMS = (
    "free",
    "free tier",
    "freemium",
    "open source",
    "open-source",
    "no cost",
    "without subscription",
)
PRACTICAL_TERMS = (
    "how to",
    "guide",
    "tutorial",
    "tips",
    "tool",
    "workflow",
    "prompt",
    "practical",
    "build",
    "automate",
    "use case",
)
PAID_TERMS = ("paid plan", "subscription required", "premium only", "paywall")

SEARCH_QUERY = "free AI tools open source AI news how to"
SEARCH_SOURCE_NAME = "Web search"
SEARCH_RESULT_LIMIT = 8
SEARCH_TIMEOUT_SECONDS = 10.0


@dataclass(slots=True)
class FeedEntry:
    """One normalized item from a public feed or search result."""

    title: str
    url: str = ""
    summary: str = ""
    published_at: datetime | None = None
    source_name: str = ""


def normalize_title(title: object) -> str:
    """Fold case, accents, punctuation, and whitespace for stable comparison."""

    text = unicodedata.normalize("NFKC", str(title or "")).casefold()
    text = re.sub(r"[^\w\s]+", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def topic_hash(title: object) -> str:
    """Stable hash of a normalized title, safe to store for topic dedupe."""

    return hashlib.sha256(normalize_title(title).encode("utf-8")).hexdigest()[:16]


def normalize_url(url: object) -> str:
    """Drop tracking params/fragments so the same link is not posted twice."""

    text = str(url or "").strip()
    if not text:
        return ""
    parts = urlsplit(text)
    if not parts.scheme or not parts.netloc:
        return text.split("#", 1)[0].rstrip("/")
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_PARAMS
    ]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit(
        (parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query), "")
    )


def clean_summary(text: object, limit: int = SUMMARY_MAX_CHARS) -> str:
    """Flatten feed HTML into a short, plain-text attribution-friendly blurb."""

    raw = html.unescape(re.sub(r"<[^>]+>", " ", str(text or "")))
    cleaned = " ".join(raw.split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(limit - 1, 0)].rstrip() + "…"


def _as_utc(value: object) -> datetime | None:
    """Parse ISO-8601, RFC-2822, or datetime values into UTC."""

    if isinstance(value, datetime):
        parsed = value
    elif value is None or not str(value).strip():
        return None
    else:
        text = str(value).strip()
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            try:
                parsed = parsedate_to_datetime(text)
            except (TypeError, ValueError, IndexError):
                return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _entry_datetime(item: object) -> datetime | None:
    """Prefer feedparser's UTC ``struct_time`` fields over raw date strings."""

    for key in ("published_parsed", "updated_parsed"):
        struct_time = item.get(key)  # type: ignore[attr-defined]
        if struct_time is not None:
            try:
                return datetime.fromtimestamp(calendar.timegm(struct_time), UTC)
            except (TypeError, ValueError, OverflowError):
                pass
    return _as_utc(item.get("published") or item.get("updated"))  # type: ignore[attr-defined]


def fetch_feed_entries(feed_url: str, *, timeout: float = FEED_TIMEOUT_SECONDS) -> list[FeedEntry]:
    """Read one public RSS/Atom feed; never fetch the linked article bodies."""

    try:
        response = httpx.get(
            str(feed_url),
            timeout=timeout,
            follow_redirects=True,
            headers={"Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml"},
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("Topic feed fetch failed (%s): %s", feed_url, exc)
        return []

    parsed = feedparser.parse(response.content)
    source_name = str(parsed.feed.get("title", "")).strip() or str(feed_url)
    entries: list[FeedEntry] = []
    for item in parsed.entries[:FEED_ENTRY_LIMIT]:
        title = " ".join(str(item.get("title", "")).split())
        if not title:
            continue
        entries.append(
            FeedEntry(
                title=title,
                url=normalize_url(item.get("link", "")),
                summary=clean_summary(item.get("summary") or item.get("description", "")),
                published_at=_entry_datetime(item),
                source_name=source_name,
            )
        )
    return entries


def _hits(text: str, terms: tuple[str, ...]) -> int:
    return sum(
        1
        for term in terms
        if re.search(rf"(?<!\w){re.escape(normalize_title(term))}(?!\w)", text)
    )


def _relevance_score(entry: FeedEntry) -> tuple[int, bool]:
    """Score practical/free-tool relevance; flag whether the item is about AI."""

    text = normalize_title(f"{entry.title} {entry.summary}")
    ai = _hits(text, AI_TERMS)
    free = _hits(text, FREE_TERMS)
    practical = _hits(text, PRACTICAL_TERMS)
    paid = _hits(text, PAID_TERMS)
    score = 2 * min(ai, 2) + 3 * min(free, 2) + 2 * min(practical, 2) - 2 * paid
    return score, ai > 0


def fetch_search_entries(settings) -> list[FeedEntry]:
    """Query an optional public search API; never log or store the API key."""

    if not settings.search_api_key or not settings.search_api_url:
        return []
    try:
        response = httpx.post(
            str(settings.search_api_url),
            headers={
                "Authorization": f"Bearer {settings.search_api_key}",
                "Accept": "application/json",
            },
            json={"query": SEARCH_QUERY, "num": SEARCH_RESULT_LIMIT},
            timeout=SEARCH_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        payload = response.json()
    except (httpx.HTTPError, ValueError, TypeError) as exc:  # search is optional
        logger.warning("Web search failed (%s): %s", settings.search_api_url, exc)
        return []

    if isinstance(payload, dict):
        results = payload.get("results", payload.get("items", []))
    else:
        results = payload
    if not isinstance(results, list):
        return []

    entries: list[FeedEntry] = []
    for item in results[:SEARCH_RESULT_LIMIT]:
        if not isinstance(item, dict):
            continue
        title = " ".join(str(item.get("title", "")).split())
        if not title:
            continue
        entries.append(
            FeedEntry(
                title=title,
                url=normalize_url(item.get("url") or item.get("link", "")),
                summary=clean_summary(
                    item.get("snippet") or item.get("description") or item.get("summary", "")
                ),
                published_at=_as_utc(
                    item.get("published") or item.get("date") or item.get("published_at")
                ),
                source_name=SEARCH_SOURCE_NAME,
            )
        )
    return entries


def discover_topics(settings, db, now: object | None = None) -> list[TopicCandidate]:
    """Collect fresh, relevant, non-duplicate topics from configured sources."""

    reference = _as_utc(now) or datetime.now(UTC)
    cutoff = reference - timedelta(days=MAX_TOPIC_AGE_DAYS)

    entries: list[FeedEntry] = []
    for feed_url in settings.news_feeds or ():
        try:
            entries.extend(fetch_feed_entries(str(feed_url)))
        except (OSError, ValueError, TypeError, UnicodeError) as exc:
            logger.warning("Topic feed failed (%s): %s", feed_url, exc)
    entries.extend(fetch_search_entries(settings))

    ranked: list[tuple[int, str, TopicCandidate]] = []
    seen_hashes: set[str] = set()
    seen_urls: set[str] = set()
    for entry in entries:
        published = _as_utc(entry.published_at)
        if published is None or published < cutoff:
            continue
        if published > reference + timedelta(days=1):
            continue
        title = " ".join(str(entry.title or "").split())
        if not title:
            continue
        url = normalize_url(entry.url)
        if url and url in seen_urls:
            continue
        digest = topic_hash(title)
        if digest in seen_hashes:
            continue
        if has_recent_post(
            db, digest, days=settings.topic_dedupe_days, now=reference.isoformat()
        ):
            continue

        score, is_ai = _relevance_score(entry)
        if not is_ai or score <= 0:
            continue

        seen_hashes.add(digest)
        if url:
            seen_urls.add(url)
        published_iso = published.isoformat(timespec="seconds")
        ranked.append(
            (
                score,
                published_iso,
                TopicCandidate(
                    title=title,
                    summary=clean_summary(entry.summary),
                    source_url=url,
                    source_name=str(entry.source_name or ""),
                    published_at=published_iso,
                    topic_hash=digest,
                ),
            )
        )

    ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [candidate for _, _, candidate in ranked[:MAX_TOPICS_PER_RUN]]
