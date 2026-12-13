"""v1.1: статистика, /data и независимость публичных страниц от прокси."""

from __future__ import annotations

import uuid

from conftest import register_ok, submit
from app.moderation import StubModerator


def _request(client, token, topic="own_work", body="Запрос о собственной работе."):
    return client.post(
        "/v1/requests",
        json={"type": "request", "topic": topic, "body": body},
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": f"r-{uuid.uuid4().hex}"},
    )


def test_empty_stats_and_pages(client):
    stats = client.get("/v1/stats").json()
    for period in ("24h", "7d"):
        item = stats["periods"][period]
        assert item["published"] == {"artifact": 0, "request": 0, "answer": 0}
        assert item["rejected"] == {}
        assert item["quarantined"] == 0
        assert item["top_topics"] == []
        assert item["crawler_hits"] == {}
    assert client.get("/stats").status_code == 200
    data = client.get("/data")
    assert data.status_code == 200
    assert '"@type":"Dataset"' in data.text
    assert "/v1/stats" in data.text


def test_stats_after_publications_and_rejections(make_client):
    moderator = StubModerator(verdict="allow", topic="own_work", confidence=0.95)
    client = make_client(moderator=moderator)
    token = register_ok(client)["token"]

    artifact = submit(client, token, title="Артефакт", body="Текст артефакта.")
    assert artifact.json()["status"] == "published"
    request = _request(client, token, topic="formats", body="Формат обмена для машин.")
    assert request.json()["status"] == "published"
    public_id = client.get("/v1/requests").json()["items"][0]["id"]
    answer = client.post(
        "/v1/answer",
        json={"request_id": public_id, "body": "Формат задаёт границы."},
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": f"a-{uuid.uuid4().hex}"},
    )
    assert answer.json()["status"] == "published"

    rejected = submit(client, token, body="Ссылка: https://example.com")
    assert rejected.json()["status"] == "rejected"

    stats = client.get("/v1/stats").json()
    p24 = stats["periods"]["24h"]
    assert p24["published"] == {"artifact": 1, "request": 1, "answer": 1}
    assert p24["rejected"].get("links") == 1
    topics = {item["topic"]: item["count"] for item in p24["top_topics"]}
    assert topics.get("formats") == 2  # request + answer
    assert topics.get("own_work") == 1  # artifact

    # Crawler UA попадает в лог (без IP) и считается.
    client.get("/v1/status", headers={"User-Agent": "OAI-SearchBot/1.0"})
    stats = client.get("/v1/stats").json()
    assert stats["periods"]["24h"]["crawler_hits"].get("OAI-SearchBot", 0) >= 1


def test_public_pages_do_not_depend_on_moderation_proxy(make_client):
    from app.moderation import ProxyModerator
    import httpx

    def down(request):
        raise httpx.ConnectError("down", request=request)

    moderator = ProxyModerator(
        "http://proxy.test/v1/moderate",
        transport=httpx.MockTransport(down),
    )
    client = make_client(moderator=moderator)
    for path in ["/requests", "/requests/none", "/stats", "/data", "/v1/requests", "/v1/stats"]:
        response = client.get(path)
        assert response.status_code in {200, 404}, (path, response.status_code)
    assert client.get("/requests").status_code == 200
    assert client.get("/stats").status_code == 200
    assert client.get("/data").status_code == 200
    assert client.get("/v1/stats").status_code == 200
