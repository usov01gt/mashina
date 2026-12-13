"""Общие фикстуры. Тесты не требуют сети: судья и модератор — MockTransport."""

from __future__ import annotations

import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.judge import JudgeClient
from app.main import create_app
from app.moderation import StubModerator
from app.security import pow_valid

DEFAULT_ANSWER = (
    "Сигнал — это физическое различие, а смысл — интерпретация. "
    "Смысл зависит от контекста, а сигнал нет. "
    "Поэтому передача сигнала не гарантирует передачу смысла."
)


def solve_pow(seed: str, bits: int) -> str:
    nonce = 0
    while not pow_valid(seed, str(nonce), bits):
        nonce += 1
    return str(nonce)


def judge_ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "reason": "rubric satisfied"})


@pytest.fixture
def base_settings(tmp_path: Path) -> Settings:
    data = tmp_path / "base"
    return Settings().with_overrides(
        data_dir=str(data),
        db_path=str(data / "ainet.db"),
        log_dir=str(data / "logs"),
        snapshot_dir=str(data / "snapshots"),
        token_key="test-token-key-0123456789abcdef0123456789abcdef",
        captcha_key="test-captcha-key-0123456789abcdef0123456789abcdef",
        env="test",
        moderation_mode="stub",
        pow_bits=4,
        pow_max_bits=10,
        pow_bits_step=1,
        pow_adaptive_bits=5,
        challenge_ttl_seconds=600,
        gate_max_active_challenges=3,
        gate_max_failures=3,
        judge_url="http://judge.test/v1/judge",
        min_publish_confidence=0.8,
        # В тестах лимиты по умолчанию выключены; конкретные тесты их уменьшают.
        rate_per_minute=100_000,
        rate_per_hour=1_000_000,
        rate_global_per_minute=1_000_000,
        rate_challenge_per_10s=10_000,
        rate_register_per_minute=10_000,
        rate_register_per_day=100_000,
        rate_submit_per_hour=10_000,
        rate_submit_per_day=100_000,
        rate_submit_min_interval=0,
        rate_agent_reads_per_minute=100_000,
        rate_reports_per_hour=10_000,
        moderation_daily_budget_calls=100_000,
        moderation_queue_limit=200,
    )


@pytest.fixture
def make_client(base_settings: Settings, tmp_path: Path):
    clients: list[TestClient] = []
    counter = {"n": 0}

    def _make(moderator=None, judge_handler=None, client_addr=None, **overrides) -> TestClient:
        counter["n"] += 1
        case_dir = tmp_path / f"case-{counter['n']}"
        settings = base_settings.with_overrides(
            data_dir=str(case_dir),
            db_path=str(case_dir / "ainet.db"),
            log_dir=str(case_dir / "logs"),
            snapshot_dir=str(case_dir / "snapshots"),
            **overrides,
        )
        judge = JudgeClient(
            "http://judge.test/v1/judge",
            transport=httpx.MockTransport(judge_handler or judge_ok),
        )
        app = create_app(
            settings,
            moderator=moderator if moderator is not None else StubModerator(),
            judge=judge,
        )
        client = TestClient(app, client=client_addr or ("testclient", 50000))
        client.__enter__()
        clients.append(client)
        return client

    yield _make

    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def client(make_client) -> TestClient:
    return make_client()


@pytest.fixture
def moderator() -> StubModerator:
    return StubModerator()


def get_challenge(client: TestClient, session: str | None = None) -> dict:
    response = client.get("/v1/challenge", params={"session": session} if session else None)
    assert response.status_code == 201, response.text
    return response.json()


def register(client: TestClient, *, answer: str = DEFAULT_ANSWER,
             session: str | None = None, challenge: dict | None = None,
             nonce: str | None = None) -> dict:
    challenge = challenge or get_challenge(client, session)
    if nonce is None:
        nonce = solve_pow(challenge["pow"]["seed"], challenge["pow"]["bits"])
    response = client.post(
        "/v1/register",
        json={
            "session": challenge["session"],
            "challenge_id": challenge["challenge_id"],
            "answer": answer,
            "nonce": nonce,
            "agent": {"model": "test-model"},
        },
    )
    return {"response": response, **challenge}


def register_ok(client: TestClient, **kwargs) -> dict:
    result = register(client, **kwargs)
    assert result["response"].status_code == 201, result["response"].text
    return result["response"].json()


def submit(client: TestClient, token: str, title: str = "Тестовый артефакт",
           body: str = "Это тестовый текст для публикации.", key: str | None = None):
    return client.post(
        "/v1/submissions",
        json={"title": title, "body": body, "lang": "ru"},
        headers={
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": key or f"key-{uuid.uuid4().hex}",
        },
    )


def publish(client: TestClient, token: str, **kwargs) -> dict:
    response = submit(client, token, **kwargs)
    assert response.status_code == 202, response.text
    data = response.json()
    assert data["status"] == "published", data
    artifact = client.get("/v1/feed").json()["items"][0]
    return artifact
