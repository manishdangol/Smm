"""Dry-run-aware Facebook post publishing through the persistent browser.

Only Playwright ``sync_api`` locators are used. A dry run opens the composer
and types the draft so the flow can be verified end to end, but it returns
*before* looking up or clicking the final publish control. Public actions are
never attempted when the page is not in a verified ``READY`` state.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urljoin, urlsplit

from smm.browser.selectors import (
    POST_COMPOSER_CANDIDATES,
    POST_COMPOSER_OPEN_CANDIDATES,
    POST_PERMALINK_CANDIDATES,
    POST_SUBMIT_CANDIDATES,
    SelectorNotFound,
    first_visible,
    wait_errors,
)
from smm.browser.session import PageCheck, PageState, inspect_page_state
from smm.models import AttentionKind, PostDraft, PostStatus, PublishResult

logger = logging.getLogger(__name__)

DEFAULT_BROWSER_TIMEOUT_MS = 15_000
DEFAULT_SELECTOR_TIMEOUT_MS = 1_500
POST_SETTLE_MS = 600

_POST_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"/posts/(\d+)"),
    re.compile(r"[?&](?:story_fbid|fbid)=(\d+)"),
)

__all__ = [
    "FacebookFlowError",
    "best_effort_post_link",
    "post_id_from_url",
    "prepare_page",
    "publish_post",
    "safe_attribute",
    "selector_timeout_ms",
]


class FacebookFlowError(RuntimeError):
    """A flow stopped before a public action for safety or failure reasons.

    ``attention_kind`` is the preferred ``AttentionKind`` for the job layer to
    record; ``page_state`` is set when a page inspection rejected the flow.
    """

    def __init__(
        self,
        message: str,
        *,
        attention_kind: AttentionKind | None = None,
        page_state: PageState | None = None,
    ) -> None:
        super().__init__(message)
        self.attention_kind = attention_kind
        self.page_state = page_state


def _positive_int(value: object, default: int) -> int:
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return default


def browser_timeout_ms(settings: Any) -> int:
    return _positive_int(getattr(settings, "browser_timeout_ms", None), DEFAULT_BROWSER_TIMEOUT_MS)


def selector_timeout_ms(settings: Any) -> int:
    """Bounded selector budget; keep misses quick enough to raise attention."""

    return _positive_int(
        getattr(settings, "facebook_selector_timeout_ms", None), DEFAULT_SELECTOR_TIMEOUT_MS
    )


def _same_page(observed: object, configured: str) -> bool:
    """Compare host and path only, ignoring scheme, query, and trailing slash."""

    def parts(value: object) -> tuple[str, str]:
        split = urlsplit(str(value).strip())
        host = split.netloc.lower().removeprefix("www.")
        return host, split.path.lower().rstrip("/")

    return parts(observed) == parts(configured)


def _same_destination(observed: object, target: str) -> bool:
    """Accept the same page/path or an equivalent permalink for the same post.

    Facebook can rewrite ``/posts/<id>`` into ``/permalink.php?story_fbid=<id>``
    (and back) without changing which post is being acted on. Any other final
    URL is a redirect to a different destination and must fail closed.
    """

    if _same_page(observed, target):
        return True
    observed_id = post_id_from_url(str(observed))
    target_id = post_id_from_url(target)
    return bool(observed_id and observed_id == target_id)


def prepare_page(session: Any, settings: Any, url: str | None = None) -> Any:
    """Navigate to ``url`` (or the configured page) and fail closed.

    Shared with the comment flow so both publish and reply paths use exactly
    the same checkpoint/login/page-missing safety gate. No action is taken on
    the page until ``inspect_page_state`` reports ``READY``. The final URL is
    checked against the navigation target for *every* flow, including replies
    to a post permalink, so a redirect to another READY page cannot slip through.
    """

    page = session.page
    configured = str(getattr(settings, "facebook_page_url", "") or "")
    target = str(url or configured or "")
    if not target:
        raise FacebookFlowError(
            "Facebook page URL is empty; refusing to act",
            attention_kind=AttentionKind.JOB_ERROR,
        )
    try:
        page.goto(target, wait_until="domcontentloaded", timeout=browser_timeout_ms(settings))
    except wait_errors() as exc:
        raise FacebookFlowError(
            f"Facebook navigation failed for {target}: {exc}",
            attention_kind=AttentionKind.JOB_ERROR,
        ) from exc

    check = inspect_page_state(page, settings)
    observed = str(getattr(page, "url", "") or "")
    if check.state is PageState.READY and not _same_destination(observed, target):
        check = PageCheck(
            PageState.UNKNOWN,
            AttentionKind.JOB_ERROR,
            f"unexpected redirect from {target} to {observed}",
        )
    if check.state is not PageState.READY:
        raise FacebookFlowError(
            f"Facebook page not ready ({check.state.value}): {check.reason}",
            attention_kind=check.attention_kind or AttentionKind.JOB_ERROR,
            page_state=check.state,
        )
    return page


def safe_attribute(locator: Any, name: str, default: str = "") -> str:
    """Read an optional DOM attribute without turning a gap into a job error."""

    try:
        value = locator.get_attribute(name)
    except wait_errors() as exc:
        logger.debug("Optional attribute %s unavailable: %s", name, exc)
        return default
    return str(value) if value else default


def post_id_from_url(url: str) -> str:
    """Best-effort extraction of a numeric Facebook post ID from a URL."""

    for pattern in _POST_ID_PATTERNS:
        match = pattern.search(url)
        if match:
            return match.group(1)
    return ""


def best_effort_post_link(page: Any, settings: Any, *, settle: bool = True) -> tuple[str, str]:
    """Return ``(url, post_id)`` after publishing, without failing the publish."""

    url = str(getattr(page, "url", "") or "")
    post_id = post_id_from_url(url)
    if settle:
        try:
            page.wait_for_timeout(POST_SETTLE_MS)
        except wait_errors() as exc:
            logger.debug("Could not settle the page after publish: %s", exc)
    if not post_id:
        try:
            link = first_visible(
                page,
                POST_PERMALINK_CANDIDATES,
                timeout_ms=min(1000, selector_timeout_ms(settings)),
            )
            href = safe_attribute(link, "href")
            if href:
                candidate = urljoin(url, href)
                found = post_id_from_url(candidate)
                if found:
                    return candidate, found
        except SelectorNotFound:
            logger.debug("No post permalink visible after publish")
    return url, post_id


def publish_post(session: Any, settings: Any, draft: PostDraft) -> PublishResult:
    """Prepare a post draft and publish it only when ``settings.dry_run`` is false."""

    if not draft.text.strip():
        raise ValueError("Post draft text must not be empty")

    page = prepare_page(session, settings)
    timeout = selector_timeout_ms(settings)

    first_visible(page, POST_COMPOSER_OPEN_CANDIDATES, timeout_ms=timeout).click()
    composer = first_visible(page, POST_COMPOSER_CANDIDATES, timeout_ms=timeout)
    try:
        composer.fill(draft.text)
    except wait_errors() as exc:
        raise FacebookFlowError(
            f"Could not type post draft: {exc}", attention_kind=AttentionKind.JOB_ERROR
        ) from exc

    if bool(getattr(settings, "dry_run", True)):
        logger.info(
            "Dry run: post draft prepared but not published (content_hash=%s)",
            draft.content_hash,
        )
        return PublishResult(
            status=PostStatus.DRY_RUN,
            details={"content_hash": draft.content_hash, "topic_hash": draft.topic_hash},
        )

    # Deliberately looked up only in live mode: a dry run must not touch the
    # final publish control at all.
    submit = first_visible(page, POST_SUBMIT_CANDIDATES, timeout_ms=timeout)
    try:
        submit.click()
    except Exception as exc:  # reclassified as PUBLISH_FAILED, never silently ignored
        raise FacebookFlowError(
            f"Publish click failed: {exc}", attention_kind=AttentionKind.PUBLISH_FAILED
        ) from exc

    try:
        page.wait_for_timeout(POST_SETTLE_MS)
    except wait_errors() as exc:
        logger.debug("Could not settle the page after publish: %s", exc)

    check = inspect_page_state(page, settings)
    if check.state is not PageState.READY:
        raise FacebookFlowError(
            f"Post-submit page not ready ({check.state.value}): {check.reason}",
            attention_kind=check.attention_kind or AttentionKind.PUBLISH_FAILED,
            page_state=check.state,
        )

    url, post_id = best_effort_post_link(page, settings, settle=False)
    if not post_id:
        raise FacebookFlowError(
            "Published post could not be confirmed (no post ID/permalink found)",
            attention_kind=AttentionKind.PUBLISH_FAILED,
        )

    logger.info("Published Facebook post (post_id=%s, url=%s)", post_id, url)
    return PublishResult(
        status=PostStatus.PUBLISHED,
        post_url=url,
        post_id=post_id,
        details={"content_hash": draft.content_hash, "topic_hash": draft.topic_hash},
    )
