"""Logging utilities for local job runs."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class JsonFormatter(logging.Formatter):
    """Simple JSON formatter for structured run summaries."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="seconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in ("job_type", "run_id", "status", "summary", "error"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(
    *,
    logs_dir: str | Path = "logs",
    level: int = logging.INFO,
    console: bool = True,
) -> Path:
    """Configure root logging with timestamped file and optional console output.

    Returns the log file path created for this process invocation.
    """

    logs_path = Path(logs_dir)
    logs_path.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    log_file = logs_path / f"smm-{ts}.log"

    root = logging.getLogger()
    root.setLevel(level)

    # Avoid duplicate handlers when configure_logging is called repeatedly in tests.
    for handler in list(root.handlers):
        root.removeHandler(handler)
        try:
            handler.close()
        except OSError:
            logging.getLogger(__name__).debug("Failed to close log handler", exc_info=True)

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root.addHandler(file_handler)

    if console:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(
            logging.Formatter("%(levelname)s %(name)s: %(message)s")
        )
        root.addHandler(console_handler)

    # A dedicated JSON summary logger file can be useful, but keep core logging simple
    # and include JSON helper below for run summaries.
    logging.getLogger(__name__).debug("Logging configured: %s", log_file)
    return log_file


def run_logger(name: str = "smm.run") -> logging.Logger:
    return logging.getLogger(name)


def log_run_summary(
    logger: logging.Logger,
    *,
    job_type: str,
    run_id: int | None,
    status: str,
    summary: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    """Emit a JSON-friendly run summary line."""

    payload = {
        "job_type": job_type,
        "run_id": run_id,
        "status": status,
        "summary": summary or {},
        "error": error,
    }
    logger.info("run_summary %s", json.dumps(payload, ensure_ascii=False, default=str), extra=payload)
