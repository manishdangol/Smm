"""Centralized Facebook UI selectors and safety-page cues.

Facebook changes DOM details often. Keep every candidate selector and text cue
in this module so UI drift is fixed in one place instead of across job flows.
``first_visible`` tries candidates in order and fails with ``SelectorNotFound``
rather than guessing or clicking an unverified element.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

DEFAULT_SELECTOR_TIMEOUT_MS = 5_000

# Composer entry points and controls. Keep publish/submit buttons separate from
# text inputs so dry-run flows can stop before the final public action.
POST_COMPOSER_OPEN_CANDIDATES: tuple[str, ...] = (
    '[aria-label="Create a post"]',
    '[data-testid="composer_clickable"]',
    'button:has-text("Write something")',
)

POST_COMPOSER_CANDIDATES: tuple[str, ...] = (
    '[role="textbox"][aria-label*="Write something"]',
    '[role="textbox"][aria-label*="What\'s on your mind"]',
    'div[aria-label*="Write something"][contenteditable="true"]',
    'div[aria-label*="What\'s on your mind"][contenteditable="true"]',
    'textarea[placeholder*="Write something"]',
    '[data-testid="post_composer"] [contenteditable="true"]',
)

POST_SUBMIT_CANDIDATES: tuple[str, ...] = (
    '[data-testid="post-composer-submit"]',
    '[aria-label="Post"][role="button"]',
    'button[aria-label="Post"]',
    'button[type="submit"]',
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

COMMENT_INPUT_CANDIDATES: tuple[str, ...] = (
    '[aria-label="Write a comment"]',
    '[placeholder*="Write a comment"]',
    'div[contenteditable="true"][aria-label*="comment"]',
    '[data-testid="comment_composer"] [contenteditable="true"]',
)

COMMENT_SUBMIT_CANDIDATES: tuple[str, ...] = (
    '[data-testid="comment-composer-submit"]',
    '[aria-label="Post"][data-testid*="comment"]',
    'button[aria-label="Send"]',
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
    "checkpoint",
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
    "captcha",
    "are you a robot",
    "verify you are human",
    "type the characters you see",
    "select all images",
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


def wait_errors() -> tuple[type[BaseException], ...]:
    """Exception classes meaning 'not ready yet', not a programming error.

    The lazy import keeps selector tests usable without installing browsers;
    in production Playwright's own ``Error`` (including its ``TimeoutError``)
    identifies a failed wait. Builtin ``TimeoutError`` is included for mocked
    and generic timeouts.
    """

    try:
        from playwright.sync_api import Error as PlaywrightError
    except ImportError:
        return (TimeoutError, Exception)
    return (PlaywrightError, TimeoutError)


def first_visible(
    page: Any,
    candidates: Sequence[str],
    *,
    timeout_ms: int = DEFAULT_SELECTOR_TIMEOUT_MS,
) -> Any:
    """Return the first visible locator from ``candidates``, in order.

    Each candidate gets an equal slice of the timeout budget. A miss on one
    candidate never clicks or types anything; exhausting the list raises
    ``SelectorNotFound`` with every attempted selector in the message.
    """

    candidate_list = tuple(candidates)
    if not candidate_list:
        raise SelectorNotFound("No selector candidates were provided")

    per_candidate_ms = max(1, int(timeout_ms) // len(candidate_list))
    attempted: list[str] = []
    for selector in candidate_list:
        locator = page.locator(selector).first
        try:
            locator.wait_for(state="visible", timeout=per_candidate_ms)
            return locator
        except wait_errors() as exc:
            attempted.append(f"{selector} ({exc})")
    raise SelectorNotFound(
        "No visible Facebook element matched candidates: " + "; ".join(attempted)
    )
