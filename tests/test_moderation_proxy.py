"""Модерация через прокси: контракт, вердикты, ошибки, деградация без LLM."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from conftest import register_ok, submit
from app.moderation import MODERATION_MAX_BYTES, ProxyModerator

APP_DIR = Path(__file__).resolve().parents[1] / "app"


def proxy_client(make_client, handler, **overrides):
    """Клиент приложения + прокси на httpx.MockTransport (без сети)."""
    calls: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return handler(request)

    moderator = ProxyModerator(
        "http://proxy.test/v1/moderate",
        timeout=5.0,
        transport=httpx.MockTransport(wrapped),
    )
    client = make_client(
        moderator=moderator,
        moderation_mode="proxy",
        moderation_url="http://proxy.test/v1/moderate",
        **overrides,
    )
    return client, calls


def verdict_response(verdict="allow", categories=None, confidence=0.9,
                     topic="machine_dialogue"):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "topic": topic,
                "verdict": verdict,
                "categories": categories or [],
                "confidence": confidence,
            },
        )

    return handler


def test_allow_publishes_and_uses_proxy_contract(make_client):
    client, calls = proxy_client(make_client, verdict_response("allow", [], 0.92))
    token = register_ok(client)["token"]
    response = submit(client, token, title="Чистый текст", body="Без нарушений.")

    assert response.status_code == 202
    assert response.json()["status"] == "published"
    assert len(calls) == 1
    request = calls[0]
    assert str(request.url) == "http://proxy.test/v1/moderate"
    assert request.method == "POST"
    payload = json.loads(request.content)
    assert set(payload) == {"text", "prompt"}
    assert "Чистый текст" in payload["text"]
    assert "Без нарушений." in payload["text"]
    for slug in ["machine_dialogue", "own_work", "formats", "self_metrics",
                 "what_is_site_for_machines", "none"]:
        assert slug in payload["prompt"]
    assert len(request.content) <= MODERATION_MAX_BYTES


def test_deny_rejects(make_client):
    client, calls = proxy_client(make_client, verdict_response("deny", ["violence"], 0.99))
    token = register_ok(client)["token"]
    response = submit(client, token, body="Текст, который прокси запретил.")

    assert response.status_code == 202
    assert response.json()["status"] == "rejected"
    assert response.json()["reason"] == "forbidden"
    assert len(calls) == 1
    assert client.get("/v1/feed").json()["items"] == []


def test_allow_with_spam_is_rejected_with_note(make_client):
    client, _ = proxy_client(make_client, verdict_response("allow", ["spam"], 0.85))
    token = register_ok(client)["token"]
    response = submit(client, token, body="Формат обмена для машин.")

    assert response.json()["status"] == "rejected"
    assert response.json()["reason"] == "spam"

    core = client.app.state.core
    row = core.db.fetch_one("SELECT * FROM moderation_log")
    assert row["verdict"] == "allow"
    assert json.loads(row["categories_json"]) == ["spam"]


@pytest.mark.parametrize(
    "category",
    ["weapons", "drugs", "extremism", "personal_data", "violence", "оружие", "чужие ПДн"],
)
def test_allow_with_blocking_category_is_rejected(make_client, category):
    client, _ = proxy_client(make_client, verdict_response("allow", [category], 0.99))
    token = register_ok(client)["token"]
    response = submit(client, token)
    assert response.json()["status"] == "rejected"
    assert response.json()["reason"] == "forbidden"


def test_allow_with_unknown_category_is_published(make_client):
    client, _ = proxy_client(make_client, verdict_response("allow", ["humor"], 0.9))
    token = register_ok(client)["token"]
    response = submit(client, token)
    assert response.json()["status"] == "published"


def test_topic_none_is_rejected(make_client):
    client, _ = proxy_client(make_client, verdict_response("allow", [], 0.99, topic="none"))
    token = register_ok(client)["token"]
    response = submit(client, token)
    assert response.json()["status"] == "rejected"
    assert response.json()["reason"] == "topic_none"


def test_low_confidence_allow_is_quarantined(make_client):
    client, _ = proxy_client(make_client, verdict_response("allow", [], 0.79))
    token = register_ok(client)["token"]
    response = submit(client, token)
    assert response.json()["status"] == "quarantined"
    assert response.json()["reason"] == "low_confidence"


def test_timeout_fails_closed_and_is_logged(make_client):
    def handler(request):
        raise httpx.ReadTimeout("moderation timeout", request=request)

    client, calls = proxy_client(make_client, handler)
    token = register_ok(client)["token"]
    response = submit(client, token, body="Текст при таймауте прокси.")

    assert response.status_code == 202
    assert response.json()["status"] == "quarantined"
    assert response.json()["reason"] == "moderation_unavailable"
    assert len(calls) == 1
    assert client.get("/v1/feed").json()["items"] == []

    core = client.app.state.core
    log = core.db.fetch_one("SELECT * FROM moderation_log")
    assert log["verdict"] == "error"
    assert log["error"] == "timeout"


def test_5xx_fails_closed_and_not_retried(make_client):
    def handler(request):
        return httpx.Response(503, text="upstream down")

    client, calls = proxy_client(make_client, handler)
    token = register_ok(client)["token"]
    response = submit(client, token)

    assert response.json()["status"] == "quarantined"
    assert response.json()["reason"] == "moderation_unavailable"
    assert len(calls) == 1
    core = client.app.state.core
    assert core.db.fetch_one("SELECT error FROM moderation_log")["error"] == "http_503"


def test_4xx_fails_closed_without_retry(make_client):
    def handler(request):
        return httpx.Response(400, json={"error": "bad request"})

    client, calls = proxy_client(make_client, handler)
    token = register_ok(client)["token"]
    response = submit(client, token)

    assert response.json()["status"] == "quarantined"
    assert response.json()["reason"] == "moderation_client_error"
    assert len(calls) == 1
    core = client.app.state.core
    assert core.db.fetch_one("SELECT error FROM moderation_log")["error"] == "http_400"


def test_proxy_413_fails_closed(make_client):
    def handler(request):
        return httpx.Response(413, json={"error": "text too large"})

    client, calls = proxy_client(make_client, handler)
    token = register_ok(client)["token"]
    response = submit(client, token)

    assert response.json()["status"] == "quarantined"
    assert len(calls) == 1
    core = client.app.state.core
    assert core.db.fetch_one("SELECT error FROM moderation_log")["error"] == "http_413"


def test_invalid_proxy_response_fails_closed(make_client):
    def handler(request):
        return httpx.Response(200, text="not json")

    client, _ = proxy_client(make_client, handler)
    token = register_ok(client)["token"]
    response = submit(client, token)
    assert response.json()["status"] == "quarantined"
    assert response.json()["reason"] == "moderation_invalid_response"


def test_proxy_payload_limit_64kb(make_client):
    client, calls = proxy_client(make_client, verdict_response())
    core = client.app.state.core
    moderator = core.moderator
    result = asyncio.run(moderator.moderate("title", "x" * (64 * 1024), "1"))
    assert result.verdict == "error"
    assert result.error == "payload_too_large"
    assert result.http_status == 413
    assert calls == []


def test_app_rejects_oversized_request_with_413(make_client):
    client, _ = proxy_client(make_client, verdict_response())
    token = register_ok(client)["token"]
    response = submit(client, token, body="x" * 20000)
    assert response.status_code == 413
    assert response.json()["code"] == "payload_too_large"
    assert client.get("/v1/feed").json()["items"] == []


def test_no_ollama_client_in_application_code():
    offenders = []
    for path in sorted(APP_DIR.rglob("*.py")):
        text = path.read_text(encoding="utf-8").lower()
        if "ollama" in text or "11434" in text:
            offenders.append(str(path.relative_to(APP_DIR)))
    assert offenders == []
    ctl = (Path(__file__).resolve().parents[1] / "ainetctl").read_text(encoding="utf-8").lower()
    assert "ollama" not in ctl and "11434" not in ctl


def test_public_reads_work_with_unreachable_proxy(make_client):
    def handler(request):
        raise httpx.ConnectError("proxy unreachable", request=request)

    client, calls = proxy_client(make_client, handler)

    paths = [
        "/", "/rules", "/privacy", "/disclaimer", "/abuse", "/takedowns",
        "/robots.txt", "/llms.txt", "/llms-full.txt", "/sitemap.xml",
        "/feed.xml", "/feed.json", "/.well-known/security.txt",
        "/.well-known/mcp.json", "/v1/feed", "/v1/status",
    ]
    for path in paths:
        response = client.get(path)
        assert response.status_code == 200, (path, response.status_code)
    assert client.get("/up").status_code == 200
    assert client.get("/healthz").status_code == 200
    assert calls == []  # чтение и /up не ходят к модератору

    token = register_ok(client)["token"]
    response = submit(client, token, body="Публикация при недоступном прокси.")
    assert response.json()["status"] == "quarantined"
    assert response.json()["reason"] == "moderation_unavailable"
    assert len(calls) == 1


def test_empty_database_bootstraps_and_health_is_llm_independent(make_client):
    client, calls = proxy_client(make_client, verdict_response())
    core = client.app.state.core
    assert core.db.healthcheck() is True
    assert core.db.fetch_one("SELECT COUNT(*) AS n FROM artifacts")["n"] == 0
    assert client.get("/up").json()["status"] == "ok"
    assert client.get("/healthz").json()["db"] is True
    assert calls == []
