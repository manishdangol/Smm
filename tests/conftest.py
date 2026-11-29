"""Shared pytest fixtures.

Later tasks can extend these fixtures (for example a real SQLite fixture)
without changing the config tests.
"""

from __future__ import annotations

import pytest

from smm.config import load_settings


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    """Isolated dotenv file plus required credentials for test settings."""

    path = tmp_path / ".env"
    path.write_text("", encoding="utf-8")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("FACEBOOK_PAGE_URL", "https://www.facebook.com/testpage")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "data" / "smm.sqlite"))
    monkeypatch.setenv("BROWSER_PROFILE_DIR", str(tmp_path / "data" / "browser-profile"))
    monkeypatch.setenv("ATTENTION_FILE", str(tmp_path / "data" / "needs_attention.json"))
    monkeypatch.setenv("LOCK_PATH", str(tmp_path / "data" / "job.lock"))
    return path


@pytest.fixture
def settings(env_file):
    """Typed settings scoped to a temporary data/log directory."""

    return load_settings(env_file=env_file)


@pytest.fixture
def tmp_data_dir(tmp_path):
    path = tmp_path / "data"
    path.mkdir(exist_ok=True)
    return path
