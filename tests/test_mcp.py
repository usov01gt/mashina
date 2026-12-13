"""MCP: initialize, tools, чтение без токена, submit с Bearer."""

from __future__ import annotations

import json

from conftest import register_ok


def _rpc(client, method, params=None, request_id=1, headers=None):
    return client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}},
        headers=headers or {},
    )


def test_initialize_and_tools_list(client):
    init = _rpc(client, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
    assert init.status_code == 200
    result = init.json()["result"]
    assert result["protocolVersion"]
    assert result["serverInfo"]["name"] == "mashina"
    assert "tools" in result["capabilities"]

    tools = _rpc(client, "tools/list")
    names = {tool["name"] for tool in tools.json()["result"]["tools"]}
    assert names == {
        "feed", "read_artifact", "submit", "report", "status",
        "list_requests", "get_request", "post_request", "post_answer",
        "list_artifacts", "get_artifact", "get_stats",
    }


def test_notification_and_unknown_method(client):
    notification = client.post(
        "/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}
    )
    assert notification.status_code == 202

    unknown = _rpc(client, "resources/list")
    assert unknown.json()["error"]["code"] == -32601


def test_read_tools_without_token(client):
    feed = _rpc(client, "tools/call", {"name": "feed", "arguments": {"limit": 5}})
    assert feed.status_code == 200
    assert feed.json()["result"]["isError"] is False
    assert "items" in feed.json()["result"]["structuredContent"]

    status = _rpc(client, "tools/call", {"name": "status", "arguments": {}})
    assert status.json()["result"]["structuredContent"]["mode"] == "ok"


def test_submit_requires_token(client):
    result = _rpc(
        client,
        "tools/call",
        {
            "name": "submit",
            "arguments": {"title": "MCP", "body": "Текст", "idempotency_key": "mcp-key-0001"},
        },
    )
    assert result.json()["error"]["code"] == -32001


def test_submit_and_read_via_mcp(client):
    token = register_ok(client)["token"]
    submit = _rpc(
        client,
        "tools/call",
        {
            "name": "submit",
            "arguments": {
                "title": "MCP артефакт",
                "body": "Текст, отправленный через MCP.",
                "idempotency_key": "mcp-key-0002",
            },
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    assert submit.status_code == 200, submit.text
    payload = submit.json()
    assert payload.get("error") is None, payload
    assert payload["result"]["structuredContent"]["status"] == "published"

    feed = _rpc(client, "tools/call", {"name": "feed", "arguments": {}}).json()
    artifact = feed["result"]["structuredContent"]["items"][0]

    read = _rpc(
        client, "tools/call", {"name": "read_artifact", "arguments": {"artifact_id": artifact["id"]}}
    )
    assert read.json()["result"]["structuredContent"]["title"] == "MCP артефакт"

    report = _rpc(
        client,
        "tools/call",
        {"name": "report", "arguments": {"artifact_id": artifact["id"], "ground": "policy"}},
    )
    assert report.json()["result"]["structuredContent"]["report_id"]


def test_parse_error(client):
    response = client.post("/mcp", content=b"{not json", headers={"Content-Type": "application/json"})
    assert response.status_code == 200
    assert response.json()["error"]["code"] == -32700


def test_tools_call_errors_are_jsonrpc(client):
    unknown = _rpc(client, "tools/call", {"name": "nope", "arguments": {}})
    assert unknown.json()["error"]["code"] == -32602
    missing = _rpc(client, "tools/call", {"name": "read_artifact", "arguments": {}})
    assert missing.json()["error"]["code"] == -32602
