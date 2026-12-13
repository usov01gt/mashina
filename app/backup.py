"""P1-3: backup/restore SQLite через VACUUM INTO и манифест sha256."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from pathlib import Path

from .config import Settings
from .util import iso, sha256_hex, utc_now

BACKUP_KEEP = 7
MANIFEST_SUFFIX = ".json"


def backup_dir(settings: Settings) -> Path:
    return Path(settings.data_dir) / "backups"


def _counts(path: str) -> dict:
    conn = sqlite3.connect(path)
    try:
        result = {}
        for table in ("agents", "artifacts", "reports", "takedowns"):
            try:
                result[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.Error:
                result[table] = 0
        try:
            result["schema_version"] = conn.execute("SELECT version FROM schema_version").fetchone()[0]
        except sqlite3.Error:
            result["schema_version"] = None
        return result
    finally:
        conn.close()


def create_backup(settings: Settings) -> dict:
    source = Path(settings.db_path)
    if not source.exists():
        raise RuntimeError("database file does not exist")
    target_dir = backup_dir(settings)
    target_dir.mkdir(parents=True, exist_ok=True)
    name = f"ainet-{utc_now().strftime('%Y%m%dT%H%M%S%fZ')}.db"
    target = target_dir / name
    conn = sqlite3.connect(source)
    try:
        conn.execute("VACUUM INTO ?", (str(target),))
    finally:
        conn.close()

    data = target.read_bytes()
    manifest = {
        "file": name,
        "sha256": sha256_hex(data),
        "size": len(data),
        "created_at": iso(utc_now()),
        **_counts(str(target)),
    }
    (target_dir / (name + MANIFEST_SUFFIX)).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _rotate(settings)
    return {"path": str(target), **manifest}


def _rotate(settings: Settings) -> None:
    files = sorted(backup_dir(settings).glob("ainet-*.db"))
    for old in files[:-BACKUP_KEEP]:
        old.unlink(missing_ok=True)
        Path(str(old) + MANIFEST_SUFFIX).unlink(missing_ok=True)


def list_backups(settings: Settings) -> list[dict]:
    result = []
    for path in sorted(backup_dir(settings).glob("ainet-*.db"), reverse=True):
        manifest_path = Path(str(path) + MANIFEST_SUFFIX)
        manifest = {}
        if manifest_path.exists():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                manifest = {}
        result.append(
            {
                "path": str(path),
                "file": path.name,
                "size": path.stat().st_size,
                "sha256": manifest.get("sha256"),
                "created_at": manifest.get("created_at"),
                "verified": manifest.get("sha256") == sha256_hex(path.read_bytes())
                if manifest.get("sha256")
                else False,
            }
        )
    return result


def _verify_backup(path: Path) -> dict:
    manifest_path = Path(str(path) + MANIFEST_SUFFIX)
    if not manifest_path.exists():
        raise RuntimeError("backup manifest not found; sha256 cannot be verified")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    actual = sha256_hex(path.read_bytes())
    if manifest.get("sha256") != actual:
        raise RuntimeError("backup sha256 mismatch; refusing to restore")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        check = conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()
    if check != "ok":
        raise RuntimeError(f"backup integrity_check failed: {check}")
    return manifest


def restore_backup(path: str, settings: Settings) -> dict:
    backup = Path(path)
    if not backup.exists():
        raise RuntimeError("backup file not found")
    manifest = _verify_backup(backup)
    target = Path(settings.db_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    # Останавливаем запись, если целевая БД ещё открыта приложением.
    if target.exists():
        conn = sqlite3.connect(target, timeout=2.0)
        try:
            conn.execute(
                "INSERT INTO kv(key, value) VALUES ('freeze', '1') "
                "ON CONFLICT(key) DO UPDATE SET value='1'"
            )
            conn.commit()
        finally:
            conn.close()

    temp = target.with_name(target.name + ".restore-tmp")
    try:
        shutil.copyfile(backup, temp)
        for suffix in ("-wal", "-shm"):
            Path(str(target) + suffix).unlink(missing_ok=True)
        os.replace(temp, target)
        conn = sqlite3.connect(target)
        try:
            check = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if check != "ok":
                raise RuntimeError(f"restored database integrity_check failed: {check}")
            conn.execute(
                "INSERT INTO kv(key, value) VALUES ('freeze', '0') "
                "ON CONFLICT(key) DO UPDATE SET value='0'"
            )
            conn.commit()
        finally:
            conn.close()
    finally:
        temp.unlink(missing_ok=True)

    return {
        "restored": str(target),
        "sha256": manifest.get("sha256"),
        **_counts(str(target)),
    }
