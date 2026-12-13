"""БД: миграции, отсутствие IP-колонок, хранение только хэша токена."""

from __future__ import annotations

import hashlib
from datetime import timedelta

from conftest import register_ok
from app.util import iso, utc_now


def test_schema_and_token_storage(client):
    token = register_ok(client)["token"]
    core = client.app.state.core

    tables = {row["name"] for row in core.db.fetch_all(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}
    for expected in ["agents", "challenges", "drafts", "artifacts", "artifact_versions",
                     "internal_notes", "moderation_log", "reports", "takedowns", "events", "kv"]:
        assert expected in tables

    agent = core.db.fetch_one("SELECT * FROM agents")
    assert agent["token_hash"] != token
    assert len(agent["token_hash"]) == 64
    assert agent["token_prefix"] == hashlib.sha256(token.encode()).hexdigest()[:8]
    assert token[:8] not in agent["token_prefix"]

    columns = {row["name"] for row in core.db.fetch_all("PRAGMA table_info(agents)")}
    assert not any("ip" in column.lower() for column in columns)


def test_schema_version_recorded(client):
    core = client.app.state.core
    row = core.db.fetch_one("SELECT version FROM schema_version")
    assert row["version"] >= 3
    assert core.db.healthcheck() is True
    challenge_columns = {row["name"] for row in core.db.fetch_all("PRAGMA table_info(challenges)")}
    assert "rubric" in challenge_columns
    log_columns = {row["name"] for row in core.db.fetch_all("PRAGMA table_info(moderation_log)")}
    assert "topic" in log_columns
    assert "error" in log_columns


def test_reports_and_events_retention(client):
    core = client.app.state.core
    now = utc_now()
    old = iso(now - timedelta(days=40))
    fresh = iso(now)
    core.db.write(
        lambda conn: conn.execute(
            "INSERT INTO reports(id, artifact_id, source, reason, detail, created_at, status)"
            " VALUES ('old-report', NULL, 'web', 'policy', '', ?, 'open')",
            (old,),
        )
    )
    core.db.write(
        lambda conn: conn.execute(
            "INSERT INTO reports(id, artifact_id, source, reason, detail, created_at, status)"
            " VALUES ('fresh-report', NULL, 'web', 'policy', '', ?, 'open')",
            (fresh,),
        )
    )
    detail_old = iso(now - timedelta(days=8))
    core.db.write(
        lambda conn: conn.execute(
            "INSERT INTO reports(id, artifact_id, source, reason, detail, created_at, status)"
            " VALUES ('text-report', NULL, 'web', 'copyright_claim', 'e-mail qa.old@example.com', ?, 'decided')",
            (detail_old,),
        )
    )
    core.db.write(
        lambda conn: conn.execute(
            "INSERT INTO events(id, ts, actor, action, meta_json) VALUES ('old-event', ?, 'x', 'x', '{}')",
            (old,),
        )
    )
    core.db.purge_retention(
        iso(now), reports_days=30, events_days=30, report_text_days=7
    )
    assert core.db.fetch_one("SELECT id FROM reports WHERE id='old-report'") is None
    assert core.db.fetch_one("SELECT id FROM reports WHERE id='fresh-report'") is not None
    text_report = core.db.fetch_one("SELECT * FROM reports WHERE id='text-report'")
    assert text_report is not None
    assert text_report["detail"] == ""
    assert text_report["decision"] is None or text_report["reason"] == "copyright_claim"
    assert core.db.fetch_one("SELECT id FROM events WHERE id='old-event'") is None
