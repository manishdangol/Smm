"""Needs-attention persistence and Windows desktop notification."""

from __future__ import annotations

import json
import logging
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from smm.db import create_attention

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _normalize_details(details: Any) -> dict[str, Any]:
    if details is None:
        return {}
    if isinstance(details, dict):
        return dict(details)
    return {"value": details}


def write_attention_file(path: str | Path, item: dict[str, Any]) -> Path:
    """Write/update a JSON attention file for operator visibility.

    The file stores a list of items under `items`, newest first. This gives a
    simple local artifact in addition to SQLite attention rows.
    """

    file_path = Path(path)
    file_path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {"items": []}
    if file_path.exists():
        try:
            existing = json.loads(file_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and isinstance(existing.get("items"), list):
                payload = existing
            elif isinstance(existing, list):
                payload = {"items": existing}
            elif isinstance(existing, dict):
                # Tolerate older/simpler single-object shape.
                payload = {"items": [existing]}
        except Exception as exc:  # noqa: BLE001 - corrupt attention file must not crash jobs
            logger.warning(
                "Could not read attention file %s (%s); overwriting with fresh list",
                file_path,
                exc,
            )
            payload = {"items": []}

    items = [i for i in payload.get("items", []) if isinstance(i, dict)]
    items.insert(0, item)
    payload["items"] = items[:200]
    payload["updated_at"] = item.get("created_at") or _now_iso()
    file_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return file_path


def send_windows_notification(title: str, message: str) -> bool:
    """Best-effort Windows desktop notification.

    Tries winotify if installed, then falls back to a PowerShell toast script.
    Returns True if a notification mechanism was invoked successfully, False if
    not available. Exceptions should be caught by callers.
    """

    # First try winotify (declared dependency; may still be unavailable at runtime).
    try:
        from winotify import Notification  # type: ignore

        toast = Notification(app_id="SMM", title=title, msg=message, duration="short")
        toast.show()
        return True
    except Exception:
        logger.debug("winotify notification unavailable/failed; trying PowerShell", exc_info=True)

    # Fallback: PowerShell BurntToast-style native toast via WinRT APIs.
    # Keep it simple and non-interactive; failure is non-fatal.
    ps_title = title.replace("'", "''")
    ps_message = message.replace("'", "''")
    script = f"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$textNodes = $template.GetElementsByTagName('text')
$textNodes.Item(0).AppendChild($template.CreateTextNode('{ps_title}')) > $null
$textNodes.Item(1).AppendChild($template.CreateTextNode('{ps_message}')) > $null
$toast = [Windows.UI.Notifications.ToastNotification]::new($template)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('SMM').Show($toast)
"""
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"PowerShell toast failed: {completed.stderr.strip() or completed.stdout.strip()}"
        )
    return True


def notify_attention(
    settings: Any,
    db: Any,
    kind: Any,
    message: str,
    details: Any = None,
) -> int | None:
    """Record an attention item and attempt desktop notification.

    This function must never crash jobs: all notification failures are caught
    and logged. DB/file recording is attempted best-effort; returns attention id
    when DB write succeeds, else None.
    """

    created_at = _now_iso()
    normalized_details = _normalize_details(details)
    attention_id: int | None = None
    try:
        attention_id = create_attention(
            db,
            kind=kind,
            message=message,
            details=normalized_details,
            created_at=created_at,
        )
    except Exception:
        logger.exception("Failed to create attention record for kind=%s", kind)

    item = {
        "id": attention_id,
        "created_at": created_at,
        "kind": str(getattr(kind, "value", kind)),
        "message": str(message),
        "details": normalized_details,
    }

    attention_file = getattr(settings, "attention_file", None)
    if attention_file:
        try:
            write_attention_file(attention_file, item)
        except Exception:
            logger.exception("Failed to write attention file %s", attention_file)

    enabled = bool(getattr(settings, "notifications_enabled", True))
    if enabled:
        title = f"SMM attention: {item['kind']}"
        try:
            send_windows_notification(title=title, message=str(message))
        except Exception:
            logger.exception("Windows notification failed for kind=%s", kind)
    else:
        logger.info("Notifications disabled; attention recorded: %s", item["kind"])

    logger.warning("Needs attention [%s]: %s | details=%s", item["kind"], message, normalized_details)
    return attention_id
