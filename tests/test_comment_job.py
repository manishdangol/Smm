"""Tests for the scheduled comment scan and reply job orchestration.

The browser, classifier, drafter, and reply flow are mocked; SQLite state and
the attention signal are real so the tests catch duplicated public replies,
flagged comments being answered, and unsafe continuation after a stop signal.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from smm.browser.facebook_posts import FacebookFlowError
from smm.browser.selectors import SelectorNotFound
from smm.browser.session import PageCheck, PageState
from smm.db import init_db, save_comment
from smm.models import (
    AttentionKind,
    Classification,
    CommentCandidate,
    CommentStatus,
    JobType,
    ReplyDecision,
    ReplyResult,
    RunStatus,
)


@pytest.fixture
def db(settings):
    connection = init_db(settings.db_path)
    yield connection
    connection.close()


@pytest.fixture
def lock_handle(mocker):
    handle = mocker.Mock()
    mocker.patch("smm.jobs.comment_job.acquire_job_lock", return_value=handle)
    return handle


@pytest.fixture
def ready_browser(mocker, lock_handle):
    session = mocker.Mock()
    mocker.patch("smm.jobs.comment_job.launch_browser", return_value=session)
    mocker.patch(
        "smm.jobs.comment_job.ensure_logged_in_and_page_access", return_value=PageState.READY
    )
    return session


def _comment(fingerprint="fp-1", text="Thanks, this helped!"):
    return CommentCandidate(
        text=text,
        fingerprint=fingerprint,
        author="Alice",
        post_url="https://www.facebook.com/testpage/posts/100",
        permalink="https://www.facebook.com/testpage/posts/100?comment_id=11",
    )


def _decision(classification=Classification.REPLY, confidence=0.9, reason="polite"):
    return ReplyDecision(classification=classification, confidence=confidence, reason=reason)


def test_comment_job_never_replies_to_flagged_comment(
    mocker, settings, db, ready_browser, lock_handle
):
    mocker.patch(
        "smm.jobs.comment_job.scan_recent_comments",
        return_value=[_comment(fingerprint="fp-flag", text="Please DM me")],
    )
    mocker.patch(
        "smm.jobs.comment_job.classify_comment",
        return_value=_decision(Classification.FLAG, 1.0, "DM request"),
    )
    draft = mocker.patch("smm.jobs.comment_job.draft_reply", return_value="nope")
    reply = mocker.patch("smm.jobs.comment_job.reply_to_comment")
    notify = mocker.patch("smm.jobs.comment_job.notify_attention")

    from smm.jobs.comment_job import run_comment_job

    result = run_comment_job(settings)

    reply.assert_not_called()
    draft.assert_not_called()
    assert result.counts["flagged"] == 1
    notify.assert_called_once()
    assert notify.call_args.args[2] == AttentionKind.FLAGGED_COMMENT
    row = db.execute("SELECT status FROM comments WHERE fingerprint = ?", ("fp-flag",)).fetchone()
    assert row["status"] == CommentStatus.FLAGGED.value
    ready_browser.close.assert_called_once()
    lock_handle.release.assert_called_once()


def test_comment_job_dedupes_seen_comment(mocker, settings, db, ready_browser):
    save_comment(
        db,
        fingerprint="fp1",
        text="Hello",
        post_url="https://www.facebook.com/testpage/posts/100",
        seen_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )
    mocker.patch("smm.jobs.comment_job.scan_recent_comments", return_value=[_comment("fp1")])
    classify = mocker.patch("smm.jobs.comment_job.classify_comment")
    reply = mocker.patch("smm.jobs.comment_job.reply_to_comment")

    from smm.jobs.comment_job import run_comment_job

    result = run_comment_job(settings)

    assert result.counts["already_seen"] >= 1
    classify.assert_not_called()
    reply.assert_not_called()


def test_comment_job_dry_run_replies_without_public_marker(
    mocker, settings, db, ready_browser
):
    settings.dry_run = True
    mocker.patch("smm.jobs.comment_job.scan_recent_comments", return_value=[_comment()])
    mocker.patch("smm.jobs.comment_job.classify_comment", return_value=_decision())
    mocker.patch("smm.jobs.comment_job.draft_reply", return_value="Glad it helped!")
    reply = mocker.patch(
        "smm.jobs.comment_job.reply_to_comment", return_value=ReplyResult(status="dry_run")
    )

    from smm.jobs.comment_job import run_comment_job

    result = run_comment_job(settings)

    assert result.status == RunStatus.OK
    assert result.counts["dry_run_replies"] == 1
    assert result.counts["replies"] == 0
    reply.assert_called_once()
    row = db.execute("SELECT * FROM comments WHERE fingerprint = ?", ("fp-1",)).fetchone()
    assert row["status"] == CommentStatus.DRY_RUN.value
    assert row["replied_at"] is None
    assert row["dry_run"] == 1


def test_comment_job_caps_replies_per_run(mocker, settings, db, ready_browser):
    settings.max_replies_per_run = 1
    mocker.patch(
        "smm.jobs.comment_job.scan_recent_comments",
        return_value=[_comment("fp-1"), _comment("fp-2", "One more question")],
    )
    mocker.patch("smm.jobs.comment_job.classify_comment", return_value=_decision())
    mocker.patch("smm.jobs.comment_job.draft_reply", return_value="Glad it helped!")
    reply = mocker.patch(
        "smm.jobs.comment_job.reply_to_comment", return_value=ReplyResult(status="dry_run")
    )

    from smm.jobs.comment_job import run_comment_job

    result = run_comment_job(settings)

    assert reply.call_count == 1
    assert result.counts["skipped_reply_cap"] == 1
    assert db.execute("SELECT COUNT(*) AS n FROM comments").fetchone()["n"] == 1


def test_comment_job_does_not_reply_below_confidence_threshold(
    mocker, settings, db, ready_browser
):
    mocker.patch("smm.jobs.comment_job.scan_recent_comments", return_value=[_comment()])
    mocker.patch(
        "smm.jobs.comment_job.classify_comment",
        return_value=_decision(Classification.REPLY, 0.4, "unsure"),
    )
    draft = mocker.patch("smm.jobs.comment_job.draft_reply")
    reply = mocker.patch("smm.jobs.comment_job.reply_to_comment")

    from smm.jobs.comment_job import run_comment_job

    result = run_comment_job(settings)

    assert result.counts["skipped_low_confidence"] == 1
    draft.assert_not_called()
    reply.assert_not_called()


def test_comment_job_stops_on_session_expiry(mocker, settings, db, ready_browser):
    mocker.patch(
        "smm.jobs.comment_job.ensure_logged_in_and_page_access",
        return_value=PageState.LOGIN_REQUIRED,
    )
    mocker.patch(
        "smm.jobs.comment_job.inspect_page_state",
        return_value=PageCheck(
            PageState.LOGIN_REQUIRED, AttentionKind.SESSION_EXPIRED, "session expired"
        ),
    )
    notify = mocker.patch("smm.jobs.comment_job.notify_attention")
    scan = mocker.patch("smm.jobs.comment_job.scan_recent_comments")

    from smm.jobs.comment_job import run_comment_job

    result = run_comment_job(settings)

    assert result.status == RunStatus.NEEDS_ATTENTION
    assert notify.call_args.args[2] == AttentionKind.SESSION_EXPIRED
    scan.assert_not_called()


def test_comment_job_records_selector_miss_as_attention(
    mocker, settings, db, ready_browser, lock_handle
):
    mocker.patch(
        "smm.jobs.comment_job.scan_recent_comments", side_effect=SelectorNotFound("no thread")
    )
    notify = mocker.patch("smm.jobs.comment_job.notify_attention")

    from smm.jobs.comment_job import run_comment_job

    result = run_comment_job(settings)

    assert result.status == RunStatus.NEEDS_ATTENTION
    notify.assert_called_once()
    assert notify.call_args.args[2] == AttentionKind.SELECTOR_NOT_FOUND
    ready_browser.close.assert_called_once()
    lock_handle.release.assert_called_once()


def test_comment_job_closes_browser_and_ends_run_on_unexpected_error(
    mocker, settings, db, ready_browser, lock_handle
):
    mocker.patch(
        "smm.jobs.comment_job.scan_recent_comments", side_effect=RuntimeError("scan exploded")
    )
    notify = mocker.patch("smm.jobs.comment_job.notify_attention")

    from smm.jobs.comment_job import run_comment_job

    result = run_comment_job(settings)

    assert result.status == RunStatus.ERROR
    assert "scan exploded" in (result.error or "")
    notify.assert_called_once()
    ready_browser.close.assert_called_once()
    lock_handle.release.assert_called_once()
    run = db.execute("SELECT status FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    assert run["status"] == RunStatus.ERROR.value


def test_comment_job_skips_when_locked(mocker, settings):
    launch = mocker.patch("smm.jobs.comment_job.launch_browser")
    mocker.patch("smm.jobs.comment_job.acquire_job_lock", return_value=None)

    from smm.jobs.comment_job import run_comment_job

    result = run_comment_job(settings)

    assert result.status == RunStatus.SKIPPED_LOCKED
    assert result.job_type == JobType.COMMENTS
    launch.assert_not_called()


def test_comment_job_claims_dedupe_row_before_reply(mocker, settings, db, ready_browser):
    observed: list[list[tuple[str, int, object]]] = []

    def fake_reply(_session, _settings, comment_arg, _reply_text):
        rows = db.execute(
            "SELECT status, dry_run, replied_at FROM comments WHERE fingerprint = ?",
            (comment_arg.fingerprint,),
        ).fetchall()
        observed.append(
            [(row["status"], row["dry_run"], row["replied_at"]) for row in rows]
        )
        return ReplyResult(status="replied", reply_url="https://example.com/reply", comment_id="11")

    mocker.patch("smm.jobs.comment_job.scan_recent_comments", return_value=[_comment()])
    mocker.patch("smm.jobs.comment_job.classify_comment", return_value=_decision())
    mocker.patch("smm.jobs.comment_job.draft_reply", return_value="Glad it helped!")
    mocker.patch("smm.jobs.comment_job.reply_to_comment", side_effect=fake_reply)

    from smm.jobs.comment_job import run_comment_job

    result = run_comment_job(settings)

    assert observed == [[("seen", 1, None)]]
    assert result.counts["replies"] == 1
    row = db.execute("SELECT * FROM comments WHERE fingerprint = ?", ("fp-1",)).fetchone()
    assert row["status"] == CommentStatus.REPLIED.value
    assert row["replied_at"]
    assert row["dry_run"] == 0


def test_comment_job_keeps_claim_when_reply_flow_error_occurs(
    mocker, settings, db, ready_browser
):
    mocker.patch("smm.jobs.comment_job.scan_recent_comments", return_value=[_comment()])
    mocker.patch("smm.jobs.comment_job.classify_comment", return_value=_decision())
    mocker.patch("smm.jobs.comment_job.draft_reply", return_value="Glad it helped!")
    mocker.patch(
        "smm.jobs.comment_job.reply_to_comment",
        side_effect=FacebookFlowError("submit blocked", attention_kind=AttentionKind.JOB_ERROR),
    )
    notify = mocker.patch("smm.jobs.comment_job.notify_attention")

    from smm.jobs.comment_job import run_comment_job

    result = run_comment_job(settings)

    assert result.status == RunStatus.NEEDS_ATTENTION
    assert notify.call_args.args[2] == AttentionKind.JOB_ERROR
    row = db.execute("SELECT status FROM comments WHERE fingerprint = ?", ("fp-1",)).fetchone()
    assert row["status"] == CommentStatus.ERROR.value


def test_comment_job_browser_preparation_flow_error_stops_safely(
    mocker, settings, db, ready_browser
):
    mocker.patch(
        "smm.jobs.comment_job.ensure_logged_in_and_page_access",
        side_effect=FacebookFlowError(
            "checkpoint",
            attention_kind=AttentionKind.CHECKPOINT,
            page_state=PageState.CHECKPOINT,
        ),
    )
    mocker.patch(
        "smm.jobs.comment_job.inspect_page_state",
        return_value=PageCheck(PageState.CHECKPOINT, AttentionKind.CAPTCHA, "CAPTCHA challenge"),
    )
    notify = mocker.patch("smm.jobs.comment_job.notify_attention")
    scan = mocker.patch("smm.jobs.comment_job.scan_recent_comments")

    from smm.jobs.comment_job import run_comment_job

    result = run_comment_job(settings)

    assert result.status == RunStatus.NEEDS_ATTENTION
    assert notify.call_args.args[2] == AttentionKind.CAPTCHA
    scan.assert_not_called()


def test_comment_job_does_not_count_attention_when_db_write_fails(
    mocker, settings, db, ready_browser
):
    mocker.patch(
        "smm.jobs.comment_job.scan_recent_comments",
        return_value=[_comment(fingerprint="fp-flag", text="Please DM me")],
    )
    mocker.patch(
        "smm.jobs.comment_job.classify_comment",
        return_value=_decision(Classification.FLAG, 1.0, "DM request"),
    )
    mocker.patch("smm.jobs.comment_job.notify_attention", return_value=None)

    from smm.jobs.comment_job import run_comment_job

    result = run_comment_job(settings)

    assert result.status == RunStatus.OK
    assert result.counts["flagged"] == 1
    assert result.counts["attention_items"] == 0
