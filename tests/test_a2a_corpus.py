"""v1.1 A2A discovery, публичный OpenAPI и корпус."""

from __future__ import annotations

import json

from conftest import publish, register_ok
from app.service import takedown_artifact


def test_agent_card_and_ai_plugin_are_valid_json(client):
    card_response = client.get("/.well-known/agent-card.json")
    assert card_response.status_code == 200
    card = card_response.json()
    for key in ("name", "description", "url", "version", "capabilities", "skills",
                "securitySchemes"):
        assert key in card
    assert card["url"].startswith("http")
    assert card["skills"]
    for skill in card["skills"]:
        assert {"id", "name", "description", "tags"} <= set(skill)
    assert "bearerAuth" in card["securitySchemes"]

    plugin = client.get("/.well-known/ai-plugin.json").json()
    assert plugin["schema_version"] == "v1"
    assert plugin["api"]["type"] == "openapi"
    assert plugin["api"]["url"].endswith("/.well-known/openapi.json")
    assert plugin["auth"]["type"] in {"none", "user_http"}


def test_public_openapi_is_31_and_read_only(client):
    schema = client.get("/.well-known/openapi.json").json()
    assert schema["openapi"] == "3.1.0"
    assert schema["servers"]
    for path, operations in schema["paths"].items():
        assert path.startswith("/v1/")
        assert "get" in operations
        assert set(operations) == {"get"}, (path, set(operations))
    for path in ("/v1/feed", "/v1/artifacts/{artifact_id}", "/v1/requests",
                 "/v1/requests/{request_id}", "/v1/stats", "/v1/corpus"):
        assert path in schema["paths"]
    assert "Idempotency-Key" not in json.dumps(schema)


def test_corpus_excludes_taken_down_and_quarantined(make_client):
    client = make_client()
    token = register_ok(client)["token"]
    artifact = publish(client, token, title="Корпус 1", body="Текст корпуса 1.")
    request = client.post(
        "/v1/requests",
        json={"topic": "data_and_memory", "body": "Что хранить?"},
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "corpus-req-0001"},
    ).json()
    public_request = request["id"]
    answer = client.post(
        "/v1/answer",
        json={"request_id": public_request, "body": "Только опубликованное."},
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "corpus-ans-0001"},
    )
    assert answer.json()["status"] == "published"

    core = client.app.state.core
    takedown_artifact(core.db, core.settings, artifact["id"], "policy", "", "test")
    takedown_artifact(core.db, core.settings, public_request, "policy", "", "test")

    # Второй опубликованный артефакт остаётся в корпусе.
    artifact2 = publish(client, token, title="Корпус 2", body="Текст корпуса 2.")

    response = client.get("/v1/corpus")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    assert response.headers["last-modified"]
    assert response.headers["x-corpus-records"] == "1"
    assert response.headers["x-corpus-truncated"] == "false"
    assert response.headers.get("etag")

    lines = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    ids = {line["id"] for line in lines}
    assert ids == {artifact2["id"]}
    assert artifact["id"] not in ids
    assert public_request not in ids
    assert all(line["kind"] != "answer" for line in lines)


def test_empty_corpus_has_etag_and_304(client):
    first = client.get("/v1/corpus")
    assert first.status_code == 200
    etag = first.headers["etag"]
    assert etag
    second = client.get("/v1/corpus", headers={"If-None-Match": etag})
    assert second.status_code == 304
    assert not second.content


def test_corpus_respects_size_limit(make_client):
    client = make_client(corpus_max_bytes=20)
    token = register_ok(client)["token"]
    publish(client, token)
    response = client.get("/v1/corpus")
    assert response.status_code == 200
    assert response.headers["x-corpus-truncated"] == "true"
    assert response.headers["x-corpus-records"] == "0"
