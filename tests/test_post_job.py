"""Tests for the scheduled post job orchestration.

Browser, topic discovery, drafting, and publishing are mocked at their module
boundaries; the real SQLite database, lock contract, and attention wiring are
exercised so these tests protect against duplicate or unsafe public actions.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from smm.browser.facebook_posts import FacebookFlowError
from smm.browser.selectors import SelectorNotFound
from smm.browser.session import PageCheck, PageState
from smm.db import init_db
from smm.models import (
    AttentionKind,
    JobType,
    PostDraft,
    PostStatus,
    PublishResult,
    RunStatus,
    TopicCandidate,
)


@pytest.fixture
def db(settings):
    connection = init_db(settings.db_path)
    yield connection
    connection.close()


@pytest.fixture
def topic():
    return TopicCandidate(
        title="A new free AI tool",
        topic_hash="topic-1",
        source_url="https://example.com/news",
    )


@pytest.fixture
def draft():
    return PostDraft(
        text="Free AI tip: try this tool for one small task today.",
        topic_hash="topic-1",
        content_hash="content-1",
        source_url="https://example.com/news",
        topic="A new free AI tool",
    )


@pytest.fixture
def lock_handle(mocker):
    handle = mocker.Mock()
    mocker.patch("smm.jobs.post_job.acquire_job_lock", return_value=handle)
    return handle


@pytest.fixture
def ready_browser(mocker, lock_handle):
    session = mocker.Mock()
    mocker.patch("smm.jobs.post_job.launch_browser", return_value=session)
    mocker.patch(
        "smm.jobs.post_job.ensure_logged_in_and_page_access", return_value=PageState.READY
    )
    return session


def test_post_job_skips_when_locked(mocker, settings):
    launch = mocker.patch("smm.jobs.post_job.launch_browser")
    mocker.patch("smm.jobs.post_job.acquire_job_lock", return_value=None)

    from smm.jobs.post_job import run_post_job

    result = run_post_job(settings)

    assert result.status == RunStatus.SKIPPED_LOCKED
    assert result.job_type == JobType.POST
    launch.assert_not_called()


def test_post_job_dry_run_records_draft_not_published(
    mocker, settings, db, topic, draft, ready_browser, lock_handle
):
    settings.dry_run = True
    mocker.patch("smm.jobs.post_job.discover_topics", return_value=[topic])
    mocker.patch("smm.jobs.post_job.generate_post", return_value=draft)
    publish = mocker.patch(
        "smm.jobs.post_job.publish_post", return_value=PublishResult(status="dry_run")
    )

    from smm.jobs.post_job import run_post_job

    result = run_post_job(settings)

    assert result.status == RunStatus.OK
    assert result.counts["dry_run_posts"] == 1
    publish.assert_called_once()
    row = db.execute("SELECT * FROM posts ORDER BY id DESC LIMIT 1").fetchone()
    assert row["status"] == PostStatus.DRY_RUN.value
    assert row["published_url"] == ""
    assert row["published_at"] is None
    assert row["dry_run"] == 1
    ready_browser.close.assert_called_once()
    lock_handle.release.assert_called_once()


def test_post_job_publishes_live_and_records_public_markers(
    mocker, settings, db, topic, draft, ready_browser
):
    settings.dry_run = False
    mocker.patch("smm.jobs.post_job.discover_topics", return_value=[topic])
    mocker.patch("smm.jobs.post_job.generate_post", return_value=draft)
    mocker.patch(
        "smm.jobs.post_job.publish_post",
        return_value=PublishResult(
            status="published",
            post_url="https://www.facebook.com/testpage/posts/100",
            post_id="100",
        ),
    )

    from smm.jobs.post_job import run_post_job

    result = run_post_job(settings)

    assert result.counts["published_posts"] == 1
    row = db.execute("SELECT * FROM posts ORDER BY id DESC LIMIT 1").fetchone()
    assert row["status"] == PostStatus.PUBLISHED.value
    assert row["published_url"] == "https://www.facebook.com/testpage/posts/100"
    assert row["published_at"]
    assert row["dry_run"] == 0


def test_post_job_skips_topic_used_within_dedupe_window(
    mocker, settings, db, topic, draft, ready_browser
):
    from smm.db import save_post

    save_post(
        db,
        topic_hash=topic.topic_hash,
        created_at=datetime.now(UTC).isoformat(timespec="seconds"),
        status=PostStatus.DRY_RUN,
    )
    mocker.patch("smm.jobs.post_job.discover_topics", return_value=[topic])
    generate = mocker.patch("smm.jobs.post_job.generate_post", return_value=draft)
    publish = mocker.patch("smm.jobs.post_job.publish_post")

    from smm.jobs.post_job import run_post_job

    result = run_post_job(settings)

    assert result.counts["skipped_recent_topics"] >= 1
    assert result.counts["dry_run_posts"] == 0
    generate.assert_not_called()
    publish.assert_not_called()


def test_post_job_skips_duplicate_content_hash(
    mocker, settings, db, topic, draft, ready_browser
):
    from smm.db import save_post

    save_post(
        db,
        content_hash=draft.content_hash,
        created_at=datetime.now(UTC).isoformat(timespec="seconds"),
        status=PostStatus.DRY_RUN,
    )
    mocker.patch("smm.jobs.post_job.discover_topics", return_value=[topic])
    mocker.patch("smm.jobs.post_job.generate_post", return_value=draft)
    publish = mocker.patch("smm.jobs.post_job.publish_post")

    from smm.jobs.post_job import run_post_job

    result = run_post_job(settings)

    assert result.counts["skipped_duplicate_content"] >= 1
    assert result.counts["dry_run_posts"] == 0
    publish.assert_not_called()


def test_post_job_stops_on_captcha_without_publishing(
    mocker, settings, db, ready_browser
):
    mocker.patch(
        "smm.jobs.post_job.ensure_logged_in_and_page_access",
        return_value=PageState.CHECKPOINT,
    )
    mocker.patch(
        "smm.jobs.post_job.inspect_page_state",
        return_value=PageCheck(PageState.CHECKPOINT, AttentionKind.CAPTCHA, "CAPTCHA challenge"),
    )
    notify = mocker.patch("smm.jobs.post_job.notify_attention")
    publish = mocker.patch("smm.jobs.post_job.publish_post")
    discover = mocker.patch("smm.jobs.post_job.discover_topics")

    from smm.jobs.post_job import run_post_job

    result = run_post_job(settings)

    assert result.status == RunStatus.NEEDS_ATTENTION
    assert notify.call_args.args[2] == AttentionKind.CAPTCHA
    publish.assert_not_called()
    discover.assert_not_called()
    assert db.execute("SELECT COUNT(*) AS n FROM posts").fetchone()["n"] == 0


def test_post_job_records_selector_miss_as_attention(
    mocker, settings, db, topic, draft, ready_browser, lock_handle
):
    mocker.patch("smm.jobs.post_job.discover_topics", return_value=[topic])
    mocker.patch("smm.jobs.post_job.generate_post", return_value=draft)
    mocker.patch("smm.jobs.post_job.publish_post", side_effect=SelectorNotFound("no composer"))
    notify = mocker.patch("smm.jobs.post_job.notify_attention")

    from smm.jobs.post_job import run_post_job

    result = run_post_job(settings)

    assert result.status == RunStatus.NEEDS_ATTENTION
    notify.assert_called_once()
    assert notify.call_args.args[2] == AttentionKind.SELECTOR_NOT_FOUND
    ready_browser.close.assert_called_once()
    lock_handle.release.assert_called_once()


def test_post_job_closes_browser_and_ends_run_on_unexpected_error(
    mocker, settings, db, ready_browser, lock_handle
):
    mocker.patch("smm.jobs.post_job.discover_topics", side_effect=RuntimeError("feeds exploded"))
    notify = mocker.patch("smm.jobs.post_job.notify_attention")

    from smm.jobs.post_job import run_post_job

    result = run_post_job(settings)

    assert result.status == RunStatus.ERROR
    assert "feeds exploded" in (result.error or "")
    notify.assert_called_once()
    ready_browser.close.assert_called_once()
    lock_handle.release.assert_called_once()
    run = db.execute("SELECT status FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    assert run["status"] == RunStatus.ERROR.value


def test_post_job_publishes_at_most_one_post_for_multiple_topics(
    mocker, settings, db, topic, draft, ready_browser
):
    second_topic = TopicCandidate(
        title="Second free AI tool",
        topic_hash="topic-2",
        source_url="https://example.com/news-two",
    )
    second_draft = PostDraft(
        text="Second free AI tip for a small task.",
        topic_hash="topic-2",
        content_hash="content-2",
        topic=second_topic.title,
    )
    settings.dry_run = False
    mocker.patch("smm.jobs.post_job.discover_topics", return_value=[topic, second_topic])
    mocker.patch(
        "smm.jobs.post_job.generate_post", side_effect=[draft, second_draft]
    )
    publish = mocker.patch(
        "smm.jobs.post_job.publish_post",
        return_value=PublishResult(
            status="published",
            post_url="https://www.facebook.com/testpage/posts/100",
            post_id="100",
        ),
    )

    from smm.jobs.post_job import run_post_job

    result = run_post_job(settings)

    assert publish.call_count == 1
    assert result.counts["published_posts"] == 1
    assert db.execute("SELECT COUNT(*) AS n FROM posts").fetchone()["n"] == 1
    assert db.execute("SELECT topic_hash FROM posts").fetchone()["topic_hash"] == "topic-1"


def test_post_job_claims_dedupe_row_before_publish(
    mocker, settings, db, topic, draft, ready_browser
):
    settings.dry_run = False
    observed: list[list[tuple[str, int]]] = []

    def fake_publish(_session, _settings, draft_arg):
        rows = db.execute(
            "SELECT status, dry_run FROM posts WHERE content_hash = ?",
            (draft_arg.content_hash,),
        ).fetchall()
        observed.append([(row["status"], row["dry_run"]) for row in rows])
        return PublishResult(
            status="published",
            post_url="https://www.facebook.com/testpage/posts/100",
            post_id="100",
        )

    mocker.patch("smm.jobs.post_job.discover_topics", return_value=[topic])
    mocker.patch("smm.jobs.post_job.generate_post", return_value=draft)
    mocker.patch("smm.jobs.post_job.publish_post", side_effect=fake_publish)

    from smm.jobs.post_job import run_post_job

    result = run_post_job(settings)

    assert observed == [[("draft", 1)]]
    assert result.counts["published_posts"] == 1
    row = db.execute("SELECT * FROM posts").fetchone()
    assert row["status"] == PostStatus.PUBLISHED.value
    assert row["published_url"] == "https://www.facebook.com/testpage/posts/100"
    assert row["dry_run"] == 0


def test_post_job_marks_claimed_post_error_on_publish_failure(
    mocker, settings, db, topic, draft, ready_browser
):
    mocker.patch("smm.jobs.post_job.discover_topics", return_value=[topic])
    mocker.patch("smm.jobs.post_job.generate_post", return_value=draft)
    mocker.patch(
        "smm.jobs.post_job.publish_post",
        side_effect=FacebookFlowError(
            "publish blocked", attention_kind=AttentionKind.PUBLISH_FAILED
        ),
    )
    notify = mocker.patch("smm.jobs.post_job.notify_attention")

    from smm.jobs.post_job import run_post_job

    result = run_post_job(settings)

    assert result.status == RunStatus.NEEDS_ATTENTION
    assert notify.call_args.args[2] == AttentionKind.PUBLISH_FAILED
    row = db.execute("SELECT * FROM posts").fetchone()
    assert row["status"] == PostStatus.ERROR.value
    assert row["published_url"] == ""
    assert row["published_at"] is None
    assert row["topic_hash"] == "topic-1"


def test_post_job_browser_preparation_flow_error_stops_safely(
    mocker, settings, db, ready_browser
):
    mocker.patch(
        "smm.jobs.post_job.ensure_logged_in_and_page_access",
        side_effect=FacebookFlowError(
            "checkpoint",
            attention_kind=AttentionKind.CHECKPOINT,
            page_state=PageState.CHECKPOINT,
        ),
    )
    mocker.patch(
        "smm.jobs.post_job.inspect_page_state",
        return_value=PageCheck(PageState.CHECKPOINT, AttentionKind.CAPTCHA, "CAPTCHA challenge"),
    )
    notify = mocker.patch("smm.jobs.post_job.notify_attention")
    publish = mocker.patch("smm.jobs.post_job.publish_post")

    from smm.jobs.post_job import run_post_job

    result = run_post_job(settings)

    assert result.status == RunStatus.NEEDS_ATTENTION
    assert notify.call_args.args[2] == AttentionKind.CAPTCHA
    publish.assert_not_called()


def test_post_job_does_not_count_attention_when_db_write_fails(
    mocker, settings, db, ready_browser
):
    mocker.patch(
        "smm.jobs.post_job.ensure_logged_in_and_page_access",
        return_value=PageState.CHECKPOINT,
    )
    mocker.patch(
        "smm.jobs.post_job.inspect_page_state",
        return_value=PageCheck(PageState.CHECKPOINT, AttentionKind.CHECKPOINT, "checkpoint"),
    )
    mocker.patch("smm.jobs.post_job.notify_attention", return_value=None)

    from smm.jobs.post_job import run_post_job

    result = run_post_job(settings)

    assert result.status == RunStatus.NEEDS_ATTENTION
    assert result.counts["attention_items"] == 0
