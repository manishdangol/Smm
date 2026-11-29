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
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urljoin, urlsplit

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

    The fallback hashes normalized post + author + text. The day window is
    intentionally omitted: if Facebook exposes neither permalink nor timestamp,
    the same comment scanned across midnight must still map to the same
    fingerprint to avoid duplicate public replies. The small tradeoff is that
    identical same-author comments on the same post may be deduped together.
    """

    comment_id = _comment_id(permalink)
    if comment_id:
        return hashlib.sha256(f"fb-comment:{comment_id}".encode()).hexdigest()
    if permalink:
        return hashlib.sha256(f"fb-permalink:{permalink}".encode()).hexdigest()
    raw = "|".join((post_url, author.casefold(), _normalise(text)))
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


def all_visible(root: Any, candidates: tuple[str, ...], timeout_ms: int) -> list[Any]:
    """Wait for and return every element of the first visible candidate.

    Comments are injected asynchronously, so a bare ``locator.all()`` right
    after navigation/expand can report zero rows even when they exist. Probing
    in rounds mirrors ``first_visible``: every candidate gets a bounded wait,
    and a later DOM update still gets another chance within the deadline.
    """

    candidate_list = tuple(candidates)
    if not candidate_list:
        raise fb_selectors.SelectorNotFound("No selector candidates were provided")
    deadline = time.monotonic() + max(0, timeout_ms) / 1000
    floor_probe_ms = min(100, fb_selectors.MAX_SELECTOR_PROBE_MS)
    attempted: dict[str, str] = {}
    first_round = True
    while True:
        for selector in candidate_list:
            remaining_ms = int(max(0.0, deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0 and not first_round:
                continue
            if remaining_ms <= 0:
                probe_ms = floor_probe_ms
            elif first_round:
                probe_ms = min(
                    fb_selectors.MAX_SELECTOR_PROBE_MS, max(remaining_ms, floor_probe_ms)
                )
            else:
                probe_ms = min(fb_selectors.MAX_SELECTOR_PROBE_MS, remaining_ms)
            locator = root.locator(selector)
            try:
                locator.first.wait_for(state="visible", timeout=probe_ms)
            except fb_selectors.wait_errors() as exc:
                attempted[selector] = str(exc)
                continue
            items = list(locator.all())
            if items:
                return items
            attempted[selector] = "matched but no elements were returned"
        first_round = False
        if time.monotonic() >= deadline:
            break
    detail = "; ".join(f"{selector} ({error})" for selector, error in attempted.items())
    raise fb_selectors.SelectorNotFound(
        "No visible Facebook element matched candidates: " + detail
    )


def _normalise_permalink(value: str) -> str:
    """Compare permalinks by host/path/query, ignoring scheme and www."""

    raw = str(value or "").strip()
    if not raw:
        return ""
    split = urlsplit(raw)
    host = split.netloc.lower().removeprefix("www.")
    return f"{host}{split.path.lower().rstrip('/')}?{split.query.lower()}"


def _has_empty_comments_indicator(thread: Any, timeout_ms: int) -> bool:
    """Only an explicit 'no comments' UI state justifies an empty thread."""

    try:
        fb_selectors.first_visible(
            thread,
            fb_selectors.COMMENT_EMPTY_CANDIDATES,
            timeout_ms=max(50, min(timeout_ms, 300)),
        )
    except fb_selectors.SelectorNotFound:
        return False
    return True


def _author_and_text(item: Any) -> tuple[str, str]:
    """Extract author and body, stripping an author prefix only when verified."""

    text = _optional_text(item, fb_selectors.COMMENT_BODY_CANDIDATES)
    if not text:
        text = _locator_text(item)
    verified = _optional_text(item, fb_selectors.COMMENT_AUTHOR_VERIFIED_CANDIDATES)
    author = verified or _optional_text(item, fb_selectors.COMMENT_AUTHOR_CANDIDATES)
    if verified and text.startswith(verified):
        text = text[len(verified) :].strip(" \t\r\n-:")
    return author, text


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


def _find_comment_item(
    page: Any, comment: CommentCandidate, timeout_ms: int, *, page_url: str = ""
) -> Any:
    """Uniquely locate a comment row using text plus author/permalink checks.

    Matching on body text alone is unsafe: two people can write the same short
    comment on one post. Any ambiguity raises ``SelectorNotFound`` rather than
    replying publicly to the wrong person.
    """

    needle = _normalise(comment.text)
    wanted_author = _normalise(comment.author)
    wanted_permalink = _normalise_permalink(comment.permalink)
    items = all_visible(page, fb_selectors.COMMENT_ITEM_CANDIDATES, timeout_ms)
    matches: list[Any] = []
    for item in items:
        try:
            body = str(item.inner_text() or "")
        except fb_selectors.wait_errors() as exc:
            logger.debug("Could not read a comment row: %s", exc)
            continue
        row_author, row_text = _author_and_text(item)
        if not needle or needle not in _normalise(row_text or body):
            continue
        observed_author = _normalise(row_author)
        if wanted_author and observed_author and wanted_author != observed_author:
            continue
        href = _optional_href(item, fb_selectors.COMMENT_PERMALINK_CANDIDATES)
        if href.startswith("/"):
            href = urljoin(page_url, href)
        observed_permalink = _normalise_permalink(href)
        if wanted_permalink and observed_permalink and wanted_permalink != observed_permalink:
            continue
        matches.append(item)

    if len(matches) == 1:
        return matches[0]
    detail = (
        f"{len(matches)} visible rows matched text/author/permalink"
        if matches
        else "no visible row matched text/author/permalink"
    )
    raise fb_selectors.SelectorNotFound(
        f"Could not uniquely locate comment {comment.fingerprint}: {detail}"
    )


def _reply_visible(page: Any, comment: CommentCandidate, reply_text: str, timeout_ms: int) -> bool:
    """Best-effort confirmation that the submitted reply is visible on the page."""

    needle = _normalise(reply_text)
    if not needle:
        return False
    try:
        items = all_visible(
            page,
            fb_selectors.COMMENT_ITEM_CANDIDATES,
            timeout_ms=max(300, min(timeout_ms, 2_000)),
        )
    except fb_selectors.SelectorNotFound:
        return False
    comment_text = _normalise(comment.text)
    comment_author = _normalise(comment.author)
    for item in items:
        try:
            text = _normalise(str(item.inner_text() or ""))
        except fb_selectors.wait_errors():
            continue
        if needle not in text:
            continue
        if comment_text and comment_text in text and comment_author and comment_author in text:
            # This is likely the original comment row, not the reply.
            continue
        return True
    return False


def _reply_input(item: Any, timeout_ms: int) -> Any:
    """Open the reply box if needed, then return its visible input."""

    try:
        fb_selectors.first_visible(
            item, fb_selectors.COMMENT_REPLY_OPEN_CANDIDATES, timeout_ms=min(600, timeout_ms)
        ).click()
    except fb_selectors.SelectorNotFound:
        logger.debug("No reply-open control; the reply box may already be visible")
    except fb_selectors.wait_errors() as exc:
        raise FacebookFlowError(
            f"Could not open the reply box: {exc}", attention_kind=AttentionKind.JOB_ERROR
        ) from exc
    return fb_selectors.first_visible(
        item, fb_selectors.COMMENT_INPUT_CANDIDATES, timeout_ms=timeout_ms
    )


def _extract_comment(item: Any, *, post_url: str, page_url: str, now: str) -> CommentCandidate | None:
    author, text = _author_and_text(item)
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
        expand_missing = False
        try:
            fb_selectors.first_visible(
                thread, fb_selectors.COMMENT_EXPAND_CANDIDATES, timeout_ms=min(600, timeout)
            ).click()
        except fb_selectors.SelectorNotFound as exc:
            expand_missing = True
            logger.debug("No comments expand control: %s", exc)
        except fb_selectors.wait_errors() as exc:
            raise FacebookFlowError(
                f"Could not expand comments: {exc}", attention_kind=AttentionKind.JOB_ERROR
            ) from exc

        href = _optional_href(thread, fb_selectors.POST_PERMALINK_CANDIDATES)
        post_url = urljoin(page_url, href) if href else page_url
        try:
            items = all_visible(thread, fb_selectors.COMMENT_ITEM_CANDIDATES, timeout)
        except fb_selectors.SelectorNotFound as exc:
            if _has_empty_comments_indicator(thread, timeout):
                logger.debug("Explicit empty comments state: %s", exc)
                continue
            if expand_missing:
                raise fb_selectors.SelectorNotFound(
                    "Comments expand control missing and no comment rows visible: " + str(exc)
                ) from exc
            raise
        if expand_missing:
            logger.debug("Comment rows were already visible without an expand control")

        for item in items:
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
    page_url = str(getattr(page, "url", "") or "")
    item = _find_comment_item(page, comment, timeout, page_url=page_url)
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

    from smm.browser.session import PageState, inspect_page_state

    check = inspect_page_state(page, settings)
    if check.state is not PageState.READY:
        raise FacebookFlowError(
            f"Reply-submit page not ready ({check.state.value}): {check.reason}",
            attention_kind=check.attention_kind or AttentionKind.JOB_ERROR,
            page_state=check.state,
        )

    if not _reply_visible(page, comment, text, timeout):
        raise FacebookFlowError(
            "Reply could not be confirmed after submit",
            attention_kind=AttentionKind.JOB_ERROR,
        )

    url = str(getattr(page, "url", "") or "") or comment.permalink
    logger.info("Posted a public reply for comment %s", comment.fingerprint or comment.permalink)
    return ReplyResult(
        status=CommentStatus.REPLIED,
        reply_url=url,
        comment_id=_comment_id(comment.permalink) or comment.fingerprint,
    )
