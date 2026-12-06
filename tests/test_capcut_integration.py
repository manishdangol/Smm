"""Contract tests for the local CapCut integration files."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SETUP_SCRIPT = ROOT / "scripts" / "setup_capcut.ps1"


def test_capcut_checkout_paths_are_ignored_without_ignoring_tools_readme() -> None:
    for path in ("tools/capcut-mcp-server/", "tools/VectCutAPI/"):
        result = subprocess.run(
            ["git", "check-ignore", "--no-index", path],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr

    readme_result = subprocess.run(
        ["git", "check-ignore", "--no-index", "tools/README.md"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert readme_result.returncode != 0


def test_setup_script_declares_sources_and_safe_install_contract() -> None:
    source = SETUP_SCRIPT.read_text(encoding="utf-8")

    assert "https://github.com/Atx-Guy/capcut-mcp-server.git" in source
    assert "https://github.com/sun-guannan/VectCutAPI.git" in source
    assert "npm ci" in source
    assert "npm install" in source
    assert "git -C $Path rev-parse --is-inside-work-tree" in source
    assert "CAPCUT_API_URL" in source
    assert "9001" in source


def test_setup_script_does_not_start_services() -> None:
    source = SETUP_SCRIPT.read_text(encoding="utf-8").lower()

    assert "& .\\scripts\\start_vectcutapi.ps1" not in source
    assert "capcut_server.py" not in source


def test_opencode_registers_capcut_as_a_local_legacy_mcp_server() -> None:
    config = json.loads((ROOT / "opencode.json").read_text(encoding="utf-8"))
    server = config["mcp"]["servers"]["capcut"]

    assert config["$schema"] == "https://opencode.ai/config.json"
    assert server == {
        "type": "local",
        "command": ["node", "tools/capcut-mcp-server/dist/index.js"],
        "cwd": ".",
        "environment": {"CAPCUT_API_URL": "http://localhost:9001"},
        "protocol": "legacy",
    }
