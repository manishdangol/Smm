from __future__ import annotations

import pytest

from smm.config import load_settings
from smm.models import AttentionKind, Classification, CommentCandidate, JobType, RunStatus


def test_settings_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("FACEBOOK_PAGE_URL", "https://facebook.com/testpage")
    s = load_settings(env_file=tmp_path / ".env")
    assert s.dry_run is True
    assert s.posts_per_day == 3
    assert s.comment_scan_minutes == 15
    assert s.timezone == "Asia/Kathmandu"
    assert s.max_replies_per_run > 0


def test_settings_requires_required_values(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(Exception):
        load_settings(env_file=tmp_path / ".env")


def test_settings_requires_facebook_page_url(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.delenv("FACEBOOK_PAGE_URL", raising=False)
    with pytest.raises(Exception):
        load_settings(env_file=tmp_path / ".env")


def test_env_file_values_are_loaded(tmp_path, monkeypatch):
    monkeypatch.delenv("DRY_RUN", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "OPENAI_API_KEY=file-key\n"
        "FACEBOOK_PAGE_URL=https://facebook.com/filepage\n"
        "DRY_RUN=false\n"
        "OPENAI_MODEL=test-model\n",
        encoding="utf-8",
    )
    s = load_settings(env_file=env_file)
    assert s.openai_api_key == "file-key"
    assert s.dry_run is False
    assert s.openai_model == "test-model"


def test_environment_overrides_env_file(tmp_path, monkeypatch):
    monkeypatch.setenv("DRY_RUN", "true")
    monkeypatch.setenv("OPENAI_API_KEY", "env-key")
    env_file = tmp_path / ".env"
    env_file.write_text(
        "OPENAI_API_KEY=file-key\n"
        "FACEBOOK_PAGE_URL=https://facebook.com/filepage\n"
        "DRY_RUN=false\n",
        encoding="utf-8",
    )
    s = load_settings(env_file=env_file)
    assert s.openai_api_key == "env-key"
    assert s.dry_run is True


def test_model_enums_and_dataclasses():
    assert JobType.POST.value == "post"
    assert JobType.COMMENTS.value == "comments"
    assert RunStatus.SKIPPED_LOCKED.value == "skipped_locked"
    assert Classification.FLAG.value == "flag"
    assert AttentionKind.LOGIN_REQUIRED.value == "login_required"

    comment = CommentCandidate(text="Thanks!", lang="en")
    assert comment.fingerprint == ""
    assert comment.lang == "en"
    assert comment.language == "en"
