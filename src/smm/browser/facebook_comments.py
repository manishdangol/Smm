"""Dry-run-aware Facebook comment scan and reply browser flows.

Scanning is read-only apart from expanding a comments thread. Replies open a
reply box and type the approved text, but a dry run returns before looking up
or clicking the submit control. Missing required UI elements raise
``SelectorNotFound`` so the job layer can record an attention item.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin

from smm.browser import selectors as fb_selectors
from smm.browser.facebook_posts import (
    FacebookFlowError,
    browser_timeout_ms,
    prepare_page,
    safe_attribute,
    selector_timeout_ms,
)
from smm.models import AttentionKind, CommentCandidate, CommentStatus, ReplyResult

logger = logging.getLogger(__name__)

_COMMENT_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:comment_id|commentid|comment-id)[=:](\d+)", re.IGNORECASE),
    re.compile(r"/comments?/(\d+)", re.IGNORECASE),
)

__all__ = ["FacebookFlowError", "reply_to_comment", "scan_recent_comments"]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _normalise(text: str) -> str:
    return " ".join(str(text or "").casefold().split())


def _comment_id(permalink: str) -> str:
    for pattern in _COMMENT_ID_PATTERNS:
        match = pattern.search(permalink or "")
        if match:
            return match.group(1)
    return ""


def build_fingerprint(
    *,
    text: str,
    author: str,
    post_url: str,
    permalink: str,
    seen_at: str,
) -> str:
    """Stable dedupe key: comment ID/permalink when available, else content.

    The fallback hashes normalized post + author + text + the UTC day window.
    A day window (rather than a second-level timestamp) keeps a comment that
    lacks a visible timestamp from being replied to twice on later scans.
    """

    comment_id = _comment_id(permalink)
    if comment_id:
        return hashlib.sha256(f"fb-comment:{comment_id}".encode()).hexdigest()
    if permalink:
        return hashlib.sha256(f"fb-permalink:{permalink}".encode()).hexdigest()
    window = (seen_at or _now_iso())[:10]
    raw = "|".join((post_url, author.casefold(), _normalise(text), window))
    return "fb:" + hashlib.sha256(raw.encode()).hexdigest()


def _parse_time(value: str) -> str:
    if not value:
        return ""
    candidate = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat(timespec="seconds")


def all_visible(page: Any, candidates: tuple[str, ...], timeout_ms: int) -> list[Any]:
    """Return every element for the first candidate that becomes visible."""

    attempted: dict[str, str] = {}
    per_candidate = max(50, timeout_ms // max(1, len(candidates)))
    for selector in candidates:
        locator = page.locator(selector)
        try:
            locator.first.wait_for(state="visible", timeout=per_candidate)
        except fb_selectors.wait_errors() as exc:
            attempted[selector] = str(exc)
            continue
        items = list(locator.all())
        if items:
            return items
        attempted[selector] = "matched but no elements were returned"
    detail = "; ".join(f"{selector} ({error})" for selector, error in attempted.items())
    raise fb_selectors.SelectorNotFound(
        "No visible Facebook element matched candidates: " + detail
    )


def _locator_text(locator: Any) -> str:
    try:
        if locator.count() == 0:
            return ""
        return str(locator.inner_text() or "").strip()
    except fb_selectors.wait_errors() as exc:
        logger.debug("Optional comment text unavailable: %s", exc)
        return ""


def _optional_text(root: Any, candidates: tuple[str, ...]) -> str:
    """Read one optional text field; a missing field is not a scan failure."""

    for selector in candidates:
        value = _locator_text(root.locator(selector).first)
        if value:
            return value
    for selector in candidates:
        value = safe_attribute(root.locator(selector).first, "title")
        if value:
            return value
    return ""


def _optional_href(root: Any, candidates: tuple[str, ...]) -> str:
    for selector in candidates:
        href = safe_attribute(root.locator(selector).first, "href")
        if href:
            return href
    return ""


def _optional_items(root: Any, candidates: tuple[str, ...]) -> list[Any]:
    for selector in candidates:
        try:
            items = list(root.locator(selector).all())
        except fb_selectors.wait_errors() as exc:
            logger.debug("No comment items for %s: %s", selector, exc)
            continue
        if items:
            return items
    return []


def _find_comment_item(page: Any, comment: CommentCandidate, timeout_ms: int) -> Any:
    """Locate the comment row to reply to, matching visible text."""

    needle = _normalise(comment.text)
    attempted: dict[str, str] = {}
    for selector in fb_selectors.COMMENT_ITEM_CANDIDATES:
        try:
            items = list(page.locator(selector).all())
        except fb_selectors.wait_errors() as exc:
            logger.debug("Could not list comments for %s: %s", selector, exc)
            attempted[selector] = str(exc)
            continue
        for item in items:
            try:
                item.wait_for(state="visible", timeout=min(300, timeout_ms))
                body = str(item.inner_text() or "")
            except fb_selectors.wait_errors() as exc:
                logger.debug("Could not read a comment row: %s", exc)
                continue
            if needle and needle in _normalise(body):
                return item
        attempted[selector] = "no visible comment matched the text"
    detail = "; ".join(f"{selector} ({reason})" for selector, reason in attempted.items())
    raise fb_selectors.SelectorNotFound(
        f"No visible comment row for fingerprint {comment.fingerprint}: " + detail
    )


def _reply_input(item: Any, timeout_ms: int) -> Any:
    """Open the reply box if needed, then return its visible input."""

    try:
        fb_selectors.first_visible(
            item, fb_selectors.COMMENT_REPLY_OPEN_CANDIDATES, timeout_ms=min(600, timeout_ms)
        ).click()
    except fb_selectors.SelectorNotFound:
        logger.debug("No reply-open control; the reply box may already be visible")
    return fb_selectors.first_visible(
        item, fb_selectors.COMMENT_INPUT_CANDIDATES, timeout_ms=timeout_ms
    )


def _extract_comment(item: Any, *, post_url: str, page_url: str, now: str) -> CommentCandidate | None:
    text = _optional_text(item, fb_selectors.COMMENT_BODY_CANDIDATES)
    if not text:
        text = _locator_text(item)
    if not text:
        return None

    author = _optional_text(item, fb_selectors.COMMENT_AUTHOR_CANDIDATES)
    if author and text.startswith(author):
        text = text[len(author) :].strip(" \t\r\n-:")
    if not text:
        return None

    permalink = _optional_href(item, fb_selectors.COMMENT_PERMALINK_CANDIDATES)
    if permalink.startswith("/"):
        permalink = urljoin(page_url, permalink)
    time_text = _optional_text(item, fb_selectors.COMMENT_TIME_CANDIDATES)
    seen_at = _parse_time(time_text) or now
    fingerprint = build_fingerprint(
        text=text, author=author, post_url=post_url, permalink=permalink, seen_at=seen_at
    )
    return CommentCandidate(
        text=text,
        fingerprint=fingerprint,
        post_url=post_url,
        author=author,
        permalink=permalink,
        lang="en",
        seen_at=seen_at,
    )


def scan_recent_comments(session: Any, settings: Any) -> list[CommentCandidate]:
    """Read visible comments from the newest page posts, deduped by fingerprint."""

    page = prepare_page(session, settings)
    timeout = selector_timeout_ms(settings)
    threads = all_visible(page, fb_selectors.COMMENT_THREAD_CANDIDATES, timeout)
    limit = max(1, int(getattr(settings, "recent_post_scan_count", 10) or 10))
    page_url = str(getattr(page, "url", "") or "")
    now = _now_iso()
    found: list[CommentCandidate] = []
    seen: set[str] = set()
    # A second, metadata-independent key catches the same comment re-rendered
    # without its permalink; duplicate public replies are worse than a rare
    # false merge of two identical comments from one author on one post.
    seen_content: set[str] = set()

    for thread in threads[:limit]:
        try:
            fb_selectors.first_visible(
                thread, fb_selectors.COMMENT_EXPAND_CANDIDATES, timeout_ms=min(600, timeout)
            ).click()
        except fb_selectors.SelectorNotFound:
            # A post with no comments has no expand control; items may already
            # be visible, so this is an optional UI state, not a job failure.
            logger.debug("No comments expand control on a recent post")
        href = _optional_href(thread, fb_selectors.POST_PERMALINK_CANDIDATES)
        post_url = urljoin(page_url, href) if href else page_url
        for item in _optional_items(thread, fb_selectors.COMMENT_ITEM_CANDIDATES):
            candidate = _extract_comment(item, post_url=post_url, page_url=page_url, now=now)
            if candidate is None or not candidate.fingerprint:
                continue
            content_key = "|".join(
                (candidate.post_url, candidate.author.casefold(), _normalise(candidate.text))
            )
            if candidate.fingerprint in seen or content_key in seen_content:
                continue
            seen.add(candidate.fingerprint)
            seen_content.add(content_key)
            found.append(candidate)

    logger.info("Scanned %d recent post(s); found %d comment(s)", min(len(threads), limit), len(found))
    return found


def reply_to_comment(
    session: Any,
    settings: Any,
    comment: CommentCandidate,
    reply_text: str,
) -> ReplyResult:
    """Type an approved reply and submit it only when live mode is enabled."""

    if not comment.text.strip():
        raise ValueError("Comment text must not be empty")
    text = str(reply_text or "").strip()
    if not text:
        raise ValueError("Reply text must not be empty")
    max_chars = int(getattr(settings, "max_reply_chars", 500) or 500)
    if len(text) > max_chars:
        raise ValueError(f"Reply text exceeds {max_chars} characters")

    target = comment.post_url or str(getattr(settings, "facebook_page_url", "") or "")
    page = prepare_page(session, settings, url=target)
    timeout = selector_timeout_ms(settings)
    item = _find_comment_item(page, comment, timeout)
    input_locator = _reply_input(item, timeout)
    try:
        input_locator.fill(text)
    except fb_selectors.wait_errors() as exc:
        raise FacebookFlowError(
            f"Could not type reply: {exc}", attention_kind=AttentionKind.JOB_ERROR
        ) from exc

    if bool(getattr(settings, "dry_run", True)):
        logger.info("Dry run: reply drafted for %s but not submitted", comment.fingerprint)
        return ReplyResult(
            status=CommentStatus.DRY_RUN, details={"fingerprint": comment.fingerprint}
        )

    # Deliberately looked up only in live mode: a dry run must not touch the
    # final submit control at all.
    submit = fb_selectors.first_visible(
        item, fb_selectors.COMMENT_SUBMIT_CANDIDATES, timeout_ms=timeout
    )
    try:
        submit.click()
    except Exception as exc:  # reclassified as JOB_ERROR, never silently ignored
        raise FacebookFlowError(
            f"Reply submit failed: {exc}", attention_kind=AttentionKind.JOB_ERROR
        ) from exc

    try:
        page.wait_for_timeout(browser_timeout_ms(settings) // 10)
    except fb_selectors.wait_errors() as exc:
        logger.debug("Could not settle the page after reply: %s", exc)
    url = str(getattr(page, "url", "") or "") or comment.permalink
    logger.info("Posted a public reply for comment %s", comment.fingerprint or comment.permalink)
    return ReplyResult(
        status=CommentStatus.REPLIED,
        reply_url=url,
        comment_id=_comment_id(comment.permalink) or comment.fingerprint,
    )
