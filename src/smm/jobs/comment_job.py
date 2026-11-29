"""Orchestration for one scheduled Facebook comment scan and reply run.

The job de-duplicates comments before classification, never drafts or submits a
reply for a flagged/skipped/uncertain decision, and stops the whole run on a
browser safety signal. Only ``browser.facebook_comments`` touches Facebook UI.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from smm.browser.facebook_comments import reply_to_comment, scan_recent_comments
from smm.browser.facebook_posts import FacebookFlowError
from smm.browser.selectors import SelectorNotFound, wait_errors
from smm.browser.session import (
    PageState,
    attention_kind_for_check,
    attention_kind_for_state,
    ensure_logged_in_and_page_access,
    inspect_page_state,
    launch_browser,
)
from smm.comments.classifier import classify_comment
from smm.comments.replier import draft_reply
from smm.config import Settings, load_settings
from smm.db import (
    comment_seen,
    get_recent_published_posts,
    init_db,
    mark_comment_replied,
    record_run_end,
    record_run_start,
    save_comment,
)
from smm.lock import acquire_job_lock
from smm.logging_utils import log_run_summary, run_logger
from smm.models import (
    AttentionKind,
    Classification,
    CommentStatus,
    JobType,
    RunResult,
    RunStatus,
)
from smm.notify import notify_attention

logger: logging.Logger = run_logger(__name__)

__all__ = ["run_comment_job"]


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


def run_comment_job(settings: Settings | None = None) -> RunResult:
    """Run one guarded comment scan and always release the browser and lock.

    Returns ``skipped_locked`` without touching the browser when another job
    holds the lock; otherwise returns ``needs_attention`` for a safety stop,
    ``error`` for an unexpected failure, or ``ok`` for a completed run.
    """

    active = settings if settings is not None else load_settings()
    started_at = _now_iso()
    counts = {
        "comments_scanned": 0,
        "already_seen": 0,
        "skipped_no_fingerprint": 0,
        "skipped": 0,
        "skipped_low_confidence": 0,
        "skipped_reply_cap": 0,
        "flagged": 0,
        "classification_failed": 0,
        "draft_failed": 0,
        "replies": 0,
        "dry_run_replies": 0,
        "reply_failed": 0,
        "attention_items": 0,
    }
    result = RunResult(
        status=RunStatus.OK,
        job_type=JobType.COMMENTS,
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
        logger.info("Comment job skipped: another job holds the lock")
        return result

    db: Any = None
    session: Any = None
    run_id: int | None = None
    try:
        db = init_db(active.db_path)
        run_id = record_run_start(db, JobType.COMMENTS, started_at)

        try:
            session = launch_browser(active)
            state = ensure_logged_in_and_page_access(session, active)
        except (SelectorNotFound, FacebookFlowError, *wait_errors()) as exc:
            kind = _flow_error_kind(exc, session, active)
            _alert(
                active,
                db,
                kind,
                f"Comment job stopped during browser preparation: {exc}",
                {"job_type": JobType.COMMENTS.value},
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
                f"Comment job stopped: Facebook page not ready ({state.value})",
                {"job_type": JobType.COMMENTS.value, "state": state.value},
                counts,
            )
            result.status = RunStatus.NEEDS_ATTENTION
            return result

        recent_rows = get_recent_published_posts(
            db, limit=max(1, int(active.recent_post_scan_count))
        )
        post_context = "\n".join(
            str(row["draft_text"] or "") for row in recent_rows if row["draft_text"]
        )

        try:
            comments = scan_recent_comments(session, active)
        except (SelectorNotFound, FacebookFlowError, *wait_errors()) as exc:
            kind = _flow_error_kind(exc, session, active)
            _alert(
                active,
                db,
                kind,
                f"Comment scan stopped safely: {exc}",
                {"job_type": JobType.COMMENTS.value},
                counts,
            )
            result.status = RunStatus.NEEDS_ATTENTION
            return result
        counts["comments_scanned"] = len(comments)

        replies_made = 0
        for comment in comments:
            if not comment.fingerprint:
                counts["skipped_no_fingerprint"] += 1
                continue
            if comment_seen(db, comment.fingerprint):
                counts["already_seen"] += 1
                continue

            try:
                decision = classify_comment(active, comment, post_context)
            except Exception as exc:  # noqa: BLE001 - never guess safety on a provider failure
                counts["classification_failed"] += 1
                save_comment(
                    db,
                    comment=comment,
                    status=CommentStatus.ERROR,
                    error=f"classification failed: {exc}",
                )
                _alert(
                    active,
                    db,
                    AttentionKind.JOB_ERROR,
                    f"Comment classification failed for {comment.fingerprint}: {exc}",
                    {"fingerprint": comment.fingerprint},
                    counts,
                )
                continue

            if decision.classification is Classification.FLAG:
                save_comment(
                    db,
                    comment=comment,
                    decision=decision,
                    status=CommentStatus.FLAGGED,
                )
                counts["flagged"] += 1
                _alert(
                    active,
                    db,
                    AttentionKind.FLAGGED_COMMENT,
                    f"Comment needs review ({decision.reason}): {comment.fingerprint}",
                    {
                        "fingerprint": comment.fingerprint,
                        "post_url": comment.post_url,
                        "reason": decision.reason,
                    },
                    counts,
                )
                continue

            if decision.classification is Classification.SKIP:
                save_comment(
                    db,
                    comment=comment,
                    decision=decision,
                    status=CommentStatus.SKIPPED,
                )
                counts["skipped"] += 1
                continue

            if decision.classification is not Classification.REPLY:
                save_comment(
                    db,
                    comment=comment,
                    decision=decision,
                    status=CommentStatus.FLAGGED,
                    reason=f"unknown classification: {decision.classification}",
                )
                counts["flagged"] += 1
                _alert(
                    active,
                    db,
                    AttentionKind.FLAGGED_COMMENT,
                    f"Comment has unknown classification: {comment.fingerprint}",
                    {"fingerprint": comment.fingerprint, "reason": str(decision.classification)},
                    counts,
                )
                continue

            if decision.confidence < active.min_reply_confidence:
                save_comment(
                    db,
                    comment=comment,
                    decision=decision,
                    status=CommentStatus.SKIPPED,
                    reason=f"low confidence: {decision.reason}",
                )
                counts["skipped_low_confidence"] += 1
                continue

            if replies_made >= active.max_replies_per_run:
                counts["skipped_reply_cap"] += 1
                continue

            try:
                reply_text = draft_reply(active, comment, post_context, decision)
            except ValueError as exc:
                save_comment(
                    db,
                    comment=comment,
                    decision=decision,
                    status=CommentStatus.FLAGGED,
                    reason=f"reply draft rejected: {exc}",
                )
                counts["flagged"] += 1
                _alert(
                    active,
                    db,
                    AttentionKind.FLAGGED_COMMENT,
                    f"Reply draft rejected for {comment.fingerprint}: {exc}",
                    {"fingerprint": comment.fingerprint, "reason": str(exc)},
                    counts,
                )
                continue

            # Claim the fingerprint before the public action. An unresolved
            # SEEN row is caught by comment_seen on the next scan, so a crash
            # or DB failure after submit cannot reply to the same comment twice.
            comment_id = save_comment(
                db,
                comment=comment,
                decision=decision,
                status=CommentStatus.SEEN,
            )
            try:
                reply = reply_to_comment(session, active, comment, reply_text)
            except (SelectorNotFound, FacebookFlowError, *wait_errors()) as exc:
                mark_comment_replied(
                    db,
                    comment_id,
                    status=CommentStatus.ERROR,
                    dry_run=True,
                    error=str(exc),
                )
                kind = _flow_error_kind(exc, session, active)
                _alert(
                    active,
                    db,
                    kind,
                    f"Comment reply stopped safely for {comment.fingerprint}: {exc}",
                    {"fingerprint": comment.fingerprint},
                    counts,
                )
                result.status = RunStatus.NEEDS_ATTENTION
                break

            replies_made += 1
            if reply.status is CommentStatus.DRY_RUN:
                mark_comment_replied(
                    db,
                    comment_id,
                    reply_text=reply_text,
                    status=CommentStatus.DRY_RUN,
                    dry_run=True,
                )
                counts["dry_run_replies"] += 1
            elif reply.status is CommentStatus.REPLIED:
                mark_comment_replied(
                    db,
                    comment_id,
                    reply_text=reply_text,
                    replied_at=_now_iso(),
                    status=CommentStatus.REPLIED,
                    dry_run=False,
                )
                counts["replies"] += 1
            else:
                error_detail = reply.error or reply.status.value
                mark_comment_replied(
                    db,
                    comment_id,
                    reply_text=reply_text,
                    status=CommentStatus.ERROR,
                    dry_run=True,
                    error=error_detail,
                )
                counts["reply_failed"] += 1
                _alert(
                    active,
                    db,
                    AttentionKind.JOB_ERROR,
                    f"Reply failed for {comment.fingerprint}: {error_detail}",
                    {"fingerprint": comment.fingerprint, "error": error_detail},
                    counts,
                )
                result.status = RunStatus.NEEDS_ATTENTION
                break

        return result
    except Exception as exc:
        logger.exception("Comment job failed unexpectedly")
        result.status = RunStatus.ERROR
        result.error = f"{type(exc).__name__}: {exc}"
        if db is not None:
            try:
                _alert(
                    active,
                    db,
                    AttentionKind.JOB_ERROR,
                    f"Comment job error: {result.error}",
                    {"job_type": JobType.COMMENTS.value},
                    counts,
                )
            except Exception:
                logger.exception("Could not record comment job error attention")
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
                logger.exception("Could not close out comment run record")
        if db is not None:
            try:
                db.close()
            except Exception:
                logger.debug("Could not close database connection", exc_info=True)
        try:
            handle.release()
        except Exception:
            logger.warning("Could not release comment job lock", exc_info=True)
        log_run_summary(
            logger,
            job_type=JobType.COMMENTS.value,
            run_id=run_id,
            status=result.status.value,
            summary={"counts": counts},
            error=result.error,
        )
