"""Tests for the operator CLI and the Windows Task Scheduler helpers.

External boundaries (job functions, subprocess, Playwright, PowerShell's
``schtasks``) are faked; the CLI dispatch, SQLite state, generated task XML, and
script exit codes are real so these tests protect the documented operator
contract and the no-catch-up safety defaults.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from smm.cli import cli_main, playwright_status
from smm.db import init_db
from smm.models import RunResult, RunStatus

REPO_ROOT = Path(__file__).resolve().parents[1]
TASK_NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
EXPECTED_TASK_NAMES = [
    "SMMTEST-Post-1",
    "SMMTEST-Post-2",
    "SMMTEST-Post-3",
    "SMMTEST-Comments",
]


@pytest.fixture
def cli_settings(mocker, settings):
    """Route CLI settings loading to the isolated test configuration."""

    mocker.patch("smm.cli.load_settings", return_value=settings)
    return settings


@pytest.fixture
def fake_schtasks(tmp_path, monkeypatch):
    """Put a logging ``schtasks`` stand-in first on PATH and return its artifacts."""

    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    xml_dir = tmp_path / "task-xml"
    xml_dir.mkdir()
    log_path = tmp_path / "schtasks.log"
    log_path.write_text("", encoding="utf-8")

    helper = tmp_path / "fake_schtasks.py"
    helper.write_text(
        """import json, os, shutil, sys
from pathlib import Path

args = sys.argv[1:]
with open(os.environ['FAKE_SCHTASKS_LOG'], 'a', encoding='utf-8') as handle:
    handle.write(json.dumps(args) + '\\n')
name = args[args.index('/TN') + 1] if '/TN' in args else 'unknown'
if '/XML' in args:
    source = args[args.index('/XML') + 1]
    target = Path(os.environ['FAKE_SCHTASKS_XML_DIR']) / (name + '.xml')
    shutil.copy2(source, target)
""",
        encoding="utf-8",
    )
    launcher = bin_dir / "schtasks.cmd"
    launcher.write_text(f'@"{sys.executable}" "{helper}" %*\n', encoding="utf-8")

    monkeypatch.setenv("FAKE_SCHTASKS_LOG", str(log_path))
    monkeypatch.setenv("FAKE_SCHTASKS_XML_DIR", str(xml_dir))
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    return log_path, xml_dir


def _scheduled_calls(log_path: Path) -> list[list[str]]:
    return [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _run_script(script: Path, *args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            *args,
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )


def test_run_post_command_invokes_job_and_returns_success(mocker, cli_settings):
    """Dispatching run-post must call the post job with the loaded settings."""

    run = mocker.patch("smm.cli.run_post_job", return_value=RunResult(status="ok"))

    assert cli_main(["run-post"]) == 0
    run.assert_called_once_with(cli_settings)


def test_run_comments_command_invokes_job_and_returns_success(mocker, cli_settings):
    """Dispatching run-comments must call the comment job with the loaded settings."""

    run = mocker.patch("smm.cli.run_comment_job", return_value=RunResult(status="ok"))

    assert cli_main(["run-comments"]) == 0
    run.assert_called_once_with(cli_settings)


def test_errored_job_returns_exit_code_one_and_prints_error(mocker, cli_settings, capsys):
    """A failed run must be visible to Task Scheduler as a non-zero exit."""

    mocker.patch(
        "smm.cli.run_post_job",
        return_value=RunResult(status=RunStatus.ERROR, error="boom"),
    )

    assert cli_main(["run-post"]) == 1
    assert "boom" in capsys.readouterr().out


def test_needs_attention_job_returns_exit_code_one(mocker, cli_settings):
    """A safety stop must not be reported as a successful scheduled run."""

    mocker.patch(
        "smm.cli.run_comment_job",
        return_value=RunResult(status=RunStatus.NEEDS_ATTENTION),
    )

    assert cli_main(["run-comments"]) == 1


def test_locked_job_skips_with_success_exit_code(mocker, cli_settings, capsys):
    """A skipped locked run is normal operation, not a failed job."""

    mocker.patch(
        "smm.cli.run_post_job",
        return_value=RunResult(status=RunStatus.SKIPPED_LOCKED),
    )

    assert cli_main(["run-post"]) == 0
    assert "skipped" in capsys.readouterr().out.lower()


def test_init_db_creates_database_at_configured_path(cli_settings):
    """init-db must create the real SQLite schema at the configured path."""

    assert cli_main(["init-db"]) == 0
    assert cli_settings.db_path.exists()
    with sqlite3.connect(cli_settings.db_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert {"posts", "comments", "runs", "attention"}.issubset(tables)


def test_setup_login_opens_headed_browser_and_waits_for_owner(mocker, cli_settings, capsys):
    """Manual setup must open a headed profile at the page URL and close cleanly."""

    session = mocker.Mock()
    launch = mocker.patch("smm.cli.launch_browser", return_value=session)
    mocker.patch("builtins.input", return_value="")

    assert cli_main(["setup-login"]) == 0
    assert launch.call_args.args[0].browser_headless is False
    session.page.goto.assert_called_once_with(
        cli_settings.facebook_page_url, wait_until="domcontentloaded"
    )
    session.close.assert_called_once()
    output = capsys.readouterr().out.lower()
    assert "log in" in output
    assert "create the page" in output
    assert "admin access" in output


def test_doctor_reports_healthy_setup_and_safe_mode(mocker, cli_settings, tmp_path, monkeypatch, capsys):
    """doctor must confirm every prepared component and the dry-run default."""

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("DRY_RUN=true\n", encoding="utf-8")
    init_db(cli_settings.db_path).close()
    Path(cli_settings.browser_profile_dir).mkdir(parents=True, exist_ok=True)
    mocker.patch(
        "smm.cli.playwright_status",
        return_value=(True, "Playwright and Chromium ready"),
    )

    assert cli_main(["doctor"]) == 0
    output = capsys.readouterr().out
    assert "DRY_RUN=true" in output
    assert "db ok" in output.lower()
    assert "playwright and chromium ready" in output.lower()


def test_doctor_fails_when_required_setup_is_missing(mocker, cli_settings, tmp_path, monkeypatch, capsys):
    """doctor must exit non-zero when prerequisites are absent."""

    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").unlink(missing_ok=True)
    mocker.patch(
        "smm.cli.playwright_status",
        return_value=(False, "Chromium missing (playwright install chromium)"),
    )

    assert cli_main(["doctor"]) == 1
    output = capsys.readouterr().out.lower()
    assert ".env missing" in output
    assert "db missing" in output
    assert "chromium missing" in output


def test_playwright_status_reports_missing_package(mocker):
    """The doctor check must name the install step when Playwright is absent."""

    mocker.patch("smm.cli.find_spec", return_value=None)

    ok, message = playwright_status()

    assert ok is False
    assert "pip install" in message.lower()


def test_playwright_status_reports_missing_chromium(mocker):
    """An installed package without a browser is not a healthy setup."""

    mocker.patch("smm.cli.find_spec", return_value=object())
    mocker.patch("smm.cli._chromium_executable_found", return_value=False)

    ok, message = playwright_status()

    assert ok is False
    assert "playwright install chromium" in message


def test_commands_report_missing_env_without_traceback(tmp_path, monkeypatch, capsys):
    """Missing .env must produce an actionable message, not a Python traceback."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("FACEBOOK_PAGE_URL", raising=False)

    assert cli_main(["run-post"]) == 1
    output = capsys.readouterr().out
    assert ".env" in output
    assert "Traceback" not in output


def test_install_schedule_rejects_out_of_range_comment_interval(mocker, cli_settings, capsys):
    """Intervals outside the documented 15-20 minute band must be refused."""

    run = mocker.patch("smm.cli.subprocess.run")

    assert cli_main(["install-schedule", "--comment-interval", "25"]) == 1
    run.assert_not_called()
    assert "15" in capsys.readouterr().out


def test_install_schedule_rejects_wrong_number_of_post_times(mocker, cli_settings, capsys):
    """The plan pins three post slots per day; other counts must be refused."""

    run = mocker.patch("smm.cli.subprocess.run")

    assert cli_main(["install-schedule", "--times", "09:00,13:00"]) == 1
    run.assert_not_called()
    assert "3" in capsys.readouterr().out


def test_install_schedule_invokes_windows_script_with_requested_times(mocker, cli_settings, capsys):
    """install-schedule must hand the exact flags to the PowerShell helper."""

    completed = subprocess.CompletedProcess(
        args=[], returncode=0, stdout="installed", stderr=""
    )
    run = mocker.patch("smm.cli.subprocess.run", return_value=completed)

    assert (
        cli_main(
            [
                "install-schedule",
                "--times",
                "07:30,12:15,18:45",
                "--comment-interval",
                "15",
            ]
        )
        == 0
    )
    args = run.call_args.args[0]
    assert args[0].lower().startswith("powershell")
    assert args[args.index("-File") + 1].endswith("install_tasks.ps1")
    assert args[args.index("-Times") + 1] == "07:30,12:15,18:45"
    assert args[args.index("-CommentInterval") + 1] == "15"
    assert "installed" in capsys.readouterr().out


def test_install_schedule_converts_configured_timezone_to_host_local(mocker, cli_settings, capsys):
    from datetime import UTC, datetime

    class _FakeNow(datetime):
        def astimezone(self, tz=None):
            base = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
            return base if tz is None else base.astimezone(tz)

    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return _FakeNow(2026, 11, 29, 12, 0, tzinfo=UTC)
            return datetime(2026, 11, 29, 12, 0, tzinfo=tz)

    cli_settings.timezone = "Asia/Kathmandu"
    completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="ok", stderr="")
    run = mocker.patch("smm.cli.subprocess.run", return_value=completed)
    mocker.patch("smm.cli._dt.datetime", FakeDT)

    assert cli_main(["install-schedule", "--times", "09:00,13:00,19:00"]) == 0
    args = run.call_args.args[0]
    # Asia/Kathmandu is UTC+5:45
    assert args[args.index("-Times") + 1] == "03:15,07:15,13:15"
    out = capsys.readouterr().out
    assert "Asia/Kathmandu" in out
    assert "host local" in out


def test_help_lists_documented_commands_and_schedule_flags(capsys):
    """--help must expose the exact command and flag contract from the plan."""

    assert cli_main(["--help"]) == 0
    output = capsys.readouterr().out
    for command in (
        "init-db",
        "setup-login",
        "run-post",
        "run-comments",
        "doctor",
        "install-schedule",
    ):
        assert command in output

    assert cli_main(["install-schedule", "--help"]) == 0
    schedule_help = capsys.readouterr().out
    assert "--times" in schedule_help
    assert "--comment-interval" in schedule_help


def test_doctor_reports_total_open_attention_items(mocker, cli_settings, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("DRY_RUN=true\n", encoding="utf-8")
    init_db(cli_settings.db_path).close()
    Path(cli_settings.browser_profile_dir).mkdir(parents=True, exist_ok=True)
    mocker.patch("smm.cli.playwright_status", return_value=(True, "Playwright and Chromium ready"))
    mocker.patch(
        "smm.cli.list_open_attention",
        return_value=[{"kind": "job_error", "message": f"m{i}"} for i in range(7)],
    )

    assert cli_main(["doctor"]) == 0
    output = capsys.readouterr().out
    assert "Open attention items (first 5 shown): 7" in output


def test_install_tasks_script_registers_three_posts_and_one_comment_task(tmp_path, fake_schtasks):
    """The installer must create daily post tasks and a repeating comment task."""

    log_path, xml_dir = fake_schtasks
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(REPO_ROOT / "scripts" / "install_tasks.ps1", scripts / "install_tasks.ps1")
    venv_scripts = repo / ".venv" / "Scripts"
    venv_scripts.mkdir(parents=True)
    (venv_scripts / "python.exe").write_text("", encoding="utf-8")

    result = _run_script(
        scripts / "install_tasks.ps1",
        "-Times",
        "09:00,13:00,19:00",
        "-CommentInterval",
        "20",
        "-TaskPrefix",
        "SMMTEST",
        cwd=repo,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    creates = [call for call in _scheduled_calls(log_path) if call[:1] == ["/Create"]]
    names = [call[call.index("/TN") + 1] for call in creates]
    assert names == EXPECTED_TASK_NAMES

    for name, expected_time in zip(
        EXPECTED_TASK_NAMES[:3], ("09:00", "13:00", "19:00"), strict=True
    ):
        task = ET.parse(xml_dir / f"{name}.xml").getroot()
        assert task.findtext(".//t:StartBoundary", namespaces=TASK_NS).endswith(
            f"T{expected_time}:00"
        )
        assert task.findtext(".//t:Exec/t:Arguments", namespaces=TASK_NS) == "-m smm run-post"
        assert task.findtext(".//t:Exec/t:Command", namespaces=TASK_NS) == str(
            venv_scripts / "python.exe"
        )
        assert task.findtext(".//t:Exec/t:WorkingDirectory", namespaces=TASK_NS) == str(repo)
        assert task.findtext(".//t:StartWhenAvailable", namespaces=TASK_NS) == "false"

    comments = ET.parse(xml_dir / "SMMTEST-Comments.xml").getroot()
    assert comments.findtext(".//t:Interval", namespaces=TASK_NS) == "PT20M"
    assert comments.findtext(".//t:Exec/t:Arguments", namespaces=TASK_NS) == "-m smm run-comments"
    assert comments.findtext(".//t:StartWhenAvailable", namespaces=TASK_NS) == "false"


def test_uninstall_tasks_script_deletes_the_registered_tasks(tmp_path, fake_schtasks):
    """The uninstaller must remove exactly the four tasks the installer creates."""

    log_path, _ = fake_schtasks
    repo = tmp_path / "repo"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(
        REPO_ROOT / "scripts" / "uninstall_tasks.ps1", scripts / "uninstall_tasks.ps1"
    )

    result = _run_script(
        scripts / "uninstall_tasks.ps1", "-TaskPrefix", "SMMTEST", cwd=repo
    )

    assert result.returncode == 0, result.stdout + result.stderr
    deletes = [call for call in _scheduled_calls(log_path) if call[:1] == ["/Delete"]]
    names = [call[call.index("/TN") + 1] for call in deletes]
    assert names == EXPECTED_TASK_NAMES
