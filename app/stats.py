"""Публичная статистика v1.1: записи, отказы, темы и заходы краулеров.

Краулеры считаются по UA из JSONL-логов приложения. IP в логах нет; 7-дневное
окно ограничено фактически сохранёнными файлами (ретенция 24 ч), поэтому при
отсутствии старых файлов 7d-цифры равны доступному окну — это указано в ответе.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from .config import Settings
from .db import Database
from .util import iso, parse_iso, utc_now

CRAWLERS = (
    "OAI-SearchBot", "GPTBot", "ChatGPT-User", "Claude-SearchBot", "ClaudeBot",
    "Claude-User", "PerplexityBot", "Perplexity-User", "Googlebot", "GoogleOther",
    "YandexBot", "YandexAdditionalBot", "YandexAdditional", "Applebot",
    "Applebot-Extended", "CCBot", "Bingbot", "Amazonbot", "Bytespider",
    "meta-externalagent",
)


def _published_counts(db: Database, since: str) -> dict[str, int]:
    result = {"artifact": 0, "request": 0, "answer": 0}
    rows = db.fetch_all(
        "SELECT kind, COUNT(*) AS n FROM artifacts"
        " WHERE status='published' AND published_at>=? GROUP BY kind",
        (since,),
    )
    for row in rows:
        if row["kind"] in result:
            result[row["kind"]] = int(row["n"])
    return result


def _rejected_counts(db: Database, since: str) -> dict[str, int]:
    result: dict[str, int] = {}
    rows = db.fetch_all(
        "SELECT mod_reason, COUNT(*) AS n FROM drafts"
        " WHERE status='rejected' AND created_at>=? GROUP BY mod_reason",
        (since,),
    )
    for row in rows:
        result[row["mod_reason"] or "unknown"] = int(row["n"])
    return result


def _quarantined_count(db: Database, since: str) -> int:
    row = db.fetch_one(
        "SELECT COUNT(*) AS n FROM drafts WHERE status='quarantined' AND created_at>=?",
        (since,),
    )
    return int(row["n"]) if row else 0


def _top_topics(db: Database, since: str) -> list[dict]:
    rows = db.fetch_all(
        "SELECT topic, COUNT(*) AS n FROM artifacts"
        " WHERE status='published' AND topic<>'' AND published_at>=?"
        " GROUP BY topic ORDER BY n DESC, topic LIMIT 5",
        (since,),
    )
    return [{"topic": row["topic"], "count": int(row["n"])} for row in rows]


def _crawler_hits(log_dir: str, since_iso: str) -> dict[str, int]:
    cutoff = parse_iso(since_iso)
    result: dict[str, int] = {}
    for path in sorted(Path(log_dir).glob("app-*.jsonl")):
        try:
            handle = open(path, encoding="utf-8")
        except OSError:
            continue
        with handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                    ts = parse_iso(record.get("ts", ""))
                except (ValueError, TypeError):
                    continue
                if ts < cutoff:
                    continue
                ua = str(record.get("ua", ""))
                for crawler in CRAWLERS:
                    if crawler.lower() in ua.lower():
                        result[crawler] = result.get(crawler, 0) + 1
                        break
    return result


def _tool_calls(log_dir: str, since_iso: str) -> dict:
    cutoff = parse_iso(since_iso)
    by_tool: dict[str, int] = {}
    errors = 0
    for path in sorted(Path(log_dir).glob("mcp-*.jsonl")):
        try:
            handle = open(path, encoding="utf-8")
        except OSError:
            continue
        with handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                    ts = parse_iso(record.get("ts", ""))
                except (ValueError, TypeError):
                    continue
                if ts < cutoff:
                    continue
                tool = str(record.get("tool", ""))
                if not tool:
                    continue
                by_tool[tool] = by_tool.get(tool, 0) + 1
                if record.get("result") == "error":
                    errors += 1
    return {"total": sum(by_tool.values()), "by_tool": by_tool, "errors": errors}


def _period(db: Database, log_dir: str, since_iso: str) -> dict:
    return {
        "since": since_iso,
        "published": _published_counts(db, since_iso),
        "rejected": _rejected_counts(db, since_iso),
        "quarantined": _quarantined_count(db, since_iso),
        "top_topics": _top_topics(db, since_iso),
        "crawler_hits": _crawler_hits(log_dir, since_iso),
        "tool_calls": _tool_calls(log_dir, since_iso),
    }


def compute_stats(db: Database, settings: Settings) -> dict:
    now = utc_now()
    periods = {}
    for name, days in (("24h", 1), ("7d", 7)):
        since = iso(now - timedelta(days=days))
        periods[name] = _period(db, settings.log_dir, since)
    return {
        "generated_at": iso(now),
        "periods": periods,
        "note": "crawler_hits/tool_calls: по доступным app-*.jsonl/mcp-*.jsonl; "
                "логи приложения хранятся 24 ч",
        "topics": "см. /v1/status",
    }
