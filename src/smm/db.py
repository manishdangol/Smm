"""Durable local state for posts, comments, runs, and attention items.

The module owns all SQLite access. Every helper accepts either an open
``sqlite3.Connection`` (the normal case inside a job) or a path-like object, in
which case a short-lived connection is opened for that call.

Conventions
-----------
* Timestamps are ISO-8601 strings in UTC (``+00:00``). Naive strings are read
  as UTC so data written by older runs stays comparable.
* ``dry_run=True`` records a draft/action without any public URL or timestamp:
  it must never look like a real publish or reply in the database.
* Dedupe is enforced both in queries (``has_recent_post``, ``comment_seen``)
  and at the storage layer: a repeated fingerprint, or a topic/content hash
  inside the dedupe window, resolves to the existing row instead of inserting
  a second public action.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Any

from smm.models import (
    AttentionSeverity,
    CommentCandidate,
    CommentStatus,
    PostDraft,
    PostStatus,
    ReplyDecision,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    scheduled_slot TEXT NOT NULL DEFAULT '',
    topic TEXT NOT NULL DEFAULT '',
    source_url TEXT NOT NULL DEFAULT '',
    topic_hash TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT '',
    draft_text TEXT NOT NULL DEFAULT '',
    published_url TEXT NOT NULL DEFAULT '',
    published_at TEXT,
    status TEXT NOT NULL DEFAULT 'draft',
    dry_run INTEGER NOT NULL DEFAULT 1,
    error TEXT
);

CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint TEXT NOT NULL DEFAULT '',
    post_url TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    seen_at TEXT NOT NULL,
    classification TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.0,
    reply_text TEXT NOT NULL DEFAULT '',
    replied_at TEXT,
    status TEXT NOT NULL DEFAULT 'seen',
    dry_run INTEGER NOT NULL DEFAULT 1,
    error TEXT
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_type TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    summary_json TEXT NOT NULL DEFAULT '{}',
    error TEXT
);

CREATE TABLE IF NOT EXISTS attention (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    job_type TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'warning',
    message TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    resolved_at TEXT
);

-- Empty fingerprints are allowed (a comment may not expose an ID), but real
-- fingerprints are unique so a comment can never be replied to twice.
CREATE UNIQUE INDEX IF NOT EXISTS idx_comments_fingerprint
    ON comments(fingerprint) WHERE fingerprint <> '';
CREATE INDEX IF NOT EXISTS idx_posts_topic_hash ON posts(topic_hash);
CREATE INDEX IF NOT EXISTS idx_posts_content_hash ON posts(content_hash);
CREATE INDEX IF NOT EXISTS idx_posts_status_created ON posts(status, created_at);
CREATE INDEX IF NOT EXISTS idx_posts_published_at ON posts(published_at);
CREATE INDEX IF NOT EXISTS idx_comments_seen_at ON comments(seen_at);
CREATE INDEX IF NOT EXISTS idx_comments_post_url ON comments(post_url);
CREATE INDEX IF NOT EXISTS idx_runs_job_started ON runs(job_type, started_at);
CREATE INDEX IF NOT EXISTS idx_attention_open ON attention(resolved_at, created_at);
"""


def init_db(path: str | Path) -> sqlite3.Connection:
    """Create the schema (idempotently) and return an open connection.

    The parent directory is created on demand so a fresh ``data/`` directory
    works without a separate setup step.
    """

    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    try:
        connection.executescript(SCHEMA)
        connection.commit()
    except Exception:
        connection.close()
        raise
    return connection


@contextmanager
def _connection(db: sqlite3.Connection | str | Path, *, write: bool = True) -> Iterator[sqlite3.Connection]:
    """Borrow an existing connection or open/close a transient one."""

    owns_connection = not isinstance(db, sqlite3.Connection)
    connection = sqlite3.connect(str(db)) if owns_connection else db
    connection.row_factory = sqlite3.Row
    try:
        yield connection
        if write:
            connection.commit()
    except Exception:
        if write:
            connection.rollback()
        raise
    finally:
        if owns_connection:
            connection.close()


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _text(value: object, default: str = "") -> str:
    if value is None:
        return default
    if isinstance(value, Enum):
        return str(value.value)
    return str(value)


def _json(value: object | None) -> str:
    """Always store valid JSON, including for plain string messages/details."""

    return json.dumps({} if value is None else value, ensure_ascii=False, default=str)


def _parse_iso(value: object | None) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _resolve_now(now: object | None) -> datetime:
    return _parse_iso(now) or datetime.now(UTC)


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


def record_run_start(
    db: sqlite3.Connection | str | Path,
    job_type: object,
    started_at: object | None = None,
) -> int:
    """Insert a run row and return its id."""

    with _connection(db) as connection:
        cursor = connection.execute(
            "INSERT INTO runs (job_type, started_at, status) VALUES (?, ?, ?)",
            (_text(job_type), _text(started_at) or _now_iso(), "running"),
        )
        return int(cursor.lastrowid)


def record_run_end(
    db: sqlite3.Connection | str | Path,
    run_id: int,
    status: object,
    summary: object = None,
    error: str | None = None,
    ended_at: object | None = None,
) -> bool:
    """Close out a run with its status, JSON summary, and optional error."""

    with _connection(db) as connection:
        cursor = connection.execute(
            """UPDATE runs
               SET ended_at = ?, status = ?, summary_json = ?, error = ?
               WHERE id = ?""",
            (
                _text(ended_at) or _now_iso(),
                _text(status),
                _json(summary),
                error,
                run_id,
            ),
        )
        return cursor.rowcount > 0


# ---------------------------------------------------------------------------
# Posts and topic/content dedupe
# ---------------------------------------------------------------------------


def save_post(
    db: sqlite3.Connection | str | Path,
    draft: PostDraft | None = None,
    *,
    topic_hash: str | None = None,
    content_hash: str | None = None,
    topic: str = "",
    source_url: str = "",
    scheduled_slot: str = "",
    draft_text: str | None = None,
    text: str | None = None,
    status: object = PostStatus.DRAFT,
    published_url: str = "",
    published_at: object | None = None,
    dry_run: bool = True,
    created_at: object | None = None,
    error: str | None = None,
    dedupe_days: int = 14,
    now: object | None = None,
) -> int:
    """Store a post draft/result and return its id.

    A ``PostDraft`` supplies topic/content hashes, source, topic, and text;
    explicit keyword arguments override it. Reusing a topic/content hash
    *within ``dedupe_days``* returns that row's id instead of creating a second
    record, so reruns cannot queue a duplicate public action. Once the window
    has passed, the topic can be used again as a new row.
    """

    if draft is not None:
        topic_hash = topic_hash if topic_hash is not None else draft.topic_hash
        content_hash = content_hash if content_hash is not None else draft.content_hash
        source_url = source_url or draft.source_url
        topic = topic or draft.topic
        draft_text = draft_text or draft.text

    values = (
        _text(created_at) or _now_iso(),
        _text(scheduled_slot),
        _text(topic),
        _text(source_url),
        _text(topic_hash),
        _text(content_hash),
        _text(draft_text if draft_text is not None else text),
        _text(published_url),
        _text(published_at) or None,
        _text(status),
        int(bool(dry_run)),
        error,
    )

    cutoff = _resolve_now(now) - timedelta(days=dedupe_days) if dedupe_days > 0 else None
    with _connection(db) as connection:
        if cutoff is not None:
            for column, candidate in (
                ("topic_hash", topic_hash),
                ("content_hash", content_hash),
            ):
                if not candidate:
                    continue
                rows = connection.execute(
                    f"SELECT id, created_at, published_at FROM posts "
                    f"WHERE {column} = ? ORDER BY id DESC LIMIT 500",
                    (str(candidate),),
                ).fetchall()
                for row in rows:
                    stamp = _parse_iso(row["published_at"]) or _parse_iso(
                        row["created_at"]
                    )
                    if stamp is None or stamp >= cutoff:
                        return int(row["id"])

        cursor = connection.execute(
            """INSERT INTO posts (
                   created_at, scheduled_slot, topic, source_url, topic_hash,
                   content_hash, draft_text, published_url, published_at,
                   status, dry_run, error
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            values,
        )
        return int(cursor.lastrowid)


def mark_post_published(
    db: sqlite3.Connection | str | Path,
    post_id: int,
    published_url: str = "",
    published_at: object | None = None,
    *,
    status: object | None = None,
    dry_run: bool = False,
    error: str | None = None,
) -> bool:
    """Mark a post as published, or as dry-run without public markers.

    In dry-run mode ``published_url`` and ``published_at`` are deliberately not
    recorded, so a dry-run row can never be mistaken for a live publication.
    """

    if dry_run:
        new_status = _text(status or PostStatus.DRY_RUN)
        public_url = ""
        public_timestamp = None
    else:
        new_status = _text(status or PostStatus.PUBLISHED)
        public_url = _text(published_url)
        public_timestamp = _text(published_at) or _now_iso()

    with _connection(db) as connection:
        cursor = connection.execute(
            """UPDATE posts
               SET status = ?, published_url = ?, published_at = ?, dry_run = ?,
                   error = ?
               WHERE id = ?""",
            (new_status, public_url, public_timestamp, int(bool(dry_run)), error, post_id),
        )
        return cursor.rowcount > 0


def has_recent_post(
    db: sqlite3.Connection | str | Path,
    topic_hash: str,
    days: int = 14,
    *,
    content_hash: str | None = None,
    now: object | None = None,
) -> bool:
    """True when a topic (or content) hash was used within ``days`` days."""

    clauses: list[str] = []
    params: list[str] = []
    if topic_hash:
        clauses.append("topic_hash = ?")
        params.append(str(topic_hash))
    if content_hash:
        clauses.append("content_hash = ?")
        params.append(str(content_hash))
    if not clauses:
        return False

    cutoff = _resolve_now(now) - timedelta(days=days)
    sql = (
        "SELECT created_at, published_at FROM posts "
        f"WHERE {' OR '.join(clauses)} ORDER BY id DESC LIMIT 500"
    )
    with _connection(db, write=False) as connection:
        rows = connection.execute(sql, params).fetchall()

    for row in rows:
        stamp = _parse_iso(row["published_at"]) or _parse_iso(row["created_at"])
        # Unparseable timestamps are treated as recent rather than risking a
        # duplicate public action.
        if stamp is None or stamp >= cutoff:
            return True
    return False


def get_recent_published_posts(
    db: sqlite3.Connection | str | Path,
    limit: int = 10,
    *,
    include_dry_run: bool = True,
) -> list[sqlite3.Row]:
    """Return the newest published posts (plus dry-run drafts by default).

    They are ordered by publication time, falling back to creation time for
    dry-run records. The caller can read ``draft_text``/``topic_hash`` to build
    the recent-content context for the next generation run.
    """

    statuses = ("published",) if not include_dry_run else ("published", "dry_run")
    placeholders = ", ".join("?" for _ in statuses)
    sql = (
        "SELECT * FROM posts "
        f"WHERE status IN ({placeholders}) "
        "ORDER BY COALESCE(published_at, created_at) DESC, id DESC LIMIT ?"
    )
    with _connection(db, write=False) as connection:
        return list(connection.execute(sql, (*statuses, limit)).fetchall())


# ---------------------------------------------------------------------------
# Comments and fingerprint dedupe
# ---------------------------------------------------------------------------


def comment_seen(db: sqlite3.Connection | str | Path, fingerprint: str) -> bool:
    """True when this comment fingerprint has already been stored."""

    if not fingerprint:
        return False
    with _connection(db, write=False) as connection:
        row = connection.execute(
            "SELECT 1 FROM comments WHERE fingerprint = ? LIMIT 1",
            (str(fingerprint),),
        ).fetchone()
    return row is not None


def save_comment(
    db: sqlite3.Connection | str | Path,
    comment: CommentCandidate | None = None,
    decision: ReplyDecision | None = None,
    *,
    fingerprint: str | None = None,
    post_url: str = "",
    author: str = "",
    text: str | None = None,
    seen_at: object | None = None,
    classification: object = "",
    reason: str = "",
    confidence: float | None = None,
    reply_text: str = "",
    replied_at: object | None = None,
    status: object = CommentStatus.SEEN,
    dry_run: bool = True,
    error: str | None = None,
) -> int:
    """Store a seen comment and return its id.

    ``CommentCandidate`` and ``ReplyDecision`` can be passed instead of (or in
    addition to) individual fields. An already-seen fingerprint resolves to the
    existing row so the same comment is never replied to twice.
    """

    if comment is not None:
        fingerprint = fingerprint if fingerprint is not None else comment.fingerprint
        post_url = post_url or comment.post_url
        author = author or comment.author
        text = text if text is not None else comment.text
        seen_at = seen_at if seen_at is not None else comment.seen_at
    if decision is not None:
        if not classification:
            classification = decision.classification
        reason = reason or decision.reason
        if confidence is None:
            confidence = decision.confidence

    values = (
        _text(fingerprint),
        _text(post_url),
        _text(author),
        _text(text),
        _text(seen_at) or _now_iso(),
        _text(classification),
        _text(reason),
        float(confidence) if confidence is not None else 0.0,
        _text(reply_text),
        _text(replied_at) or None,
        _text(status),
        int(bool(dry_run)),
        error,
    )

    with _connection(db) as connection:
        if fingerprint:
            existing = connection.execute(
                "SELECT id FROM comments WHERE fingerprint = ? LIMIT 1",
                (str(fingerprint),),
            ).fetchone()
            if existing is not None:
                return int(existing["id"])

        cursor = connection.execute(
            """INSERT INTO comments (
                   fingerprint, post_url, author, text, seen_at, classification,
                   reason, confidence, reply_text, replied_at, status, dry_run, error
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            values,
        )
        return int(cursor.lastrowid)


def mark_comment_replied(
    db: sqlite3.Connection | str | Path,
    comment_id: int,
    reply_text: str = "",
    replied_at: object | None = None,
    *,
    status: object | None = None,
    dry_run: bool = False,
    error: str | None = None,
) -> bool:
    """Record a reply, or a dry-run draft without a public ``replied_at``."""

    if dry_run:
        new_status = _text(status or CommentStatus.DRY_RUN)
        public_timestamp = None
    else:
        new_status = _text(status or CommentStatus.REPLIED)
        public_timestamp = _text(replied_at) or _now_iso()

    with _connection(db) as connection:
        cursor = connection.execute(
            """UPDATE comments
               SET reply_text = ?, replied_at = ?, status = ?, dry_run = ?,
                   error = ?
               WHERE id = ?""",
            (
                _text(reply_text),
                public_timestamp,
                new_status,
                int(bool(dry_run)),
                error,
                comment_id,
            ),
        )
        return cursor.rowcount > 0


# ---------------------------------------------------------------------------
# Attention
# ---------------------------------------------------------------------------


def create_attention(
    db: sqlite3.Connection | str | Path,
    kind: object,
    message: str,
    *,
    details: object = None,
    severity: object = AttentionSeverity.WARNING,
    job_type: object | None = None,
    created_at: object | None = None,
) -> int:
    """Create a needs-attention item and return its id."""

    with _connection(db) as connection:
        cursor = connection.execute(
            """INSERT INTO attention (
                   created_at, job_type, kind, severity, message, details_json
               ) VALUES (?, ?, ?, ?, ?, ?)""",
            (
                _text(created_at) or _now_iso(),
                _text(job_type),
                _text(kind),
                _text(severity),
                _text(message),
                _json(details),
            ),
        )
        return int(cursor.lastrowid)


def list_open_attention(
    db: sqlite3.Connection | str | Path,
    *,
    limit: int | None = None,
) -> list[sqlite3.Row]:
    """Return unresolved attention items, newest first."""

    sql = (
        "SELECT * FROM attention WHERE resolved_at IS NULL "
        "ORDER BY created_at DESC, id DESC"
    )
    params: tuple[Any, ...] = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (limit,)
    with _connection(db, write=False) as connection:
        return list(connection.execute(sql, params).fetchall())


def resolve_attention(
    db: sqlite3.Connection | str | Path,
    attention_id: int,
    *,
    resolved_at: object | None = None,
) -> bool:
    """Resolve an attention item so it drops out of ``list_open_attention``."""

    with _connection(db) as connection:
        cursor = connection.execute(
            "UPDATE attention SET resolved_at = ? WHERE id = ?",
            (_text(resolved_at) or _now_iso(), attention_id),
        )
        return cursor.rowcount > 0
