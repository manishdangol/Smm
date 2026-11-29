"""Playwright persistent browser session and Facebook safety checks.

Scheduled CLI jobs use the synchronous Playwright API. This module owns browser
startup/shutdown and read-only safety inspection; it never bypasses a login,
checkpoint, 2FA, or CAPTCHA challenge, and it never publishes or replies.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from smm.browser.selectors import (
    ADMIN_TEXT_CUES,
    CAPTCHA_CHALLENGE_CONTEXT_CUES,
    CAPTCHA_TEXT_CUES,
    CAPTCHA_WIDGET_CUES,
    CHECKPOINT_TEXT_CUES,
    CHECKPOINT_URL_CUES,
    LOGIN_TEXT_CUES,
    LOGIN_URL_CUES,
    PAGE_MISSING_TEXT_CUES,
    PAGE_MISSING_URL_CUES,
    SESSION_EXPIRED_CUES,
    SelectorNotFound,
    wait_errors,
)
from smm.models import AttentionKind

logger = logging.getLogger(__name__)

DEFAULT_VIEWPORT = {"width": 1366, "height": 768}
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_TIMEOUT_MS = 15_000

__all__ = [
    "BrowserSession",
    "BrowserSessionError",
    "PageCheck",
    "PageState",
    "SelectorNotFound",
    "attention_kind_for_check",
    "attention_kind_for_state",
    "detect_page_state",
    "ensure_logged_in_and_page_access",
    "inspect_page_state",
    "launch_browser",
]


class BrowserSessionError(RuntimeError):
    """Browser startup/shutdown failed with a clear, actionable message."""


class PageState(str, Enum):
    """Result of a read-only Facebook page/session inspection."""

    READY = "ready"
    LOGIN_REQUIRED = "login_required"
    CHECKPOINT = "checkpoint"
    PAGE_MISSING = "page_missing"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class PageCheck:
    """Detailed page state plus the attention kind a job should report."""

    state: PageState
    attention_kind: AttentionKind | None = None
    reason: str = ""


@dataclass(slots=True)
class BrowserSession:
    """An open Playwright persistent context and its primary page."""

    context: Any
    page: Any
    playwright: Any = None
    settings: Any = None
    _closed: bool = field(default=False, repr=False)

    def close(self) -> None:
        """Close the context and stop Playwright. Safe to call twice."""

        if self._closed:
            return
        self._closed = True
        try:
            self.context.close()
        except Exception:
            logger.warning("Could not close Facebook browser context", exc_info=True)
        if self.playwright is not None:
            try:
                self.playwright.stop()
            except Exception:
                logger.warning("Could not stop Playwright driver", exc_info=True)


def _timeout_ms(settings: Any) -> int:
    """Read the configured browser timeout (older Settings objects default)."""

    value = getattr(settings, "browser_timeout_ms", DEFAULT_TIMEOUT_MS)
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_MS


def _page_content(page: Any) -> str | None:
    """Read page HTML, or return ``None`` when inspection cannot be trusted."""

    try:
        return str(page.content() or "")
    except wait_errors() as exc:
        logger.warning("Could not read Facebook page content: %s", exc)
        return None


def _url_path(url: object) -> str:
    return urlsplit(str(url)).path.lower()


def _has_text_cue(content: str, cues: tuple[str, ...]) -> bool:
    """Match cues on word boundaries so posts about 'checkpointing' do not stop."""

    return any(re.search(r"\b" + re.escape(cue) + r"\b", content) for cue in cues)


def _has_captcha_cue(content: str) -> bool:
    """Fail closed on CAPTCHA while avoiding false positives in normal content.

    Explicit challenge phrases and known widget markers always trigger. A bare
    ``captcha`` token is treated as a challenge when it appears with challenge
    context or when the page text is sparse/interstitial-like (the reported
    "captcha only" case). Normal article text mentioning CAPTCHA research stays
    READY because it is long and lacks challenge context.
    """

    if _has_text_cue(content, CAPTCHA_TEXT_CUES):
        return True
    if any(cue in content for cue in CAPTCHA_WIDGET_CUES):
        return True
    if not re.search(r"\bcaptcha\b", content):
        return False
    if any(
        re.search(r"\b" + re.escape(cue) + r"\b", content)
        for cue in CAPTCHA_CHALLENGE_CONTEXT_CUES
    ):
        return True
    compact = " ".join(content.split())
    word_count = len(re.findall(r"\b\w+\b", compact))
    # A real interstitial can render only the word "captcha"; keep this narrow
    # so ordinary content mentioning CAPTCHA does not become a false stop.
    return word_count <= 3


def _same_page(observed: object, configured: str) -> bool:
    """Compare host and path only, ignoring scheme, query, and trailing slash."""

    def parts(value: object) -> tuple[str, str]:
        split = urlsplit(str(value).strip())
        host = split.netloc.lower().removeprefix("www.")
        return host, split.path.lower().rstrip("/")

    return parts(observed) == parts(configured)


def inspect_page_state(page: Any, settings: Any = None) -> PageCheck:
    """Classify the current page from URL/content cues without any interaction.

    Checkpoint and CAPTCHA cues are checked first because a checkpoint URL can
    also contain login-related substrings. CAPTCHA has no separate ``PageState``
    value, so it is reported as ``CHECKPOINT`` with ``AttentionKind.CAPTCHA``.
    A failed content read is never reported as ``READY``; only an explicit
    checkpoint URL cue is allowed to win over that failure.
    """

    url = str(getattr(page, "url", "") or "")
    url_lower = url.lower()
    path = _url_path(url)

    if any(cue in path for cue in CHECKPOINT_URL_CUES):
        return PageCheck(PageState.CHECKPOINT, AttentionKind.CHECKPOINT, "checkpoint URL")

    content = _page_content(page)
    if content is None:
        return PageCheck(PageState.UNKNOWN, AttentionKind.JOB_ERROR, "page content unreadable")
    content = content.lower()

    if _has_captcha_cue(content):
        return PageCheck(PageState.CHECKPOINT, AttentionKind.CAPTCHA, "CAPTCHA challenge")
    if _has_text_cue(content, CHECKPOINT_TEXT_CUES):
        return PageCheck(PageState.CHECKPOINT, AttentionKind.CHECKPOINT, "checkpoint challenge")
    if any(cue in url_lower for cue in SESSION_EXPIRED_CUES) or _has_text_cue(
        content, SESSION_EXPIRED_CUES
    ):
        return PageCheck(PageState.LOGIN_REQUIRED, AttentionKind.SESSION_EXPIRED, "session expired")
    if any(cue in path for cue in LOGIN_URL_CUES):
        return PageCheck(PageState.LOGIN_REQUIRED, AttentionKind.LOGIN_REQUIRED, "login URL")
    if _has_text_cue(content, LOGIN_TEXT_CUES):
        return PageCheck(PageState.LOGIN_REQUIRED, AttentionKind.LOGIN_REQUIRED, "login screen")
    if any(cue in path for cue in PAGE_MISSING_URL_CUES) or _has_text_cue(
        content, PAGE_MISSING_TEXT_CUES
    ):
        return PageCheck(PageState.PAGE_MISSING, AttentionKind.PAGE_MISSING, "page unavailable")
    if _has_text_cue(content, ADMIN_TEXT_CUES):
        return PageCheck(PageState.UNKNOWN, AttentionKind.ADMIN_REQUIRED, "admin access issue")

    return PageCheck(PageState.READY, None, "")


def detect_page_state(page: Any, settings: Any = None) -> PageState:
    """Return the coarse page state used by job orchestration."""

    return inspect_page_state(page, settings).state


def attention_kind_for_check(check: PageCheck) -> AttentionKind | None:
    """Preferred attention mapping; keeps CAPTCHA/admin/session-expiry detail.

    Jobs should report ``inspect_page_state(...)`` via this helper rather than
    relying on the coarse ``PageState`` mapping below, which cannot distinguish
    those cases.
    """

    return check.attention_kind


def attention_kind_for_state(state: PageState) -> AttentionKind | None:
    """Coarse fallback mapping for callers that only have a ``PageState``.

    Prefer ``attention_kind_for_check`` when the detailed ``PageCheck`` is
    available: CAPTCHA and admin issues otherwise collapse into broader kinds.
    """

    mapping = {
        PageState.READY: None,
        PageState.LOGIN_REQUIRED: AttentionKind.LOGIN_REQUIRED,
        PageState.CHECKPOINT: AttentionKind.CHECKPOINT,
        PageState.PAGE_MISSING: AttentionKind.PAGE_MISSING,
        PageState.UNKNOWN: AttentionKind.JOB_ERROR,
    }
    return mapping[PageState(state)]


def launch_browser(settings: Any) -> BrowserSession:
    """Launch a persistent Chromium context from the configured local profile.

    The profile is owned by the operator: first-run login/page creation is done
    manually in a headed browser. No credentials are handled here.
    """

    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - depends on local install
        raise BrowserSessionError(
            "Playwright is not installed; run '.venv\\Scripts\\python -m pip install -e .'"
        ) from exc

    profile = Path(getattr(settings, "browser_profile_dir", "data/browser-profile"))
    timeout_ms = _timeout_ms(settings)
    slow_mo_ms = int(getattr(settings, "browser_slow_mo_ms", 0) or 0)
    headless = bool(getattr(settings, "browser_headless", True))

    try:
        profile.mkdir(parents=True, exist_ok=True)
        playwright = sync_playwright().start()
    except Exception as exc:
        raise BrowserSessionError(f"Could not start Playwright: {exc}") from exc

    try:
        context = playwright.chromium.launch_persistent_context(
            user_data_dir=str(profile),
            headless=headless,
            viewport=dict(DEFAULT_VIEWPORT),
            user_agent=DEFAULT_USER_AGENT,
            slow_mo=slow_mo_ms,
            timeout=timeout_ms,
        )
        page = context.pages[0] if context.pages else context.new_page()
        page.set_default_timeout(timeout_ms)
        page.set_default_navigation_timeout(timeout_ms)
    except Exception as exc:
        try:
            playwright.stop()
        except Exception:
            logger.debug("Playwright stop failed after launch error", exc_info=True)
        raise BrowserSessionError(
            f"Could not launch persistent browser profile at {profile}: {exc}"
        ) from exc

    logger.info("Browser ready (profile=%s, headless=%s)", profile, headless)
    return BrowserSession(
        context=context,
        page=page,
        playwright=playwright,
        settings=settings,
    )


def ensure_logged_in_and_page_access(session: Any, settings: Any) -> PageState:
    """Navigate to the configured page and return its safety state.

    Only read-only navigation is performed: no login form filling, no challenge
    solving, and no publishing. Callers must treat any non-``READY`` result as a
    stop signal and escalate via ``smm.notify.notify_attention``.
    """

    page = session.page
    url = str(getattr(settings, "facebook_page_url", "") or "")
    if not url:
        logger.warning("Facebook page URL is empty; cannot verify access")
        return PageState.UNKNOWN

    try:
        page.goto(url, wait_until="domcontentloaded", timeout=_timeout_ms(settings))
    except wait_errors() as exc:
        logger.warning("Facebook navigation failed for %s: %s", url, exc)
        return PageState.UNKNOWN

    check = inspect_page_state(page, settings)
    observed_url = str(getattr(page, "url", "") or "")
    if check.state is PageState.READY and not _same_page(observed_url, url):
        logger.warning(
            "Facebook navigation landed on a different page: expected=%s observed=%s",
            url,
            observed_url,
        )
        check = PageCheck(
            PageState.UNKNOWN,
            AttentionKind.JOB_ERROR,
            "off-page redirect to " + observed_url,
        )
    if check.state is PageState.READY:
        logger.info("Facebook page is ready: %s", url)
    else:
        logger.warning(
            "Facebook page check stopped for %s: state=%s reason=%s",
            url,
            check.state.value,
            check.reason,
        )
    return check.state
