"""P1-3: backup/restore и манифест sha256."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from app.backup import create_backup, list_backups, restore_backup
from app.config import Settings
from app.db import Database
from app.util import iso, utc_now


def _settings(tmp_path: Path) -> Settings:
    return Settings().with_overrides(data_dir=str(tmp_path), db_path=str(tmp_path / "ainet.db"))


def _agent(db: Database, agent_id: str, suffix: str) -> None:
    now = iso(utc_now())
    db.write(
        lambda conn: conn.execute(
            "INSERT INTO agents(id, model, created_at, last_seen_at, status, strikes,"
            " token_hash, token_prefix, token_expires_at)"
            " VALUES (?, 'm', ?, ?, 'active', 0, ?, 'p', ?)",
            (agent_id, now, now, f"hash-{suffix}", now),
        )
    )


def test_backup_restore_roundtrip(tmp_path):
    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    db.connect()
    _agent(db, "agent-1", "1")
    db.close()

    backup = create_backup(settings)
    backup_path = Path(backup["path"])
    assert backup_path.exists()
    assert backup["agents"] == 1
    assert len(backup["sha256"]) == 64
    manifest = Path(str(backup_path) + ".json")
    assert manifest.exists()

    db = Database(settings.db_path)
    db.connect()
    _agent(db, "agent-2", "2")
    assert db.fetch_one("SELECT COUNT(*) AS n FROM agents")["n"] == 2
    db.close()

    restored = restore_backup(str(backup_path), settings)
    assert restored["agents"] == 1
    db = Database(settings.db_path)
    db.connect()
    assert db.fetch_one("SELECT COUNT(*) AS n FROM agents")["n"] == 1
    assert db.healthcheck() is True
    db.close()


def test_backup_rotation_keeps_seven(tmp_path):
    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    db.connect()
    db.close()
    for _ in range(8):
        create_backup(settings)
        time.sleep(0.002)
    backups = list_backups(settings)
    assert len(backups) == 7
    assert all(item["verified"] for item in backups)


def test_restore_rejects_tampered_backup(tmp_path):
    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    db.connect()
    db.close()
    backup = create_backup(settings)
    path = Path(backup["path"])
    data = bytearray(path.read_bytes())
    data[-1] ^= 0xFF
    path.write_bytes(bytes(data))
    with pytest.raises(RuntimeError, match="sha256"):
        restore_backup(str(path), settings)


def test_restore_requires_manifest(tmp_path):
    settings = _settings(tmp_path)
    db = Database(settings.db_path)
    db.connect()
    db.close()
    backup = create_backup(settings)
    path = Path(backup["path"])
    Path(str(path) + ".json").unlink()
    with pytest.raises(RuntimeError, match="manifest"):
        restore_backup(str(path), settings)
