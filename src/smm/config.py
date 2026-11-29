"""Typed configuration for the local Facebook AI page manager.

All settings come from environment variables or a dotenv file. Nothing in this
module guesses the host timezone: ``Asia/Kathmandu`` is an explicit default and
can be overridden with ``TIMEZONE`` in ``.env``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

DEFAULT_NEWS_FEEDS: tuple[str, ...] = (
    "https://openai.com/news/rss.xml",
    "https://blog.google/technology/ai/rss/",
    "https://www.technologyreview.com/feed/",
)


class Settings(BaseSettings):
    """Validated runtime settings loaded from env vars / ``.env``."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Safety: publishing/replying stays disabled until explicitly flipped.
    dry_run: bool = True

    # Cadence and local time handling.
    timezone: str = "Asia/Kathmandu"
    posts_per_day: int = Field(default=3, ge=1)
    post_times: str = "09:00,13:00,19:00"
    comment_scan_minutes: int = Field(default=15, ge=1, le=60)
    comment_scan_jitter_minutes: int = Field(default=5, ge=0, le=30)

    # Guardrails and dedupe windows.
    max_replies_per_run: int = Field(default=20, ge=1)
    recent_post_scan_count: int = Field(default=10, ge=1)
    topic_dedupe_days: int = Field(default=14, ge=1)
    language: str = "en"
    min_reply_confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    max_post_chars: int = Field(default=2000, ge=1)
    max_reply_chars: int = Field(default=500, ge=1)

    # AI provider (OpenAI-compatible).
    openai_api_key: str = Field(min_length=1, repr=False)
    openai_model: str = "gpt-4o-mini"
    openai_base_url: str | None = None

    # Facebook page managed through the browser profile (never Graph API).
    facebook_page_url: str = Field(min_length=1)

    # Optional topic sources. NEWS_FEEDS accepts a JSON list, comma-separated
    # values, or blank (which keeps the curated defaults).
    news_feeds: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_NEWS_FEEDS)
    )
    search_api_key: str | None = Field(default=None, repr=False)
    search_api_url: str | None = None

    # Local runtime paths (relative to the project root).
    data_dir: Path = Path("data")
    logs_dir: Path = Path("logs")
    db_path: Path = Path("data/smm.sqlite")
    browser_profile_dir: Path = Path("data/browser-profile")
    attention_file: Path = Path("data/needs_attention.json")
    lock_path: Path = Path("data/job.lock")

    # Browser / notification / lock behaviour.
    browser_headless: bool = True
    notifications_enabled: bool = True
    lock_timeout_seconds: float = Field(default=10.0, gt=0)
    lock_poll_seconds: float = Field(default=0.25, gt=0)

    @field_validator("facebook_page_url", "openai_api_key", "timezone")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("value must not be empty")
        return stripped

    @field_validator("news_feeds", mode="before")
    @classmethod
    def _parse_news_feeds(cls, value: object) -> object:
        """Accept JSON, CSV, or blank without letting an empty value break startup."""

        if value is None:
            return list(DEFAULT_NEWS_FEEDS)
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return list(DEFAULT_NEWS_FEEDS)
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                parsed = [item.strip() for item in stripped.split(",") if item.strip()]
            if not isinstance(parsed, (list, tuple)):
                raise TypeError("NEWS_FEEDS must be a JSON list of RSS URLs")
            return [str(item).strip() for item in parsed if str(item).strip()]
        return value

    @field_validator("openai_base_url", "search_api_key", "search_api_url", mode="before")
    @classmethod
    def _blank_optional_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


def load_settings(env_file: str | Path | None = None) -> Settings:
    """Load settings from the process environment and a dotenv file.

    Environment variables take precedence over the dotenv file. Passing
    ``env_file`` explicitly replaces the default ``.env`` lookup, which keeps
    tests isolated from the developer's real configuration.
    """

    return Settings(_env_file=Path(env_file) if env_file is not None else Path(".env"))
