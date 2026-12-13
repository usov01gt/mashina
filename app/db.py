"""SQLite (WAL), forward-only миграции и один писатель.

Один процесс, один файл БД. Записи идут через блокировку + BEGIN IMMEDIATE,
чтобы на горячем пути не получать SQLITE_BUSY.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable, TypeVar

T = TypeVar("T")

MAX_DB_PAGES = 393216  # 1.5 GiB при page_size=4096


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    # --- соединение -----------------------------------------------------
    def connect(self) -> None:
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
        conn.execute("PRAGMA cache_size=-65536")
        conn.execute(f"PRAGMA max_page_count={MAX_DB_PAGES}")
        self._conn = conn
        self._migrate()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("database is not connected")
        return self._conn

    # --- миграции -------------------------------------------------------
    def _migrate(self) -> None:
        migrations_dir = Path(__file__).parent / "migrations"
        files = sorted(migrations_dir.glob("[0-9][0-9][0-9]_*.sql"))
        with self._lock:
            conn = self.conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                current = 0
                has_table = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'"
                ).fetchone()
                if has_table:
                    row = conn.execute("SELECT version FROM schema_version").fetchone()
                    current = int(row["version"]) if row else 0
                for path in files:
                    version = int(path.name.split("_", 1)[0])
                    if version <= current:
                        continue
                    sql = path.read_text(encoding="utf-8")
                    for statement in _split_statements(sql):
                        conn.execute(statement)
                    if has_table:
                        conn.execute("UPDATE schema_version SET version=?", (version,))
                    else:
                        conn.execute("INSERT INTO schema_version(version) VALUES (?)", (version,))
                        has_table = True
                    current = version
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    # --- чтение ---------------------------------------------------------
    def fetch_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self.conn.execute(sql, params).fetchall())

    def fetch_one(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(sql, params).fetchone()

    # --- запись ---------------------------------------------------------
    def write(self, func: Callable[[sqlite3.Connection], T]) -> T:
        with self._lock:
            conn = self.conn
            conn.execute("BEGIN IMMEDIATE")
            try:
                result = func(conn)
                conn.execute("COMMIT")
                return result
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def healthcheck(self) -> bool:
        try:
            row = self.fetch_one("SELECT version FROM schema_version")
            return row is not None
        except sqlite3.Error:
            return False

    def size_ratio(self) -> float:
        """Заполнение БД относительно лимита 1.5 ГБ."""
        try:
            page_count = self.fetch_one("PRAGMA page_count")
            max_pages = self.fetch_one("PRAGMA max_page_count")
            if not page_count or not max_pages:
                return 0.0
            return float(page_count[0]) / float(max_pages[0] or 1)
        except sqlite3.Error:
            return 0.0

    def purge_retention(
        self,
        now_iso: str,
        reports_days: int = 30,
        events_days: int = 30,
        report_text_days: int = 7,
    ) -> None:
        """Ретенция §10: черновики/заметки 90 дней, модерация 180 дней.

        Артефакты и takedowns не удаляются. Просроченные challenge удаляются.
        reports/events — 30 дней по умолчанию (M-2).
        """
        reports_modifier = f"-{max(1, int(reports_days))} days"
        events_modifier = f"-{max(1, int(events_days))} days"
        text_modifier = f"-{max(1, int(report_text_days))} days"

        def _purge(conn: sqlite3.Connection) -> None:
            conn.execute("DELETE FROM challenges WHERE expires_at < ?", (now_iso,))
            # P1: свободный текст жалобы (может содержать ПДн) живёт 7 дней,
            # сама запись и решение остаются.
            conn.execute(
                "UPDATE reports SET detail='' WHERE detail<>'' AND created_at < datetime(?, ?)",
                (now_iso, text_modifier),
            )
            conn.execute(
                "DELETE FROM reports WHERE created_at < datetime(?, ?)", (now_iso, reports_modifier)
            )
            conn.execute(
                "DELETE FROM events WHERE ts < datetime(?, ?)", (now_iso, events_modifier)
            )
            conn.execute(
                "DELETE FROM internal_notes WHERE created_at < datetime(?, '-90 days')", (now_iso,)
            )
            # Лог модерации ссылается на draft; чтобы удалить draft по ретенции,
            # сначала удаляем его записи лога (компромисс между 90 и 180 днями,
            # см. docs/DECISIONS.md).
            conn.execute(
                "DELETE FROM moderation_log WHERE draft_id IN ("
                "SELECT id FROM drafts WHERE status IN ('rejected', 'quarantined')"
                " AND created_at < datetime(?, '-90 days'))",
                (now_iso,),
            )
            conn.execute(
                "DELETE FROM drafts WHERE status IN ('rejected', 'quarantined') "
                "AND created_at < datetime(?, '-90 days')",
                (now_iso,),
            )
            conn.execute(
                "DELETE FROM moderation_log WHERE created_at < datetime(?, '-180 days')", (now_iso,)
            )
            conn.execute(
                "DELETE FROM idempotency WHERE created_at < datetime(?, '-1 day')", (now_iso,)
            )

        self.write(_purge)


def _split_statements(sql: str) -> list[str]:
    # Убираем SQL-комментарии до разбиения: в них бывают точки с запятой.
    without_comments = "\n".join(line.split("--", 1)[0] for line in sql.splitlines())
    return [chunk.strip() for chunk in without_comments.split(";") if chunk.strip()]


def ensure_parent(path: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
