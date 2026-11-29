"""End-to-end dry-run verification with real DB, lock, jobs, and browser flows.

Only the outer boundaries are fake: Playwright locators, RSS fetches, and the
LLM client. Job orchestration, SQLite state, the cross-process lock, attention
recording, classifiers/drafters, and the publish/reply browser flows are real.
The fake page records every selector lookup, fill, and click so a dry run can be
proved never to reach a public submit control.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from smm.browser import selectors as fb
from smm.browser.selectors import BrowserWaitTimeout
from smm.content.sources import FeedEntry
from smm.db import init_db
from smm.lock import acquire_job_lock

PAGE_URL = "https://www.facebook.com/testpage"
POST_URL = f"{PAGE_URL}/posts/100"
POST_TEXT = (
    "Free AI tip: try a free summarizer for one small task and check the output "
    "before sharing it."
)
REPLY_TEXT = "Glad it helped! Try a free tier for one small task and review the result."
SAFE_COMMENT_TEXT = "Thanks, this helped!"
FLAGGED_COMMENT_TEXT = "Please DM me for the details"

Action = tuple[str, str, str]


class FakeLocator:
    """A narrow Playwright-like locator that records interactions."""

    def __init__(
        self,
        actions: list[Action],
        scope: str,
        selector: str,
        *,
        text: str = "",
        attrs: dict[str, str] | None = None,
        items: list[FakeLocator] | None = None,
        visible: bool = True,
        children: dict[str, FakeLocator] | None = None,
    ) -> None:
        self.actions = actions
        self.scope = scope
        self.selector = selector
        self.first = self
        self._text = text
        self._attrs = dict(attrs or {})
        self._items = list(items) if items is not None else [self]
        self._visible = visible
        self._children = dict(children or {})
        self._missing: dict[str, FakeLocator] = {}

    def wait_for(self, *, state: str = "visible", timeout: int = 0) -> None:
        if not self._visible:
            raise BrowserWaitTimeout(f"{self.scope}:{self.selector} not visible")

    def fill(self, value: str) -> None:
        self.actions.append(("fill", f"{self.scope}:{self.selector}", str(value)))

    def click(self, **kwargs: Any) -> None:
        self.actions.append(("click", f"{self.scope}:{self.selector}", ""))

    def inner_text(self) -> str:
        return self._text

    def text_content(self) -> str:
        return self._text

    def get_attribute(self, name: str, default: str | None = None) -> str | None:
        return self._attrs.get(name, default)

    def count(self) -> int:
        return len(self._items)

    def all(self) -> list[FakeLocator]:
        return list(self._items)

    def locator(self, selector: str) -> FakeLocator:
        self.actions.append(("locator", f"{self.scope}:{selector}", ""))
        if selector in self._children:
            return self._children[selector]
        # Unknown selectors stay invisible: an unexpected public-action lookup
        # fails closed and is also visible in the recorded actions.
        return self._missing.setdefault(
            selector, FakeLocator(self.actions, self.scope, selector, visible=False)
        )


class FakePage:
    """Fake page whose URL/content model the read-only safety inspection."""

    def __init__(
        self,
        actions: list[Action],
        *,
        url: str,
        content_text: str = "Welcome to our free AI tools page",
        follow_navigation: bool = True,
        children: dict[str, FakeLocator] | None = None,
    ) -> None:
        self.actions = actions
        self.url = url
        self.content_text = content_text
        self.follow_navigation = follow_navigation
        self._children = dict(children or {})
        self._missing: dict[str, FakeLocator] = {}

    def content(self) -> str:
        return self.content_text

    def goto(self, target: str, **kwargs: Any) -> None:
        self.actions.append(("goto", target, ""))
        if self.follow_navigation:
            self.url = target

    def wait_for_timeout(self, timeout: int) -> None:
        return None

    def locator(self, selector: str) -> FakeLocator:
        self.actions.append(("locator", f"page:{selector}", ""))
        if selector in self._children:
            return self._children[selector]
        return self._missing.setdefault(
            selector, FakeLocator(self.actions, "page", selector, visible=False)
        )


def _comment_item(
    actions: list[Action], *, text: str, author: str, permalink: str
) -> FakeLocator:
    return FakeLocator(
        actions,
        "item",
        fb.COMMENT_ITEM_CANDIDATES[0],
        text=f"{author} {text}",
        children={
            fb.COMMENT_BODY_CANDIDATES[0]: FakeLocator(actions, "item", "body", text=text),
            fb.COMMENT_AUTHOR_VERIFIED_CANDIDATES[0]: FakeLocator(
                actions, "item", "author", text=author
            ),
            fb.COMMENT_TIME_CANDIDATES[0]: FakeLocator(
                actions, "item", "time", text="2026-11-29T10:00:00+00:00"
            ),
            fb.COMMENT_PERMALINK_CANDIDATES[0]: FakeLocator(
                actions, "item", "permalink", attrs={"href": permalink}
            ),
            fb.COMMENT_REPLY_OPEN_CANDIDATES[0]: FakeLocator(
                actions, "item", fb.COMMENT_REPLY_OPEN_CANDIDATES[0]
            ),
            fb.COMMENT_INPUT_CANDIDATES[0]: FakeLocator(
                actions, "item", fb.COMMENT_INPUT_CANDIDATES[0]
            ),
        },
    )


def _thread(actions: list[Action], items: list[FakeLocator]) -> FakeLocator:
    return FakeLocator(
        actions,
        "thread",
        fb.COMMENT_THREAD_CANDIDATES[0],
        children={
            fb.COMMENT_EXPAND_CANDIDATES[0]: FakeLocator(
                actions, "thread", fb.COMMENT_EXPAND_CANDIDATES[0]
            ),
            fb.POST_PERMALINK_CANDIDATES[0]: FakeLocator(
                actions, "thread", "post-link", attrs={"href": "/testpage/posts/100"}
            ),
            fb.COMMENT_ITEM_CANDIDATES[0]: FakeLocator(
                actions, "thread", fb.COMMENT_ITEM_CANDIDATES[0], items=items
            ),
        },
    )


def _ready_page(actions: list[Action]) -> FakePage:
    polite = _comment_item(
        actions,
        text=SAFE_COMMENT_TEXT,
        author="Alice",
        permalink=f"{POST_URL}?comment_id=111",
    )
    flagged = _comment_item(
        actions,
        text=FLAGGED_COMMENT_TEXT,
        author="Bob",
        permalink=f"{POST_URL}?comment_id=112",
    )
    return FakePage(
        actions,
        url=PAGE_URL,
        children={
            fb.POST_COMPOSER_OPEN_CANDIDATES[0]: FakeLocator(
                actions, "page", fb.POST_COMPOSER_OPEN_CANDIDATES[0]
            ),
            fb.POST_COMPOSER_CANDIDATES[0]: FakeLocator(
                actions, "page", fb.POST_COMPOSER_CANDIDATES[0]
            ),
            fb.COMMENT_THREAD_CANDIDATES[0]: FakeLocator(
                actions, "page", fb.COMMENT_THREAD_CANDIDATES[0], items=[_thread(actions, [polite, flagged])]
            ),
            fb.COMMENT_ITEM_CANDIDATES[0]: FakeLocator(
                actions, "page", fb.COMMENT_ITEM_CANDIDATES[0], items=[polite, flagged]
            ),
        },
    )


def _feed_entry() -> FeedEntry:
    return FeedEntry(
        title="Free AI tool for quick summaries",
        url="https://example.com/free-ai-summaries",
        summary="A free AI tool for quick summaries with a practical workflow.",
        published_at=datetime.now(UTC),
        source_name="Example News",
    )


@pytest.fixture
def fake_browser(mocker, settings):
    """Wire deterministic browser/network/LLM fakes around real jobs and DB."""

    settings.dry_run = True
    settings.notifications_enabled = False
    actions: list[Action] = []
    page = _ready_page(actions)
    session = mocker.Mock(page=page)
    mocker.patch("smm.jobs.post_job.launch_browser", return_value=session)
    mocker.patch("smm.jobs.comment_job.launch_browser", return_value=session)
    mocker.patch("smm.content.sources.fetch_feed_entries", return_value=[_feed_entry()])
    mocker.patch(
        "smm.content.generator.call_llm",
        side_effect=lambda prompt, **kwargs: {"text": POST_TEXT},
    )
    mocker.patch(
        "smm.comments.classifier.call_llm",
        side_effect=lambda prompt, **kwargs: {
            "classification": "reply",
            "confidence": 0.94,
            "reason": "polite and on topic",
            "language": "en",
        },
    )
    mocker.patch(
        "smm.comments.replier.call_llm",
        side_effect=lambda prompt, **kwargs: {"text": REPLY_TEXT},
    )
    return SimpleNamespace(actions=actions, page=page, session=session)


def _selector_lookups(actions: list[Action]) -> set[str]:
    return {
        target.split(":", 1)[1] for action, target, _ in actions if action == "locator"
    }


def _assert_no_public_action(actions: list[Action]) -> None:
    """Neither dry-run flow may even look up a publish/reply submit control."""

    lookups = _selector_lookups(actions)
    assert lookups.isdisjoint(fb.PUBLIC_ACTION_SELECTORS)
    assert not [
        action
        for action, target, _ in actions
        if action == "click" and target.split(":", 1)[1] in fb.PUBLIC_ACTION_SELECTORS
    ]


def test_dry_run_end_to_end_post_and_comment(settings, fake_browser):
    from smm.jobs.comment_job import run_comment_job
    from smm.jobs.post_job import run_post_job

    db = init_db(settings.db_path)
    try:
        post_result = run_post_job(settings)
        comment_result = run_comment_job(settings)

        assert post_result.status == "ok"
        assert comment_result.status == "ok"
        assert post_result.counts["dry_run_posts"] == 1
        assert post_result.counts["published_posts"] == 0
        assert comment_result.counts["dry_run_replies"] == 1
        assert comment_result.counts["replies"] == 0
        assert comment_result.counts["flagged"] == 1

        posts = db.execute("SELECT * FROM posts ORDER BY id").fetchall()
        assert len(posts) == 1
        post = posts[0]
        assert post["status"] == "dry_run"
        assert post["dry_run"] == 1
        assert post["draft_text"] == POST_TEXT
        assert post["published_url"] == ""
        assert post["published_at"] is None

        comments = db.execute("SELECT * FROM comments ORDER BY id").fetchall()
        assert len(comments) == 2
        replied = next(row for row in comments if row["reply_text"])
        flagged = next(row for row in comments if not row["reply_text"])
        assert replied["status"] == "dry_run"
        assert replied["dry_run"] == 1
        assert replied["classification"] == "reply"
        assert replied["reply_text"] == REPLY_TEXT
        assert replied["replied_at"] is None
        assert flagged["status"] == "flagged"
        assert flagged["classification"] == "flag"
        assert flagged["replied_at"] is None

        attention = db.execute("SELECT * FROM attention ORDER BY id").fetchall()
        assert len(attention) == 1
        assert attention[0]["kind"] == "flagged_comment"

        runs = db.execute("SELECT * FROM runs ORDER BY id").fetchall()
        assert [row["status"] for row in runs] == ["ok", "ok"]
        assert '"dry_run_posts": 1' in runs[0]["summary_json"]
        assert '"dry_run_replies": 1' in runs[1]["summary_json"]

        actions = fake_browser.actions
        assert any(action == "fill" and value == POST_TEXT for action, _, value in actions)
        assert any(action == "fill" and value == REPLY_TEXT for action, _, value in actions)
        _assert_no_public_action(actions)
        assert fake_browser.session.close.call_count == 2
    finally:
        db.close()


def test_dry_run_rerun_does_not_duplicate_public_actions(settings, fake_browser):
    from smm.jobs.comment_job import run_comment_job
    from smm.jobs.post_job import run_post_job

    db = init_db(settings.db_path)
    try:
        assert run_post_job(settings).status == "ok"
        assert run_comment_job(settings).status == "ok"
        second_post = run_post_job(settings)
        second_comments = run_comment_job(settings)

        assert second_post.status == "ok"
        assert second_comments.status == "ok"
        assert second_post.counts["topics_found"] == 0
        assert second_post.counts["dry_run_posts"] == 0
        assert second_comments.counts["already_seen"] == 2
        assert second_comments.counts["dry_run_replies"] == 0

        assert db.execute("SELECT COUNT(*) AS n FROM posts").fetchone()["n"] == 1
        assert db.execute("SELECT COUNT(*) AS n FROM comments").fetchone()["n"] == 2
        posts = db.execute("SELECT published_url, published_at FROM posts").fetchall()
        assert posts[0]["published_url"] == ""
        assert posts[0]["published_at"] is None
        assert db.execute(
            "SELECT COUNT(*) AS n FROM comments WHERE replied_at IS NOT NULL"
        ).fetchone()["n"] == 0

        actions = fake_browser.actions
        assert sum(1 for action, _, value in actions if action == "fill" and value == POST_TEXT) == 1
        assert sum(1 for action, _, value in actions if action == "fill" and value == REPLY_TEXT) == 1
        _assert_no_public_action(actions)
    finally:
        db.close()


def test_checkpoint_dry_run_records_attention_file_and_notification(mocker, settings):
    """A checkpoint stops both jobs with DB/file/notification, no public action."""

    settings.notifications_enabled = True
    actions: list[Action] = []
    page = FakePage(
        actions,
        url="https://www.facebook.com/checkpoint/",
        content_text="Confirm your identity",
        follow_navigation=False,
    )
    session = mocker.Mock(page=page)
    mocker.patch("smm.jobs.post_job.launch_browser", return_value=session)
    mocker.patch("smm.jobs.comment_job.launch_browser", return_value=session)
    notify = mocker.patch("smm.notify.send_windows_notification", return_value=True)

    from smm.jobs.comment_job import run_comment_job
    from smm.jobs.post_job import run_post_job

    db = init_db(settings.db_path)
    try:
        post_result = run_post_job(settings)
        comment_result = run_comment_job(settings)

        assert post_result.status == "needs_attention"
        assert comment_result.status == "needs_attention"
        assert db.execute("SELECT COUNT(*) AS n FROM posts").fetchone()["n"] == 0
        assert db.execute("SELECT COUNT(*) AS n FROM comments").fetchone()["n"] == 0
        attention = db.execute("SELECT * FROM attention ORDER BY id").fetchall()
        assert len(attention) == 2
        assert all(row["kind"] == "checkpoint" for row in attention)

        payload = json.loads(settings.attention_file.read_text(encoding="utf-8"))
        assert len(payload["items"]) == 2
        assert all(item["kind"] == "checkpoint" for item in payload["items"])
        assert notify.call_count == 2
        assert all(action == "goto" for action, _, _ in actions)
        _assert_no_public_action(actions)
    finally:
        db.close()


def test_locked_dry_run_jobs_skip_cleanly(mocker, settings):
    """The real cross-process lock skips both jobs before touching the browser."""

    settings.lock_timeout_seconds = 0.05
    settings.lock_poll_seconds = 0.01
    handle = acquire_job_lock(settings.lock_path)
    assert handle is not None
    launch_post = mocker.patch("smm.jobs.post_job.launch_browser")
    launch_comment = mocker.patch("smm.jobs.comment_job.launch_browser")

    from smm.jobs.comment_job import run_comment_job
    from smm.jobs.post_job import run_post_job

    try:
        assert run_post_job(settings).status == "skipped_locked"
        assert run_comment_job(settings).status == "skipped_locked"
    finally:
        handle.release()

    launch_post.assert_not_called()
    launch_comment.assert_not_called()
    db = init_db(settings.db_path)
    try:
        assert db.execute("SELECT COUNT(*) AS n FROM runs").fetchone()["n"] == 0
        assert db.execute("SELECT COUNT(*) AS n FROM posts").fetchone()["n"] == 0
        assert db.execute("SELECT COUNT(*) AS n FROM comments").fetchone()["n"] == 0
    finally:
        db.close()
