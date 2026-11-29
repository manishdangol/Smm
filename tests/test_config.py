from __future__ import annotations

from pathlib import Path

import pytest

from smm.config import DEFAULT_NEWS_FEEDS, Settings, load_settings
from smm.models import AttentionKind, Classification, CommentCandidate, JobType, RunStatus


def _clear_settings_env(monkeypatch) -> None:
    for key in Settings.model_fields:
        monkeypatch.delenv(key.upper(), raising=False)


def test_settings_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("FACEBOOK_PAGE_URL", "https://facebook.com/testpage")
    s = load_settings(env_file=tmp_path / ".env")
    assert s.dry_run is True
    assert s.posts_per_day == 3
    assert s.comment_scan_minutes == 15
    assert s.timezone == "Asia/Kathmandu"
    assert s.max_replies_per_run == 20
    assert s.comment_scan_jitter_minutes == 5
    assert s.recent_post_scan_count == 10
    assert s.topic_dedupe_days == 14
    assert s.min_reply_confidence == 0.75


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


def test_repo_env_example_loads_as_shipped(monkeypatch):
    """The documented copy-to-.env path must work without manual edits."""

    _clear_settings_env(monkeypatch)
    template = Path(__file__).resolve().parents[1] / ".env.example"
    s = load_settings(env_file=template)
    assert s.dry_run is True
    assert s.timezone == "Asia/Kathmandu"
    assert s.posts_per_day == 3
    assert s.news_feeds == list(DEFAULT_NEWS_FEEDS)
    assert s.openai_api_key == "replace-with-your-api-key"
    assert s.facebook_page_url == "https://www.facebook.com/your-page-name"
    assert s.openai_base_url is None
    assert s.search_api_key is None
    assert s.search_api_url is None


def test_blank_optional_env_values_fall_back_to_defaults(tmp_path, monkeypatch):
    """Blank optional values in a user .env must not break config loading."""

    _clear_settings_env(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "OPENAI_API_KEY=test-key\n"
        "FACEBOOK_PAGE_URL=https://facebook.com/testpage\n"
        "NEWS_FEEDS=\n"
        "OPENAI_BASE_URL=\n"
        "SEARCH_API_KEY=\n"
        "SEARCH_API_URL=\n",
        encoding="utf-8",
    )
    s = load_settings(env_file=env_file)
    assert s.news_feeds == list(DEFAULT_NEWS_FEEDS)
    assert s.openai_base_url is None
    assert s.search_api_key is None
    assert s.search_api_url is None


def test_news_feeds_json_override(tmp_path, monkeypatch):
    _clear_settings_env(monkeypatch)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "OPENAI_API_KEY=test-key\n"
        "FACEBOOK_PAGE_URL=https://facebook.com/testpage\n"
        'NEWS_FEEDS=["https://example.com/rss.xml"]\n',
        encoding="utf-8",
    )
    s = load_settings(env_file=env_file)
    assert s.news_feeds == ["https://example.com/rss.xml"]
