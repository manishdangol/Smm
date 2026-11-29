"""Operator CLI for the local Facebook AI page manager.

Uses ``argparse`` so the documented ``smm <command>`` contract works without an
extra runtime dependency. Every command returns a process exit code: ``0`` for
success (including a clean locked skip) and ``1`` for configuration failures,
safety stops, or errored runs.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import subprocess
from collections.abc import Sequence
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from smm.browser.session import launch_browser
from smm.config import load_settings
from smm.db import init_db, list_open_attention
from smm.jobs.comment_job import run_comment_job
from smm.jobs.post_job import run_post_job
from smm.logging_utils import configure_logging
from smm.models import RunStatus

DEFAULT_POST_TIMES = "09:00,13:00,19:00"
DEFAULT_COMMENT_INTERVAL = 20
MIN_COMMENT_INTERVAL = 15
MAX_COMMENT_INTERVAL = 20
REQUIRED_TABLES = frozenset({"posts", "comments", "runs", "attention"})
REPO_ROOT = Path(__file__).resolve().parents[2]

__all__ = ["cli_main", "main", "playwright_status"]


def build_parser() -> argparse.ArgumentParser:
    """Build the documented subcommand parser (also used by ``--help``)."""

    parser = argparse.ArgumentParser(
        prog="smm",
        description="Local, dry-run-safe Facebook AI page manager (Windows).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("init-db", help="Create or verify the local SQLite database")
    subparsers.add_parser(
        "setup-login",
        help="Open a headed browser for manual Facebook login and page setup",
    )
    subparsers.add_parser("run-post", help="Run one guarded post job")
    subparsers.add_parser("run-comments", help="Run one guarded comment scan/reply job")
    subparsers.add_parser("doctor", help="Check local setup and safety defaults")
    install = subparsers.add_parser(
        "install-schedule", help="Register Windows Task Scheduler tasks"
    )
    install.add_argument(
        "--times",
        default=DEFAULT_POST_TIMES,
        metavar="HH:MM,HH:MM,HH:MM",
        help=f"Three daily post times (default: {DEFAULT_POST_TIMES})",
    )
    install.add_argument(
        "--comment-interval",
        type=int,
        default=DEFAULT_COMMENT_INTERVAL,
        metavar="MINUTES",
        help=(
            "Comment scan interval in minutes "
            f"({MIN_COMMENT_INTERVAL}-{MAX_COMMENT_INTERVAL}, default: "
            f"{DEFAULT_COMMENT_INTERVAL})"
        ),
    )
    return parser


def _chromium_executable_found() -> bool:
    """Look for a Playwright-managed Chromium browser on this Windows PC."""

    roots: list[Path] = []
    override = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if override and override != "0":
        roots.append(Path(override))
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        roots.append(Path(local_app_data) / "ms-playwright")
    roots.append(Path.home() / ".cache" / "ms-playwright")

    patterns = (
        "chromium-*/chrome-win/chrome.exe",
        "chromium_headless_shell-*/chrome-win/headless_shell.exe",
    )
    for root in roots:
        if not root.is_dir():
            continue
        if any(root.glob(pattern) for pattern in patterns):
            return True
    return False


def playwright_status() -> tuple[bool, str]:
    """Return ``(healthy, message)`` for the doctor's Playwright check."""

    if find_spec("playwright") is None:
        return (
            False,
            "Playwright MISSING (run .venv\\Scripts\\python -m pip install -e .)",
        )
    if not _chromium_executable_found():
        return (
            False,
            "Chromium MISSING (run .venv\\Scripts\\python -m playwright install chromium)",
        )
    return True, "Playwright and Chromium ready"


def _database_status(path: str | Path) -> tuple[bool, str]:
    """Check that the configured database exists and has the required tables."""

    db_path = Path(path)
    if not db_path.exists():
        return False, f"DB MISSING: {db_path} (run smm init-db)"
    try:
        with sqlite3.connect(str(db_path)) as connection:
            tables = {
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
    except sqlite3.Error as exc:
        return False, f"DB UNREADABLE: {db_path} ({exc})"
    missing = REQUIRED_TABLES - tables
    if missing:
        return (
            False,
            (
                f"DB INCOMPLETE: {db_path} (missing {', '.join(sorted(missing))}; "
                "run smm init-db)"
            ),
        )
    return True, f"DB OK: {db_path}"


def _parse_times(raw: str) -> list[str] | None:
    """Validate exactly three ``HH:MM`` slots; return ``None`` for bad input."""

    times = [item.strip() for item in raw.split(",")]
    if len(times) != 3:
        return None
    for value in times:
        if (
            len(value) != 5
            or value[2] != ":"
            or not value[:2].isdigit()
            or not value[3:].isdigit()
        ):
            return None
        if int(value[:2]) > 23 or int(value[3:]) > 59:
            return None
    return times


def _init_db(settings: Any) -> int:
    connection = init_db(settings.db_path)
    connection.close()
    print(f"Database ready: {settings.db_path}")
    return 0


def _setup_login(settings: Any) -> int:
    """Open a headed persistent profile and wait for the owner's manual setup."""

    headed_settings = settings.model_copy(update={"browser_headless": False})
    print(f"Opening a headed browser at {settings.facebook_page_url}.")
    print("1. Log in to Facebook if needed (complete any 2FA/checkpoint yourself).")
    print("2. Create the page if it does not exist yet.")
    print("3. Confirm you have admin access to that page.")
    print("4. Close the browser or press Enter here to save the session.")

    try:
        session = launch_browser(headed_settings)
    except Exception as exc:  # noqa: BLE001 - setup must report a clear operator error
        print(f"ERROR: could not open the browser: {exc}")
        return 1

    try:
        session.page.goto(settings.facebook_page_url, wait_until="domcontentloaded")
        try:
            input("Press Enter after login/page setup to close and save the profile: ")
        except EOFError:
            print("Input closed; saving the profile and closing the browser.")
    except Exception as exc:  # noqa: BLE001 - report browser failures without a traceback
        print(f"ERROR: browser setup failed: {exc}")
        return 1
    finally:
        try:
            session.close()
        except Exception as exc:  # noqa: BLE001 - closing is best-effort
            print(f"WARNING: could not close the browser cleanly: {exc}")
    return 0


def _run_job(label: str, runner: Any, settings: Any) -> int:
    """Configure file logging, run one job, and print its outcome."""

    try:
        configure_logging(logs_dir=settings.logs_dir)
    except Exception as exc:  # noqa: BLE001 - logging failure must not block the job
        print(f"WARNING: could not configure file logging: {exc}")
    result = runner(settings)

    status = getattr(result.status, "value", str(result.status))
    print(f"{label}: status={status}")
    if getattr(result, "started_at", None) or getattr(result, "ended_at", None):
        print(f"Run window: {result.started_at} -> {result.ended_at}")
    counts = getattr(result, "counts", None) or {}
    if counts:
        print("Counts: " + " ".join(f"{key}={value}" for key, value in counts.items()))
    if getattr(result, "error", None):
        print(f"Error: {result.error}")
    if status in {RunStatus.ERROR.value, RunStatus.NEEDS_ATTENTION.value}:
        return 1
    return 0


def _doctor(settings: Any) -> int:
    """Report setup health and return 1 only for hard prerequisites."""

    healthy = True
    env_file = Path(".env")
    if env_file.exists():
        print(f".env OK: {env_file.resolve()}")
    else:
        print(".env MISSING (Copy-Item .env.example .env, then edit it)")
        healthy = False

    db_ok, db_message = _database_status(settings.db_path)
    print(db_message)
    healthy = healthy and db_ok

    profile = Path(settings.browser_profile_dir)
    if profile.is_dir():
        print(f"Browser profile OK: {profile}")
    else:
        print(f"Browser profile MISSING: {profile} (run smm setup-login)")

    playwright_ok, playwright_message = playwright_status()
    print(f"Playwright: {playwright_message}")
    healthy = healthy and playwright_ok

    if settings.dry_run:
        print("DRY_RUN=true (safe: no public posts or replies)")
    else:
        print("DRY_RUN=false (LIVE MODE: review dry-run output before scheduling)")

    if db_ok:
        try:
            open_items = list_open_attention(settings.db_path, limit=5)
            print(f"Open attention items: {len(open_items)}")
        except Exception as exc:  # noqa: BLE001 - doctor must stay usable
            print(f"Open attention items: unavailable ({exc})")
    attention_file = Path(settings.attention_file)
    if attention_file.exists():
        print(f"Attention file: {attention_file}")
    print(f"Logs: {settings.logs_dir}")
    return 0 if healthy else 1


def _install_schedule(times: str, comment_interval: int) -> int:
    """Validate flags, then delegate task registration to the PowerShell helper."""

    if _parse_times(times) is None:
        print("ERROR: --times must contain exactly 3 HH:MM values, e.g. 09:00,13:00,19:00")
        return 1
    if not MIN_COMMENT_INTERVAL <= comment_interval <= MAX_COMMENT_INTERVAL:
        print(
            "ERROR: --comment-interval must be between "
            f"{MIN_COMMENT_INTERVAL} and {MAX_COMMENT_INTERVAL} minutes"
        )
        return 1

    script = REPO_ROOT / "scripts" / "install_tasks.ps1"
    if not script.exists():
        print(f"ERROR: scheduler installer not found: {script}")
        return 1
    command = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script),
        "-Times",
        times,
        "-CommentInterval",
        str(comment_interval),
    ]
    try:
        completed = subprocess.run(
            command,
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    except Exception as exc:  # noqa: BLE001 - scheduler helper may be unavailable
        print(f"ERROR: could not run the scheduler installer: {exc}")
        return 1
    if completed.stdout:
        print(completed.stdout, end="")
    if completed.stderr:
        print(completed.stderr, end="")
    if completed.returncode != 0:
        print(f"ERROR: scheduler installer exited with code {completed.returncode}")
        return 1
    print("Scheduled tasks installed. Missed slots are skipped, never batched.")
    return 0


def cli_main(argv: Sequence[str] | None = None) -> int:
    """Run one CLI command and return its process exit code."""

    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)

    if args.command == "install-schedule":
        return _install_schedule(args.times, args.comment_interval)

    try:
        settings = load_settings()
    except Exception as exc:  # noqa: BLE001 - config errors need an operator message
        print(f"ERROR: could not load settings: {exc}")
        print("Copy .env.example to .env and set OPENAI_API_KEY and FACEBOOK_PAGE_URL.")
        return 1

    if args.command == "init-db":
        return _init_db(settings)
    if args.command == "setup-login":
        return _setup_login(settings)
    if args.command == "run-post":
        return _run_job("run-post", run_post_job, settings)
    if args.command == "run-comments":
        return _run_job("run-comments", run_comment_job, settings)
    if args.command == "doctor":
        return _doctor(settings)

    parser.print_help()
    return 1


def main() -> None:
    """Console-script entry point (see ``[project.scripts]`` in pyproject.toml)."""

    raise SystemExit(cli_main())


if __name__ == "__main__":  # pragma: no cover - direct script invocation
    main()
