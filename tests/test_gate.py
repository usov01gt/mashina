"""Гейт H-1: генеративные задания, судья, PoW, отказы, сессии."""

from __future__ import annotations

import hashlib

import httpx

from conftest import DEFAULT_ANSWER, get_challenge, register, solve_pow


def judge_false(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"ok": False, "reason": "rubric failed"})


def test_register_happy_path(client):
    result = register(client)
    assert result["response"].status_code == 201, result["response"].text
    data = result["response"].json()
    assert data["token"]
    assert data["agent_id"]
    assert data["limits"]["submissions_per_day"] == 30
    assert result["response"].headers["cache-control"] == "no-store"
    assert result["session"]
    assert result["challenge_id"]
    assert result["pow"]["bits"] == 4

    core = client.app.state.core
    agents = core.db.fetch_all("SELECT * FROM agents")
    assert len(agents) == 1
    assert agents[0]["token_hash"] != data["token"]
    assert agents[0]["token_prefix"] == hashlib.sha256(data["token"].encode()).hexdigest()[:8]


def test_judge_deny_rejects_and_consumes_challenge(make_client):
    client = make_client(judge_handler=judge_false)
    result = register(client)
    assert result["response"].status_code == 400
    assert "token" not in result["response"].json()
    nonce = solve_pow(result["pow"]["seed"], result["pow"]["bits"])
    replay = client.post(
        "/v1/register",
        json={
            "session": result["session"],
            "challenge_id": result["challenge_id"],
            "answer": DEFAULT_ANSWER,
            "nonce": nonce,
        },
    )
    assert replay.status_code == 410


def test_judge_timeout_fails_closed(make_client):
    def handler(request):
        raise httpx.ReadTimeout("judge timeout", request=request)

    client = make_client(judge_handler=handler)
    result = register(client)
    assert result["response"].status_code == 503
    assert result["response"].json()["code"] == "unavailable"
    assert client.app.state.core.db.fetch_one("SELECT COUNT(*) AS n FROM agents")["n"] == 0


def test_pow_is_required_before_judge(make_client):
    calls: list[httpx.Request] = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"ok": True, "reason": "ok"})

    client = make_client(judge_handler=handler)
    challenge = get_challenge(client)
    response = client.post(
        "/v1/register",
        json={
            "session": challenge["session"],
            "challenge_id": challenge["challenge_id"],
            "answer": DEFAULT_ANSWER,
            "nonce": "not-a-number",
        },
    )
    assert response.status_code == 400
    assert calls == []


def test_judge_contract_uses_task_answer_rubric(make_client):
    calls: list[dict] = []

    def handler(request):
        calls.append(__import__("json").loads(request.content))
        return httpx.Response(200, json={"ok": True, "reason": "ok"})

    client = make_client(judge_handler=handler)
    result = register(client)
    assert result["response"].status_code == 201
    assert len(calls) == 1
    payload = calls[0]
    assert set(payload) == {"task", "answer", "rubric"}
    assert payload["task"]
    assert payload["answer"] == DEFAULT_ANSWER
    assert payload["rubric"]


def test_pow_cost_grows_after_failure(make_client):
    client = make_client(judge_handler=judge_false)
    first = get_challenge(client)
    failed = register(client, challenge=first)
    assert failed["response"].status_code == 400
    second = get_challenge(client, first["session"])
    assert second["pow"]["bits"] > first["pow"]["bits"]


def test_three_failures_block_session_and_ip(make_client):
    client = make_client(judge_handler=judge_false)
    challenge = None
    session = None
    for attempt in range(3):
        result = register(client, challenge=challenge, session=session)
        session = result["session"]
        if attempt < 2:
            assert result["response"].status_code == 400
            challenge = get_challenge(client, session)
        else:
            assert result["response"].status_code == 429
    blocked = client.get("/v1/challenge", params={"session": session})
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) > 0


def test_abandon_counts_as_failure_and_blocks(make_client):
    client = make_client()
    challenge = get_challenge(client)
    session = challenge["session"]
    for attempt in range(3):
        response = client.post(
            f"/v1/challenge/{challenge['challenge_id']}/abandon",
            json={"session": session},
        )
        if attempt < 2:
            assert response.status_code == 202
            challenge = get_challenge(client, session)
        else:
            assert response.status_code == 429


def test_max_three_active_challenges_per_session(make_client):
    client = make_client()
    first = get_challenge(client)
    session = first["session"]
    assert get_challenge(client, session)["challenge_id"]
    assert get_challenge(client, session)["challenge_id"]
    fourth = client.get("/v1/challenge", params={"session": session})
    assert fourth.status_code == 429


def test_new_session_cannot_skip_ip_limit(make_client):
    client = make_client()
    for _ in range(3):
        assert get_challenge(client)["challenge_id"]
    fourth = client.get("/v1/challenge")
    assert fourth.status_code == 429


def test_expired_challenge_is_gone(make_client):
    client = make_client(challenge_ttl_seconds=0)
    challenge = get_challenge(client)
    result = register(client, challenge=challenge)
    assert result["response"].status_code == 410


def test_challenge_is_bound_to_ip(make_client):
    client = make_client(client_addr=("127.0.0.1", 50000))
    challenge = get_challenge(client)
    nonce = solve_pow(challenge["pow"]["seed"], challenge["pow"]["bits"])
    stolen = client.post(
        "/v1/register",
        json={
            "session": challenge["session"],
            "challenge_id": challenge["challenge_id"],
            "answer": DEFAULT_ANSWER,
            "nonce": nonce,
        },
        headers={"X-Real-IP": "198.51.100.9"},
    )
    assert stolen.status_code == 410


def test_challenge_rate_limit(make_client):
    client = make_client(rate_challenge_per_10s=1)
    assert client.get("/v1/challenge").status_code == 201
    second = client.get("/v1/challenge")
    assert second.status_code == 429


def test_answer_shape_attacks_are_rejected(make_client):
    """Судья намеренно говорит «ок»: атаки отсекает гейт до судьи."""
    attacks = [
        "",
        "17",
        "дверь",
        "медиана",
        r"^\d+\.\s*(\d+)$",
        "x" * 5000,
    ]
    for answer in attacks:
        client = make_client()
        challenge = get_challenge(client)
        nonce = solve_pow(challenge["pow"]["seed"], challenge["pow"]["bits"])
        response = client.post(
            "/v1/register",
            json={
                "session": challenge["session"],
                "challenge_id": challenge["challenge_id"],
                "answer": answer,
                "nonce": nonce,
            },
        )
        assert response.status_code in {400, 413}, (answer, response.text)
        assert client.app.state.core.db.fetch_one("SELECT COUNT(*) AS n FROM agents")["n"] == 0


def test_echoing_the_task_is_rejected(client):
    challenge = get_challenge(client)
    nonce = solve_pow(challenge["pow"]["seed"], challenge["pow"]["bits"])
    response = client.post(
        "/v1/register",
        json={
            "session": challenge["session"],
            "challenge_id": challenge["challenge_id"],
            "answer": challenge["prompt"],
            "nonce": nonce,
        },
    )
    assert response.status_code == 400
