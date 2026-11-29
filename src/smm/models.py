"""Shared enums and lightweight data shapes used across jobs and browser flows."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class JobType(str, Enum):
    POST = "post"
    COMMENTS = "comments"


class RunStatus(str, Enum):
    OK = "ok"
    DRY_RUN = "dry_run"
    SKIPPED_LOCKED = "skipped_locked"
    NEEDS_ATTENTION = "needs_attention"
    ERROR = "error"


class Classification(str, Enum):
    REPLY = "reply"
    SKIP = "skip"
    FLAG = "flag"


class AttentionKind(str, Enum):
    LOGIN_REQUIRED = "login_required"
    SESSION_EXPIRED = "session_expired"
    CHECKPOINT = "checkpoint"
    CAPTCHA = "captcha"
    PAGE_MISSING = "page_missing"
    ADMIN_REQUIRED = "admin_required"
    SELECTOR_NOT_FOUND = "selector_not_found"
    FLAGGED_COMMENT = "flagged_comment"
    PUBLISH_FAILED = "publish_failed"
    JOB_ERROR = "job_error"


class AttentionSeverity(str, Enum):
    """How urgently an attention item needs owner review."""

    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class PostStatus(str, Enum):
    """Persistent state of a drafted or published post."""

    DRAFT = "draft"
    DRY_RUN = "dry_run"
    PUBLISHED = "published"
    SKIPPED = "skipped"
    ERROR = "error"


class CommentStatus(str, Enum):
    """Persistent state of a seen, replied, or flagged comment."""

    SEEN = "seen"
    REPLIED = "replied"
    DRY_RUN = "dry_run"
    SKIPPED = "skipped"
    FLAGGED = "flagged"
    ERROR = "error"


@dataclass(slots=True)
class PostDraft:
    """A guarded AI-generated post, ready for dry-run or live publication."""

    text: str
    topic_hash: str
    content_hash: str
    source_url: str = ""
    topic: str = ""
    safety_notes: list[str] = field(default_factory=list)


@dataclass(slots=True)
class TopicCandidate:
    """A normalized, deduplicated topic discovered from a public source."""

    title: str
    summary: str = ""
    source_url: str = ""
    source_name: str = ""
    published_at: str = ""
    topic_hash: str = ""


@dataclass(slots=True)
class CommentCandidate:
    """A visible Facebook comment being considered for a reply."""

    text: str
    fingerprint: str = ""
    post_url: str = ""
    author: str = ""
    permalink: str = ""
    lang: str = "en"
    seen_at: str = ""

    @property
    def language(self) -> str:
        return self.lang


@dataclass(slots=True)
class ReplyDecision:
    """Classification result for one comment, with an audit trail."""

    classification: Classification
    confidence: float = 1.0
    reason: str = ""
    language: str = "en"

    def __post_init__(self) -> None:
        if isinstance(self.classification, str):
            self.classification = Classification(self.classification)


@dataclass(slots=True)
class PublishResult:
    """Outcome of one post publish attempt.

    ``status`` accepts a string (for example ``"dry_run"``) and is normalized
    to ``PostStatus``. Public URL/ID stay empty for dry runs so no dry-run
    record can be mistaken for a real publication.
    """

    status: PostStatus = PostStatus.DRAFT
    post_url: str = ""
    post_id: str = ""
    error: str | None = None
    details: dict[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if isinstance(self.status, str):
            self.status = PostStatus(self.status)


@dataclass(slots=True)
class ReplyResult:
    """Outcome of one public comment reply attempt.

    ``status`` is normalized to ``CommentStatus``. Dry runs leave the public
    URL/ID empty, matching the database's dry-run convention.
    """

    status: CommentStatus = CommentStatus.SEEN
    reply_url: str = ""
    comment_id: str = ""
    error: str | None = None
    details: dict[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if isinstance(self.status, str):
            self.status = CommentStatus(self.status)


@dataclass(slots=True)
class RunResult:
    """Outcome of a scheduled job run."""

    status: RunStatus = RunStatus.OK
    job_type: JobType | None = None
    counts: dict[str, int] = field(default_factory=dict)
    error: str | None = None
    summary: dict[str, object] = field(default_factory=dict)
    started_at: str | None = None
    ended_at: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.status, str):
            self.status = RunStatus(self.status)
        if isinstance(self.job_type, str):
            self.job_type = JobType(self.job_type)
