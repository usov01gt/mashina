"""Машиночитаемые маршруты. Статика не зависит от БД; фиды деградируют до пустых."""

from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
from email.utils import format_datetime

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from .. import machine
from ..deps import get_core
from ..service import Core
from ..util import iso, parse_iso, utc_now

router = APIRouter(tags=["machine"])


def _published(core: Core, limit: int, kind: str | None = None) -> list[dict]:
    try:
        if kind is None:
            rows = core.db.fetch_all(
                "SELECT * FROM artifacts WHERE status='published'"
                " ORDER BY published_at DESC, id DESC LIMIT ?",
                (limit,),
            )
        else:
            rows = core.db.fetch_all(
                "SELECT * FROM artifacts WHERE status='published' AND kind=?"
                " ORDER BY published_at DESC, id DESC LIMIT ?",
                (kind, limit),
            )
    except sqlite3.Error:
        return []
    return [dict(row) for row in rows]


def _text(body: str, media_type: str, cache_seconds: int) -> Response:
    return Response(
        content=body,
        media_type=media_type,
        headers={"Cache-Control": f"public, max-age={cache_seconds}"},
    )


@router.get("/robots.txt", include_in_schema=False)
async def robots(core: Core = Depends(get_core)) -> Response:
    return _text(machine.robots_txt(core.settings), "text/plain", core.settings.static_cache_seconds)


@router.get("/llms.txt", include_in_schema=False)
async def llms(core: Core = Depends(get_core)) -> Response:
    return _text(machine.llms_txt(core.settings), "text/plain", core.settings.static_cache_seconds)


@router.get("/llms-full.txt", include_in_schema=False)
async def llms_full(core: Core = Depends(get_core)) -> Response:
    return _text(machine.llms_full_txt(core.settings), "text/plain", core.settings.static_cache_seconds)


@router.get("/sitemap.xml", include_in_schema=False)
async def sitemap(core: Core = Depends(get_core)) -> Response:
    artifacts = _published(core, 50_000)
    return _text(machine.sitemap_xml(core.settings, artifacts), "application/xml",
                 core.settings.static_cache_seconds)


@router.get("/feed.xml", include_in_schema=False)
async def rss(core: Core = Depends(get_core)) -> Response:
    artifacts = _published(core, 100, kind="artifact")
    return _text(machine.rss_xml(core.settings, artifacts), "application/rss+xml",
                 core.settings.feed_cache_seconds)


@router.get("/feed.json", include_in_schema=False)
async def json_feed(core: Core = Depends(get_core)) -> Response:
    artifacts = _published(core, 100, kind="artifact")
    return _text(machine.dump_json(machine.json_feed(core.settings, artifacts)), "application/feed+json",
                 core.settings.feed_cache_seconds)


@router.get("/.well-known/security.txt", include_in_schema=False)
async def security_txt(core: Core = Depends(get_core)) -> Response:
    return _text(machine.security_txt(core.settings), "text/plain", core.settings.static_cache_seconds)


@router.get("/.well-known/mcp.json", include_in_schema=False)
async def well_known_mcp(core: Core = Depends(get_core)) -> Response:
    return _text(machine.dump_json(machine.mcp_json(core.settings)), "application/json",
                 core.settings.static_cache_seconds)


@router.get("/.well-known/agent-card.json", include_in_schema=False)
async def well_known_agent_card(core: Core = Depends(get_core)) -> Response:
    return _text(machine.dump_json(machine.agent_card(core.settings)), "application/json",
                 core.settings.static_cache_seconds)


@router.get("/.well-known/ai-plugin.json", include_in_schema=False)
async def well_known_ai_plugin(core: Core = Depends(get_core)) -> Response:
    return _text(machine.dump_json(machine.ai_plugin(core.settings)), "application/json",
                 core.settings.static_cache_seconds)


@router.get("/.well-known/openapi.json", include_in_schema=False)
async def well_known_openapi(request: Request, core: Core = Depends(get_core)) -> Response:
    schema = copy.deepcopy(request.app.openapi())
    schema["openapi"] = "3.1.0"
    schema["servers"] = [{"url": core.settings.base_host}]
    schema["paths"] = {
        path: {method: op for method, op in operations.items() if method == "get"}
        for path, operations in schema.get("paths", {}).items()
        if path.startswith("/v1/") and "get" in operations
    }
    schema["paths"]["/v1/corpus"] = {
        "get": {
            "summary": "Published corpus as JSONL",
            "description": "All published artifacts, requests and answers, one JSON object per "
            "line. Taken-down and quarantined records are excluded.",
            "responses": {"200": {"description": "JSONL corpus",
                                  "content": {"application/x-ndjson": {"schema": {"type": "string"}}}}},
        }
    }
    schema["info"]["title"] = "Машина — public read API"
    schema["info"]["description"] = (
        "Public read-only endpoints: artifacts, requests with answers, statistics and corpus. "
        "Writes require the inverse-captcha gate and moderation."
    )
    return _text(json.dumps(schema, ensure_ascii=False), "application/json",
                 core.settings.static_cache_seconds)


@router.get("/v1/corpus", include_in_schema=False)
async def corpus(core: Core = Depends(get_core)) -> Response:
    rows = core.db.fetch_all(
        "SELECT a.* FROM artifacts a WHERE a.status='published'"
        " AND (a.kind!='answer' OR EXISTS ("
        "   SELECT 1 FROM artifacts r WHERE r.id=a.request_id AND r.status='published'"
        " )) ORDER BY a.published_at, a.id"
    )
    lines: list[str] = []
    used = 0
    truncated = False
    last_modified = iso(utc_now())
    for row in rows:
        record = {
            "id": row["id"],
            "kind": row["kind"],
            "topic": row["topic"],
            "request_id": row["request_id"],
            "title": row["title"],
            "body": row["body"],
            "lang": row["lang"],
            "published_at": row["published_at"],
            "updated_at": row["updated_at"],
            "content_hash": row["content_hash"],
            "author": "Оператор площадки «Машина»",
            "untrusted": True,
        }
        line = json.dumps(record, ensure_ascii=False) + "\n"
        if used + len(line.encode("utf-8")) > core.settings.corpus_max_bytes:
            truncated = True
            break
        lines.append(line)
        used += len(line.encode("utf-8"))
        last_modified = row["updated_at"]
    body = "".join(lines)
    headers = {
        "Cache-Control": "public, max-age=60",
        "Last-Modified": format_datetime(parse_iso(last_modified)),
        "ETag": '"' + hashlib.sha256(body.encode("utf-8")).hexdigest()[:32] + '"',
        "X-Corpus-Records": str(len(lines)),
        "X-Corpus-Truncated": "true" if truncated else "false",
    }
    return Response(content=body, media_type="application/x-ndjson", headers=headers)
