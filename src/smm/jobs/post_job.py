"""Orchestration for one scheduled Facebook post run.

The job owns the cross-process lock, run record, browser lifecycle, and attention
signal. It delegates all Facebook UI work to ``browser.facebook_posts`` and all
guardrails to ``content``; a safety stop never falls through to a publish call.
At most one post is attempted per invocation, so missed scheduler slots cannot
turn into a catch-up burst.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from smm.browser.facebook_posts import FacebookFlowError, publish_post
from smm.browser.selectors import SelectorNotFound, wait_errors
from smm.browser.session import (
    PageState,
    attention_kind_for_check,
    attention_kind_for_state,
    ensure_logged_in_and_page_access,
    inspect_page_state,
    launch_browser,
)
from smm.config import Settings, load_settings
from smm.content.generator import generate_post
from smm.content.sources import discover_topics
from smm.db import (
    get_recent_published_posts,
    has_recent_post,
    init_db,
    mark_post_published,
    record_run_end,
    record_run_start,
    save_post,
)
from smm.lock import acquire_job_lock
from smm.logging_utils import log_run_summary, run_logger
from smm.models import (
    AttentionKind,
    JobType,
    PostStatus,
    RunResult,
    RunStatus,
)
from smm.notify import notify_attention

logger: logging.Logger = run_logger(__name__)

__all__ = ["run_post_job"]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _alert(
    settings: Settings,
    db: Any,
    kind: AttentionKind,
    message: str,
    details: dict[str, object],
    counts: dict[str, int],
) -> None:
    """Record an attention item; ``notify_attention`` is itself non-throwing."""

    attention_id = notify_attention(settings, db, kind, message, details=details)
    if attention_id is not None:
        counts["attention_items"] += 1


def _page_not_ready_kind(state: PageState, session: Any, settings: Settings) -> AttentionKind:
    """Prefer the precise PageCheck mapping (CAPTCHA/admin/session expiry)."""

    if session is not None:
        try:
            check = inspect_page_state(session.page, settings)
            precise = attention_kind_for_check(check)
            if precise is not None:
                return precise
        except Exception:
            logger.debug("Could not re-inspect page state", exc_info=True)
    return attention_kind_for_state(state) or AttentionKind.JOB_ERROR


def _flow_error_kind(exc: BaseException, session: Any, settings: Settings) -> AttentionKind:
    if isinstance(exc, FacebookFlowError):
        if exc.page_state is not None and exc.page_state is not PageState.READY:
            return _page_not_ready_kind(exc.page_state, session, settings)
        return exc.attention_kind or AttentionKind.JOB_ERROR
    if isinstance(exc, SelectorNotFound):
        return AttentionKind.SELECTOR_NOT_FOUND
    return AttentionKind.JOB_ERROR


def run_post_job(settings: Settings | None = None) -> RunResult:
    """Run one guarded post job and always release the browser and lock.

    Returns ``skipped_locked`` without touching the browser when another job
    holds the lock; otherwise returns ``needs_attention`` for a safety stop,
    ``error`` for an unexpected failure, or ``ok`` for a completed run (dry-run
    posts are counted separately in ``counts``).
    """

    active = settings if settings is not None else load_settings()
    started_at = _now_iso()
    counts = {
        "topics_found": 0,
        "skipped_recent_topics": 0,
        "drafts_failed": 0,
        "skipped_duplicate_content": 0,
        "published_posts": 0,
        "dry_run_posts": 0,
        "failed_posts": 0,
        "attention_items": 0,
    }
    result = RunResult(
        status=RunStatus.OK,
        job_type=JobType.POST,
        counts=counts,
        started_at=started_at,
    )

    handle = acquire_job_lock(
        active.lock_path,
        timeout_s=active.lock_timeout_seconds,
        poll_s=active.lock_poll_seconds,
    )
    if handle is None:
        result.status = RunStatus.SKIPPED_LOCKED
        result.ended_at = _now_iso()
        logger.info("Post job skipped: another job holds the lock")
        return result

    db: Any = None
    session: Any = None
    run_id: int | None = None
    try:
        db = init_db(active.db_path)
        run_id = record_run_start(db, JobType.POST, started_at)

        try:
            session = launch_browser(active)
            state = ensure_logged_in_and_page_access(session, active)
        except (SelectorNotFound, FacebookFlowError, *wait_errors()) as exc:
            kind = _flow_error_kind(exc, session, active)
            _alert(
                active,
                db,
                kind,
                f"Post job stopped during browser preparation: {exc}",
                {"job_type": JobType.POST.value},
                counts,
            )
            result.status = RunStatus.NEEDS_ATTENTION
            return result
        if state is not PageState.READY:
            kind = _page_not_ready_kind(state, session, active)
            _alert(
                active,
                db,
                kind,
                f"Post job stopped: Facebook page not ready ({state.value})",
                {"job_type": JobType.POST.value, "state": state.value},
                counts,
            )
            result.status = RunStatus.NEEDS_ATTENTION
            return result

        recent_rows = get_recent_published_posts(
            db, limit=max(1, int(active.recent_post_scan_count))
        )
        recent_posts = [str(row["draft_text"] or "") for row in recent_rows]
        try:
            topics = discover_topics(active, db)
        except (SelectorNotFound, FacebookFlowError, *wait_errors()) as exc:
            kind = _flow_error_kind(exc, session, active)
            _alert(
                active,
                db,
                kind,
                f"Post job stopped during topic discovery: {exc}",
                {"job_type": JobType.POST.value},
                counts,
            )
            result.status = RunStatus.NEEDS_ATTENTION
            return result
        counts["topics_found"] = len(topics)

        for topic in topics:
            if topic.topic_hash and has_recent_post(
                db, topic.topic_hash, days=active.topic_dedupe_days
            ):
                counts["skipped_recent_topics"] += 1
                continue

            try:
                draft = generate_post(active, topic, recent_posts)
            except ValueError as exc:
                counts["drafts_failed"] += 1
                _alert(
                    active,
                    db,
                    AttentionKind.JOB_ERROR,
                    f"Post draft rejected for topic {topic.topic_hash or topic.title!r}: {exc}",
                    {"topic_hash": topic.topic_hash, "source_url": topic.source_url},
                    counts,
                )
                logger.warning("Post draft rejected: %s", exc)
                continue

            if draft.content_hash and has_recent_post(
                db,
                "",
                days=active.topic_dedupe_days,
                content_hash=draft.content_hash,
            ):
                counts["skipped_duplicate_content"] += 1
                continue

            # Claim the topic/content hashes before the public action. An
            # unresolved draft row is treated as seen by has_recent_post, so a
            # crash or DB failure after publish cannot repeat the same action.
            post_id = save_post(
                db,
                draft=draft,
                status=PostStatus.DRAFT,
                dry_run=True,
                dedupe_days=active.topic_dedupe_days,
            )
            try:
                publish = publish_post(session, active, draft)
            except (SelectorNotFound, FacebookFlowError, *wait_errors()) as exc:
                mark_post_published(
                    db,
                    post_id,
                    status=PostStatus.ERROR,
                    dry_run=True,
                    error=str(exc),
                )
                kind = _flow_error_kind(exc, session, active)
                _alert(
                    active,
                    db,
                    kind,
                    f"Post job stopped before publication: {exc}",
                    {"topic_hash": draft.topic_hash, "content_hash": draft.content_hash},
                    counts,
                )
                result.status = RunStatus.NEEDS_ATTENTION
                break

            status = publish.status
            if status is PostStatus.DRY_RUN:
                mark_post_published(db, post_id, status=PostStatus.DRY_RUN, dry_run=True)
                counts["dry_run_posts"] += 1
            elif status is PostStatus.PUBLISHED:
                mark_post_published(
                    db,
                    post_id,
                    published_url=publish.post_url,
                    published_at=_now_iso(),
                    dry_run=False,
                )
                counts["published_posts"] += 1
            else:
                error_detail = publish.error or f"publish returned {status.value}"
                mark_post_published(
                    db,
                    post_id,
                    status=PostStatus.ERROR,
                    dry_run=True,
                    error=error_detail,
                )
                counts["failed_posts"] += 1
                _alert(
                    active,
                    db,
                    AttentionKind.PUBLISH_FAILED,
                    f"Post publish returned {status.value}: {error_detail}",
                    {
                        "topic_hash": draft.topic_hash,
                        "content_hash": draft.content_hash,
                        "error": error_detail,
                    },
                    counts,
                )
                result.status = RunStatus.NEEDS_ATTENTION

            # One public action per run: never turn discovered topics into a
            # catch-up burst when a scheduler slot was missed.
            break

        return result
    except Exception as exc:
        logger.exception("Post job failed unexpectedly")
        result.status = RunStatus.ERROR
        result.error = f"{type(exc).__name__}: {exc}"
        if db is not None:
            try:
                _alert(
                    active,
                    db,
                    AttentionKind.JOB_ERROR,
                    f"Post job error: {result.error}",
                    {"job_type": JobType.POST.value},
                    counts,
                )
            except Exception:
                logger.exception("Could not record post job error attention")
        return result
    finally:
        result.ended_at = _now_iso()
        if session is not None:
            try:
                session.close()
            except Exception:
                logger.warning("Could not close browser session", exc_info=True)
        if run_id is not None and db is not None:
            try:
                record_run_end(
                    db,
                    run_id,
                    result.status.value,
                    summary={"counts": counts},
                    error=result.error,
                )
            except Exception:
                logger.exception("Could not close out post run record")
        if db is not None:
            try:
                db.close()
            except Exception:
                logger.debug("Could not close database connection", exc_info=True)
        try:
            handle.release()
        except Exception:
            logger.warning("Could not release post job lock", exc_info=True)
        log_run_summary(
            logger,
            job_type=JobType.POST.value,
            run_id=run_id,
            status=result.status.value,
            summary={"counts": counts},
            error=result.error,
        )
