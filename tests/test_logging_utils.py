from __future__ import annotations

import json
import logging

from smm.logging_utils import configure_logging, log_run_summary, run_logger


def test_configure_logging_creates_timestamped_file(tmp_path):
    log_file = configure_logging(logs_dir=tmp_path / "logs", console=False)
    assert log_file.exists()
    assert log_file.parent == tmp_path / "logs"
    assert log_file.name.startswith("smm-")
    logging.getLogger("smm.test").info("hello")
    content = log_file.read_text(encoding="utf-8")
    assert "hello" in content


def test_log_run_summary_emits_json(tmp_path, caplog):
    logger = run_logger("smm.test.run")
    with caplog.at_level(logging.INFO, logger="smm.test.run"):
        log_run_summary(logger, job_type="post", run_id=1, status="dry_run", summary={"drafts": 1})
    assert any("run_summary" in r.message for r in caplog.records)
    record = next(r for r in caplog.records if "run_summary" in r.message)
    payload = json.loads(record.message.split("run_summary ", 1)[1])
    assert payload["job_type"] == "post"
    assert payload["status"] == "dry_run"
    assert payload["summary"] == {"drafts": 1}
