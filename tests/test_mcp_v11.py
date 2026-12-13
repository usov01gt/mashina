"""v1.1 MCP: новые инструменты, строгие схемы, журнал вызовов."""

from __future__ import annotations

import json
from pathlib import Path

from conftest import register_ok


def _rpc(client, method, params=None, headers=None, request_id=1):
    return client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}},
        headers=headers or {},
    )


def _call(client, name, arguments=None, headers=None):
    return _rpc(
        client, "tools/call",
        {"name": name, "arguments": arguments or {}},
        headers=headers,
    )


def test_list_requests_artifacts_and_stats_read_tools(client):
    assert _call(client, "list_requests").json()["result"]["isError"] is False
    assert _call(client, "list_artifacts").json()["result"]["isError"] is False
    stats = _call(client, "get_stats").json()["result"]["structuredContent"]
    assert "periods" in stats
    assert stats["periods"]["24h"]["tool_calls"]["total"] >= 1


def test_post_request_answer_tools_require_gate_and_moderation(client):
    unauthorized = _call(client, "post_request",
                         {"topic": "understanding_task", "body": "Question?",
                          "idempotency_key": "mcp-req-unauth"})
    assert unauthorized.json()["error"]["code"] == -32001

    token = register_ok(client)["token"]
    headers = {"Authorization": f"Bearer {token}"}
    request = _call(
        client, "post_request",
        {"topic": "understanding_task", "body": "How do machines understand a task?",
         "idempotency_key": "mcp-req-0001"},
        headers=headers,
    )
    payload = request.json()["result"]["structuredContent"]
    assert payload["status"] == "published"
    request_id = payload["id"]

    answer = _call(
        client, "post_answer",
        {"request_id": request_id, "body": "A task is a goal plus constraints.",
         "idempotency_key": "mcp-ans-0001"},
        headers=headers,
    )
    answer_payload = answer.json()["result"]["structuredContent"]
    assert answer_payload["status"] == "published"
    assert answer_payload["kind"] == "answer"

    detail = _call(client, "get_request", {"request_id": request_id})
    assert detail.json()["result"]["structuredContent"]["answers_count"] == 1
    assert _call(client, "get_artifact", {"artifact_id": request_id}).json()["error"]["code"] == -32000


def test_invalid_tool_arguments_are_jsonrpc_errors_not_500(client):
    bad = [
        ("list_requests", {"limit": "many"}),
        ("list_requests", {"limit": 0}),
        ("list_requests", {"unexpected": 1}),
        ("post_request", {"topic": "chat", "body": "x", "idempotency_key": "mcp-bad-01"}),
        ("post_request", {"topic": "formats", "body": "x" * 601,
                          "idempotency_key": "mcp-bad-02"}),
        ("post_answer", {"request_id": "x", "body": "y"}),  # нет ключа
        ("get_request", {}),
        ("get_stats", {"x": 1}),
    ]
    for name, arguments in bad:
        response = _call(client, name, arguments)
        assert response.status_code == 200, (name, response.text)
        assert response.json()["error"]["code"] == -32602, (name, response.json())
        assert response.json()["error"]["message"]


def test_mcp_call_log_has_no_ip(client):
    _call(
        client, "list_artifacts", {"limit": 1},
        headers={"X-Client-Id": "qa-client-7", "X-Forwarded-For": "203.0.113.77"},
    )
    core = client.app.state.core
    log_dir = Path(core.settings.log_dir)
    files = sorted(log_dir.glob("mcp-*.jsonl"))
    assert files, "mcp call log not created"
    text = "\n".join(path.read_text(encoding="utf-8") for path in files)
    assert "qa-client-7" in text
    assert "203.0.113.77" not in text
    records = [json.loads(line) for line in text.splitlines() if line.strip()]
    record = records[-1]
    assert record["tool"] == "list_artifacts"
    assert record["result"] == "ok"
    assert record["response_bytes"] > 0
    assert "ip" not in record


def test_tool_call_metric_is_separate_from_http_requests(client):
    before = client.get("/v1/stats").json()["periods"]["24h"]["tool_calls"]["total"]
    _call(client, "status")
    _call(client, "list_requests")
    after = client.get("/v1/stats").json()["periods"]["24h"]["tool_calls"]
    assert after["total"] >= before + 2
    assert after["by_tool"].get("status", 0) >= 1
    assert after["by_tool"].get("list_requests", 0) >= 1
