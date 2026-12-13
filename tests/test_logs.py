"""Логи: без IP и токенов, поля §11, ретенция 24 часа."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from conftest import register_ok, submit


def _log_text(core) -> str:
    files = sorted(Path(core.settings.log_dir).glob("app-*.jsonl"))
    assert files, "log file was not created"
    return "\n".join(path.read_text(encoding="utf-8") for path in files)


def test_logs_have_no_ip_or_token_and_expected_fields(make_client):
    client = make_client()
    token = register_ok(client)["token"]
    response = submit(
        client,
        token,
        title="Логи",
        body="Текст для проверки логов.",
    )
    assert response.status_code == 202

    core = client.app.state.core
    text = _log_text(core)
    assert "203.0.113.77" not in text
    assert "127.0.0.1" not in text
    assert token not in text
    assert "authorization" not in text.lower()

    records = [json.loads(line) for line in text.splitlines() if line.strip()]
    assert records
    for record in records:
        assert "ip" not in record
        assert {"ts", "level", "req_id", "route", "status", "dur_ms", "bytes"} <= set(record)

    routes = {record["route"] for record in records}
    assert "/v1/submissions" in routes
    submission_records = [r for r in records if r["route"] == "/v1/submissions"]
    assert submission_records[-1]["agent_id"]
    assert len(submission_records[-1]["body_sha256"]) == 64


def test_forwarded_ip_is_not_logged(make_client):
    client = make_client()
    client.get("/v1/status", headers={"X-Forwarded-For": "198.51.100.23"})
    core = client.app.state.core
    assert "198.51.100.23" not in _log_text(core)


def test_log_retention_removes_old_files(make_client):
    client = make_client()
    core = client.app.state.core
    logger = client.app.state.logger

    old = Path(core.settings.log_dir) / "app-20200101.jsonl"
    old.write_text("{}\n", encoding="utf-8")
    stale = time.time() - 25 * 3600
    os.utime(old, (stale, stale))

    fresh = Path(core.settings.log_dir) / "app-29990101.jsonl"
    fresh.write_text("{}\n", encoding="utf-8")

    removed = logger.cleanup()
    assert removed >= 1
    assert not old.exists()
    assert fresh.exists()
