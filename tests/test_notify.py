from __future__ import annotations

import json

import pytest

from smm.db import init_db, list_open_attention
from smm.notify import notify_attention


@pytest.fixture
def db(tmp_path):
    connection = init_db(tmp_path / "data" / "smm.sqlite")
    yield connection
    connection.close()


def test_notify_attention_writes_db_and_file(tmp_path, db, settings, mocker):
    toast = mocker.patch("smm.notify.send_windows_notification")
    notify_attention(settings, db, kind="login_required", message="Login required", details={"url": "..."})
    assert list_open_attention(db)
    attention_file = settings.attention_file
    assert attention_file.exists()
    payload = json.loads(attention_file.read_text(encoding="utf-8"))
    items = payload.get("items", [payload])
    assert any(item.get("kind") == "login_required" for item in items)
    toast.assert_called_once()


def test_notify_attention_logs_and_records_when_toast_fails(tmp_path, db, settings, mocker):
    mocker.patch("smm.notify.send_windows_notification", side_effect=RuntimeError("toast broke"))
    # Must not raise - notification failure must never crash jobs.
    notify_attention(settings, db, kind="job_error", message="Boom", details={"error": "x"})
    items = list_open_attention(db)
    assert len(items) == 1
    assert items[0]["kind"] == "job_error"
    assert settings.attention_file.exists()
