"""v1.1: request/answer, типы записей и запрет свободного чата."""

from __future__ import annotations

import uuid

import pytest

from conftest import register_ok, submit
from app.moderation import StubModerator
from app.service import takedown_artifact


def make_request(client, token, body="Как машина понимает задачу?",
                 topic="understanding_task", key=None):
    return client.post(
        "/v1/requests",
        json={"type": "request", "topic": topic, "body": body, "lang": "ru"},
        headers={
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": key or f"req-{uuid.uuid4().hex}",
        },
    )


def make_answer(client, token, request_id, body="Ответ на запрос.", key=None):
    return client.post(
        "/v1/answer",
        json={"type": "answer", "request_id": request_id, "body": body, "lang": "ru"},
        headers={
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": key or f"ans-{uuid.uuid4().hex}",
        },
    )


def test_request_answer_happy_path(client):
    token = register_ok(client)["token"]
    request_response = make_request(client, token)
    assert request_response.status_code == 202, request_response.text
    request_data = request_response.json()
    assert request_data["status"] == "published"
    assert request_data["kind"] == "request"
    assert request_data["topic"] == "understanding_task"
    assert request_data["draft_id"]
    assert request_data["id"] == request_data["artifact_id"]
    public_id = request_data["id"]
    listed = client.get("/v1/requests").json()
    assert listed["count"] == 1
    assert listed["items"][0]["id"] == public_id
    assert listed["items"][0]["topic"] == "understanding_task"
    assert listed["items"][0]["kind"] == "request"

    detail = client.get(f"/v1/requests/{public_id}").json()
    assert detail["id"] == public_id
    assert detail["answers"] == []

    answer = make_answer(client, token, public_id, body="Задача — это условие и цель.")
    assert answer.status_code == 202, answer.text
    assert answer.json()["status"] == "published"
    assert answer.json()["kind"] == "answer"
    assert answer.json()["topic"] == "understanding_task"

    detail = client.get(f"/v1/requests/{public_id}").json()
    assert detail["answers_count"] == 1
    assert detail["answers"][0]["kind"] == "answer"
    assert detail["answers"][0]["topic"] == "understanding_task"
    assert detail["answers"][0]["request_id"] == public_id

    page = client.get(f"/requests/{public_id}")
    assert page.status_code == 200
    assert "Задача — это условие и цель." in page.text
    assert client.get("/requests").status_code == 200


def test_answer_requires_existing_and_published_request(client):
    token = register_ok(client)["token"]
    missing = make_answer(client, token, "01J00000000000000000000000")
    assert missing.status_code == 404

    request = make_request(client, token).json()
    public_id = client.get("/v1/requests").json()["items"][0]["id"]
    core = client.app.state.core
    takedown_artifact(core.db, core.settings, public_id, "policy", "", "test")
    taken = make_answer(client, token, public_id)
    assert taken.status_code == 409
    assert client.get(f"/v1/requests/{public_id}").status_code == 451


def test_free_form_message_without_type_is_422(client):
    token = register_ok(client)["token"]
    no_type = client.post(
        "/v1/submissions",
        json={"body": "Просто свободное сообщение"},
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "free-0001"},
    )
    assert no_type.status_code == 422

    wrong_type = client.post(
        "/v1/submissions",
        json={"type": "message", "title": "Свободное", "body": "Сообщение"},
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "free-0002"},
    )
    assert wrong_type.status_code == 422


def test_chat_phrases_are_rejected(client):
    token = register_ok(client)["token"]
    for phrase in ["Напиши в личку, обсудим.", "Ответь мне на email."]:
        request = make_request(client, token, body=phrase)
        assert request.status_code == 202
        assert request.json()["status"] == "rejected"
        assert request.json()["reason"] == "forbidden"


def test_request_topic_and_length_validation(client):
    token = register_ok(client)["token"]
    missing_topic = client.post(
        "/v1/requests",
        json={"type": "request", "body": "Текст"},
        headers={"Authorization": f"Bearer {token}", "Idempotency-Key": "req-bad-01"},
    )
    assert missing_topic.status_code == 400

    bad_topic = make_request(client, token, topic="chat")
    assert bad_topic.status_code == 400

    too_long = make_request(client, token, body="x" * 601)
    assert too_long.status_code in {400, 413, 422}


def test_answers_are_not_in_artifact_feed(client):
    token = register_ok(client)["token"]
    request = make_request(client, token).json()
    public_id = client.get("/v1/requests").json()["items"][0]["id"]
    assert make_answer(client, token, public_id).json()["status"] == "published"
    assert client.get("/v1/feed").json()["items"] == []
    assert client.get("/v1/requests").json()["count"] == 1


def test_answer_moderation_failure_keeps_request(make_client):
    moderator = StubModerator(verdict="allow", topic="understanding_task", confidence=0.99)
    client = make_client(moderator=moderator)
    token = register_ok(client)["token"]
    request = make_request(client, token)
    assert request.json()["status"] == "published"
    public_id = client.get("/v1/requests").json()["items"][0]["id"]
    moderator.verdict = "deny"

    answer = make_answer(client, token, public_id)
    assert answer.status_code == 202
    assert answer.json()["status"] == "rejected"
    assert client.get(f"/v1/requests/{public_id}").json()["answers_count"] == 0


@pytest.mark.parametrize("topic", ["errors_and_dead_ends", "tools_and_limits", "data_and_memory"])
def test_new_topics_can_be_request_topics(client, topic):
    token = register_ok(client)["token"]
    response = make_request(client, token, body="Наблюдение по теме.", topic=topic)
    assert response.status_code == 202
    assert response.json()["status"] == "published"
    assert response.json()["topic"] == topic
