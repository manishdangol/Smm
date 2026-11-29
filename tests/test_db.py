"""Tests for durable SQLite state and dedupe helpers."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from smm.db import (
    comment_seen,
    create_attention,
    get_recent_published_posts,
    has_recent_post,
    init_db,
    list_open_attention,
    mark_comment_replied,
    mark_post_published,
    record_run_end,
    record_run_start,
    resolve_attention,
    save_comment,
    save_post,
)
from smm.models import (
    AttentionKind,
    AttentionSeverity,
    Classification,
    CommentCandidate,
    JobType,
    PostDraft,
    ReplyDecision,
    RunStatus,
)


def get_table_names(db_path: Path) -> set[str]:
    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    return {row[0] for row in rows}


def get_index_names(db: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'index'")
    }


@pytest.fixture
def db_path(tmp_path) -> Path:
    return tmp_path / "data" / "smm.sqlite"


@pytest.fixture
def db(db_path):
    connection = init_db(db_path)
    yield connection
    connection.close()


def test_init_db_creates_tables(db_path):
    init_db(db_path)
    tables = get_table_names(db_path)
    assert {"posts", "comments", "runs", "attention"}.issubset(tables)


def test_init_db_creates_dedupe_indexes_and_is_idempotent(db_path):
    connection = init_db(db_path)
    indexes = get_index_names(connection)
    assert any("fingerprint" in name for name in indexes)
    assert any("topic_hash" in name for name in indexes)
    assert any("content_hash" in name for name in indexes)

    # Re-initializing must not destroy state or raise.
    post_id = save_post(connection, topic_hash="keep-me")
    second = init_db(db_path)
    assert save_post(second, topic_hash="keep-me") == post_id
    second.close()
    connection.close()


def test_init_db_returns_connection_with_row_factory(db_path):
    connection = init_db(db_path)
    assert isinstance(connection, sqlite3.Connection)
    assert connection.row_factory is sqlite3.Row
    connection.close()


def test_comment_fingerprint_is_deduped(db):
    save_comment(db, fingerprint="abc", post_url="p1", text="hi", classification="reply")
    assert comment_seen(db, "abc") is True
    assert comment_seen(db, "def") is False


def test_save_comment_is_idempotent_for_fingerprint(db):
    first = save_comment(db, fingerprint="abc", text="hi")
    second = save_comment(db, fingerprint="abc", text="different text")
    assert first == second
    assert db.execute("SELECT COUNT(*) FROM comments").fetchone()[0] == 1


def test_save_comment_accepts_candidate_and_decision(db):
    comment = CommentCandidate(
        text="Thanks!",
        fingerprint="fp1",
        post_url="https://facebook.com/post/1",
        author="Reader",
        lang="en",
        seen_at="2026-11-29T10:00:00+00:00",
    )
    decision = ReplyDecision(
        classification=Classification.REPLY, confidence=0.91, reason="praise"
    )
    comment_id = save_comment(db, comment=comment, decision=decision, dry_run=True)
    row = db.execute("SELECT * FROM comments WHERE id = ?", (comment_id,)).fetchone()
    assert row["fingerprint"] == "fp1"
    assert row["author"] == "Reader"
    assert row["seen_at"] == "2026-11-29T10:00:00+00:00"
    assert row["classification"] == "reply"
    assert row["reason"] == "praise"
    assert row["confidence"] == 0.91
    assert row["dry_run"] == 1
    assert row["status"] == "seen"


def test_recent_post_hash_dedupe(db):
    save_post(
        db,
        topic_hash="h1",
        status="published",
        published_at="2026-11-29T10:00:00+00:00",
    )
    # Pin the comparison clock so this stays valid after 2026-11-29.
    check_now = "2026-11-29T12:00:00+00:00"
    assert has_recent_post(db, "h1", days=14, now=check_now) is True
    assert has_recent_post(db, "unknown", days=14, now=check_now) is False


def test_has_recent_post_ignores_expired_hashes(db):
    old = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    save_post(db, topic_hash="old", status="published", published_at=old)
    assert has_recent_post(db, "old", days=14) is False


def test_has_recent_post_accepts_zulu_timestamps(db):
    save_post(
        db,
        topic_hash="zulu",
        status="published",
        published_at="2026-11-29T10:00:00Z",
    )
    assert has_recent_post(db, "zulu", days=14, now="2026-11-29T12:00:00+00:00") is True


def test_has_recent_post_matches_content_hash(db):
    save_post(db, topic_hash="topic", content_hash="body", status="published")
    assert has_recent_post(db, "different-topic", days=14, content_hash="body") is True
    assert has_recent_post(db, "different-topic", days=14, content_hash="other") is False


def test_save_post_allows_topic_reuse_after_dedupe_window(db):
    old = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    original = save_post(
        db, topic_hash="reusable", status="published", published_at=old
    )
    reused = save_post(db, topic_hash="reusable", status="draft")
    assert reused != original
    assert db.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 2


def test_save_post_can_disable_dedupe_for_an_explicit_window(db):
    original = save_post(db, topic_hash="forced", status="published")
    reused = save_post(db, topic_hash="forced", status="draft", dedupe_days=0)
    assert reused != original


def test_save_post_accepts_draft_and_records_defaults(db):
    draft = PostDraft(
        text="A free AI tip",
        topic_hash="topic-2",
        content_hash="body-2",
        source_url="https://example.com/news",
        topic="Free AI tools",
    )
    post_id = save_post(db, draft=draft, status=RunStatus.OK, dry_run=False)
    row = db.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    assert row["topic_hash"] == "topic-2"
    assert row["content_hash"] == "body-2"
    assert row["draft_text"] == "A free AI tip"
    assert row["source_url"] == "https://example.com/news"
    assert row["status"] == "ok"
    assert row["dry_run"] == 0
    assert datetime.fromisoformat(row["created_at"]).tzinfo is not None


def test_mark_post_published_records_url_and_timestamp(db):
    post_id = save_post(db, topic_hash="t3", status="draft")
    mark_post_published(
        db,
        post_id,
        published_url="https://facebook.com/posts/3",
        published_at="2026-11-29T11:00:00+00:00",
    )
    row = db.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    assert row["status"] == "published"
    assert row["published_url"] == "https://facebook.com/posts/3"
    assert row["published_at"] == "2026-11-29T11:00:00+00:00"


def test_mark_post_published_dry_run_has_no_public_url(db):
    post_id = save_post(db, topic_hash="t4", status="draft", dry_run=True)
    mark_post_published(
        db,
        post_id,
        published_url="https://facebook.com/posts/4",
        dry_run=True,
    )
    row = db.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    assert row["status"] == "dry_run"
    assert row["published_url"] == ""
    assert row["published_at"] is None


def test_get_recent_published_posts_orders_and_limits(db):
    save_post(
        db,
        topic_hash="older",
        draft_text="older draft",
        status="published",
        published_at="2026-11-28T10:00:00+00:00",
    )
    save_post(
        db,
        topic_hash="newer",
        draft_text="newer draft",
        status="published",
        published_at="2026-11-29T10:00:00+00:00",
    )
    save_post(
        db, topic_hash="draft-only", draft_text="not posted", status="draft"
    )
    posts = get_recent_published_posts(db, limit=10)
    assert [row["topic_hash"] for row in posts] == ["newer", "older"]
    assert get_recent_published_posts(db, limit=1)[0]["topic_hash"] == "newer"


def test_mark_comment_replied_live_and_dry_run(db):
    live_id = save_comment(db, fingerprint="live", text="Nice")
    mark_comment_replied(
        db, live_id, reply_text="Thanks!", replied_at="2026-11-29T12:00:00+00:00"
    )
    live = db.execute("SELECT * FROM comments WHERE id = ?", (live_id,)).fetchone()
    assert live["status"] == "replied"
    assert live["reply_text"] == "Thanks!"
    assert live["replied_at"] == "2026-11-29T12:00:00+00:00"

    dry_id = save_comment(db, fingerprint="dry", text="Nice")
    mark_comment_replied(db, dry_id, reply_text="Thanks!", dry_run=True)
    dry = db.execute("SELECT * FROM comments WHERE id = ?", (dry_id,)).fetchone()
    assert dry["status"] == "dry_run"
    assert dry["reply_text"] == "Thanks!"
    assert dry["replied_at"] is None


def test_run_records_start_and_end(db):
    started = "2026-11-29T09:00:00+00:00"
    run_id = record_run_start(db, JobType.POST, started)
    row = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    assert row["job_type"] == "post"
    assert row["started_at"] == started
    assert row["ended_at"] is None

    summary = {"published": 1, "skipped": 2}
    record_run_end(
        db,
        run_id,
        status=RunStatus.DRY_RUN,
        summary=summary,
        error=None,
    )
    ended = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    assert ended["status"] == "dry_run"
    assert ended["ended_at"]
    assert json.loads(ended["summary_json"]) == summary
    assert ended["error"] is None


def test_run_records_error(db):
    run_id = record_run_start(db, "comments", "2026-11-29T09:00:00+00:00")
    record_run_end(db, run_id, RunStatus.ERROR, {"replies": 0}, error="boom")
    row = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    assert row["status"] == "error"
    assert row["error"] == "boom"


def test_run_end_accepts_error_positionally(db):
    """Pinned contract: record_run_end(db, run_id, status, summary, error)."""

    run_id = record_run_start(db, JobType.COMMENTS, "2026-11-29T09:00:00+00:00")
    record_run_end(db, run_id, RunStatus.ERROR, {"replies": 0}, "selector missing")
    row = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    assert row["status"] == "error"
    assert json.loads(row["summary_json"]) == {"replies": 0}
    assert row["error"] == "selector missing"


def test_attention_record_lifecycle(db):
    attention_id = create_attention(
        db,
        kind=AttentionKind.CHECKPOINT,
        message="Facebook checkpoint detected",
        details={"url": "https://facebook.com/checkpoint/"},
        severity=AttentionSeverity.CRITICAL,
        job_type=JobType.COMMENTS,
    )
    open_items = list_open_attention(db)
    assert len(open_items) == 1
    item = open_items[0]
    assert item["id"] == attention_id
    assert item["kind"] == "checkpoint"
    assert item["severity"] == "critical"
    assert item["job_type"] == "comments"
    assert json.loads(item["details_json"])["url"].endswith("/checkpoint/")
    assert item["resolved_at"] is None

    resolve_attention(db, attention_id)
    assert list_open_attention(db) == []


def test_attention_accepts_plain_strings(db):
    attention_id = create_attention(
        db, kind="login_required", message="Login required", details="check .env"
    )
    item = list_open_attention(db)[0]
    assert item["id"] == attention_id
    assert item["kind"] == "login_required"
    assert json.loads(item["details_json"]) == "check .env"


def test_helpers_accept_path_instead_of_connection(db_path):
    init_db(db_path)
    post_id = save_post(db_path, topic_hash="path-post", status="published")
    assert has_recent_post(db_path, "path-post", days=14) is True
    assert get_recent_published_posts(db_path, limit=1)[0]["id"] == post_id

    comment_id = save_comment(db_path, fingerprint="path-comment", text="Hi")
    assert comment_seen(db_path, "path-comment") is True
    assert mark_comment_replied(db_path, comment_id, "Thanks!") is True
    assert mark_post_published(db_path, post_id, "https://example.com/post") is True

    run_id = record_run_start(db_path, JobType.POST, "2026-11-29T09:00:00+00:00")
    assert record_run_end(db_path, run_id, RunStatus.OK, {"published": 1}) is True

    attention_id = create_attention(db_path, "page_missing", "Page not found")
    assert [item["id"] for item in list_open_attention(db_path)] == [attention_id]
    assert resolve_attention(db_path, attention_id) is True
    assert list_open_attention(db_path) == []
