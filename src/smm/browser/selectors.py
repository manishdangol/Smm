"""Centralized Facebook UI selectors and safety-page cues.

Facebook changes DOM details often. Keep every candidate selector and text cue
in this module so UI drift is fixed in one place instead of across job flows.
``first_visible`` tries candidates in order and fails with ``SelectorNotFound``
rather than guessing or clicking an unverified element.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

DEFAULT_SELECTOR_TIMEOUT_MS = 5_000
MAX_SELECTOR_PROBE_MS = 1_500

# Composer entry points and controls. Keep publish/submit buttons separate from
# text inputs so dry-run flows can stop before the final public action.
POST_COMPOSER_OPEN_CANDIDATES: tuple[str, ...] = (
    '[aria-label="Create a post"]',
    '[data-testid="composer_clickable"]',
    'button:has-text("Write something")',
    'role=button[name="Create a post"]',
)

POST_COMPOSER_CANDIDATES: tuple[str, ...] = (
    '[role="textbox"][aria-label*="Write something"]',
    '[role="textbox"][aria-label*="What\'s on your mind"]',
    'div[aria-label*="Write something"][contenteditable="true"]',
    'div[aria-label*="What\'s on your mind"][contenteditable="true"]',
    'textarea[placeholder*="Write something"]',
    '[data-testid="post_composer"] [contenteditable="true"]',
    'role=textbox[name*="Write something"]',
)

POST_SUBMIT_CANDIDATES: tuple[str, ...] = (
    '[data-testid="post-composer-submit"]',
    '[aria-label="Post"][role="button"]',
    'button[aria-label="Post"]',
    'button[type="submit"]',
    'role=button[name="Post"]',
)

COMMENT_THREAD_CANDIDATES: tuple[str, ...] = (
    '[data-testid="post_story"]',
    '[data-testid="post"]',
    '[role="article"]',
    '.userContentWrapper',
)

COMMENT_EXPAND_CANDIDATES: tuple[str, ...] = (
    '[data-testid="comments_button"]',
    'button:has-text("View comments")',
    'button:has-text("View all comments")',
    'button:has-text("Comments")',
)

COMMENT_ITEM_CANDIDATES: tuple[str, ...] = (
    '[data-testid="comment"]',
    '[role="article"] [data-testid="comment"]',
    '.comment',
)

# Explicit zero-comment states. Only these justify treating a post as empty;
# a missing expand control alone is UI drift and must raise SelectorNotFound.
COMMENT_EMPTY_CANDIDATES: tuple[str, ...] = (
    '[data-testid="no_comments"]',
    '[data-testid="comment_empty"]',
    'text=No comments yet',
    'text=Be the first to comment',
    'text=No comments to show',
)

COMMENT_INPUT_CANDIDATES: tuple[str, ...] = (
    '[aria-label="Write a comment"]',
    '[placeholder*="Write a comment"]',
    'div[contenteditable="true"][aria-label*="comment"]',
    '[data-testid="comment_composer"] [contenteditable="true"]',
    'role=textbox[name="Write a comment"]',
)

COMMENT_SUBMIT_CANDIDATES: tuple[str, ...] = (
    '[data-testid="comment-composer-submit"]',
    '[aria-label="Post"][data-testid*="comment"]',
    'button[aria-label="Send"]',
    'role=button[name="Post"]',
)

# Reply-open control sits inside a single comment item. It is separate from
# COMMENT_SUBMIT_CANDIDATES so a dry run can type a reply without submitting.
COMMENT_REPLY_OPEN_CANDIDATES: tuple[str, ...] = (
    '[data-testid="comment_reply_button"]',
    '[aria-label="Reply"]',
    'button:has-text("Reply")',
    'a:has-text("Reply")',
    'role=button[name="Reply"]',
)

# The complete set of controls that can publish a post or submit a public
# reply. Centralizing the union means a dry-run verifier has one authoritative
# boundary: adding a new submit candidate cannot silently escape verification.
# Dry-run code must never look up (let alone click) any selector in this set.
PUBLIC_ACTION_SELECTORS: frozenset[str] = frozenset(
    (*POST_SUBMIT_CANDIDATES, *COMMENT_SUBMIT_CANDIDATES)
)

# Best-effort metadata candidates. A miss here does not block a scan (Facebook
# does not expose author/time/permalink for every comment), so these are read
# defensively rather than through ``first_visible``.
COMMENT_AUTHOR_VERIFIED_CANDIDATES: tuple[str, ...] = (
    '[data-testid="comment_author"]',
    '[data-testid="comment_author_name"]',
    '.author-name',
)
COMMENT_AUTHOR_CANDIDATES: tuple[str, ...] = COMMENT_AUTHOR_VERIFIED_CANDIDATES + (
    'a[role="link"]',
)
COMMENT_BODY_CANDIDATES: tuple[str, ...] = (
    '[data-testid="comment_body"]',
    '.comment-text',
    '[data-testid="comment_content"]',
)
COMMENT_TIME_CANDIDATES: tuple[str, ...] = (
    '[data-testid="comment_time"]',
    'abbr',
    'time',
)
COMMENT_PERMALINK_CANDIDATES: tuple[str, ...] = (
    'a[href*="comment_id="]',
    'a[href*="/comments/"]',
    'a[href*="story.php"]',
)
POST_PERMALINK_CANDIDATES: tuple[str, ...] = (
    'a[href*="/posts/"]',
    'a[href*="/permalink.php"]',
    'a[href*="story.php"]',
)

# URL path cues. Matched against the path only, so a page name containing
# "login" cannot be mistaken for the Facebook login screen.
LOGIN_URL_CUES: tuple[str, ...] = (
    "/login",
    "/login.php",
    "/signin",
    "/sso",
)

CHECKPOINT_URL_CUES: tuple[str, ...] = (
    "/checkpoint",
    "/challenge",
    "/twofactor",
)

PAGE_MISSING_URL_CUES: tuple[str, ...] = ("/404",)

CHECKPOINT_TEXT_CUES: tuple[str, ...] = (
    # Bare "checkpoint" is an ML term too; require challenge context here.
    # Facebook checkpoint URLs are caught by CHECKPOINT_URL_CUES instead.
    "checkpoint challenge",
    "checkpoint verification",
    "security checkpoint",
    "confirm your identity",
    "security check",
    "security code",
    "verify your account",
    "unusual activity",
    "two-factor authentication",
    "two step verification",
    "authentication code",
    "approve your login",
    "account has been temporarily locked",
)

CAPTCHA_TEXT_CUES: tuple[str, ...] = (
    "captcha challenge",
    "captcha verification",
    "captcha test",
    "complete the captcha",
    "enter the captcha",
    "solve the captcha",
    "are you a robot",
    "verify you are human",
    "type the characters you see",
    "select all images",
)

# Bare "captcha" is common in normal AI/news content, but a real CAPTCHA
# interstitial that only shows the word "captcha" must still fail closed. These
# infrastructure markers distinguish challenge widgets/pages from ordinary text.
CAPTCHA_WIDGET_CUES: tuple[str, ...] = (
    "recaptcha",
    "hcaptcha",
    "g-recaptcha",
    "funcaptcha",
    "arkose",
    "captcha-delivery",
    "captcha_challenge",
    "cf-turnstile",
)

# Extra context words that, alongside a bare "captcha" token, indicate a
# challenge rather than an article mentioning CAPTCHA research.
CAPTCHA_CHALLENGE_CONTEXT_CUES: tuple[str, ...] = (
    "verify",
    "continue",
    "human",
    "robot",
    "challenge",
    "security check",
    "please",
    "required",
    "confirm",
    "blocked",
    "suspicious",
)

LOGIN_TEXT_CUES: tuple[str, ...] = (
    "log in to facebook",
    "enter your password",
    "email or phone number",
    "forgot password",
    "forgotten password",
    "create new account",
)

PAGE_MISSING_TEXT_CUES: tuple[str, ...] = (
    "page not found",
    "this page isn't available",
    "this page is not available",
    "this page isn’t available",
    "this content isn't available",
    "this content isn’t available",
    "couldn't find this page",
    "couldn’t find this page",
    "doesn't exist",
    "no longer available",
)

ADMIN_TEXT_CUES: tuple[str, ...] = (
    "only admins",
    "must be an admin",
    "admin access required",
    "request admin access",
    "you don't have permission to manage",
    "you don’t have permission to manage",
)

SESSION_EXPIRED_CUES: tuple[str, ...] = (
    "session_expired",
    "session expired",
)


class SelectorNotFound(RuntimeError):
    """Raised when no candidate selector becomes visible."""


class BrowserWaitTimeout(RuntimeError):
    """Narrow timeout stand-in for mocked/non-Playwright environments."""


def wait_errors() -> tuple[type[BaseException], ...]:
    """Exception classes meaning 'not ready yet', not a programming error.

    The lazy import keeps selector tests usable without installing browsers.
    Playwright's own ``Error`` (including its ``TimeoutError``) identifies a
    failed wait in production; the fallback stays narrow so programming errors
    such as ``RuntimeError`` or ``ValueError`` are never swallowed.
    """

    try:
        from playwright.sync_api import Error as PlaywrightError
    except ImportError:
        return (BrowserWaitTimeout, TimeoutError)
    return (PlaywrightError, BrowserWaitTimeout, TimeoutError)


def first_visible(
    page: Any,
    candidates: Sequence[str],
    *,
    timeout_ms: int = DEFAULT_SELECTOR_TIMEOUT_MS,
) -> Any:
    """Return the first visible locator from ``candidates``, in order.

    Candidates are probed in rounds with a shared deadline: each wait gets up
    to ``MAX_SELECTOR_PROBE_MS`` but no single slow candidate can consume the
    whole budget, and a later DOM update still gets another chance. A miss
    never clicks or types; exhausting the deadline raises ``SelectorNotFound``
    with every attempted selector in the message.
    """

    candidate_list = tuple(candidates)
    if not candidate_list:
        raise SelectorNotFound("No selector candidates were provided")

    total_ms = max(0, int(timeout_ms))
    deadline = time.monotonic() + total_ms / 1000
    # Ensure every candidate gets at least one probe even when many candidates
    # share the overall budget; starvation would cause false SelectorNotFound.
    floor_probe_ms = min(100, MAX_SELECTOR_PROBE_MS)
    attempted: dict[str, str] = {}
    probed: set[str] = set()
    first_round = True
    while True:
        for selector in candidate_list:
            remaining_ms = int(max(0.0, deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0 and not first_round:
                continue
            if remaining_ms <= 0:
                probe_ms = floor_probe_ms
            else:
                probe_ms = min(MAX_SELECTOR_PROBE_MS, remaining_ms)
                if first_round and selector not in probed:
                    probe_ms = max(
                        probe_ms,
                        min(floor_probe_ms, total_ms if total_ms > 0 else floor_probe_ms),
                    )
            probed.add(selector)
            locator = page.locator(selector).first
            try:
                locator.wait_for(state="visible", timeout=probe_ms)
                return locator
            except wait_errors() as exc:
                attempted[selector] = str(exc)
        first_round = False
        if len(probed) == len(candidate_list) and time.monotonic() >= deadline:
            break
    detail = "; ".join(f"{selector} ({error})" for selector, error in attempted.items())
    raise SelectorNotFound("No visible Facebook element matched candidates: " + detail)

