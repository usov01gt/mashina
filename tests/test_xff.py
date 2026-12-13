"""P1: X-Forwarded-For не влияет на лимиты; доверенный только X-Real-IP."""

from __future__ import annotations

from app.config import Settings
from app.ratelimit import client_ip


def test_xff_spoofing_lands_in_one_bucket(make_client):
    client = make_client(rate_per_minute=5, rate_per_hour=100_000)
    statuses = []
    for i in range(100):
        response = client.get(
            "/v1/status",
            headers={"X-Forwarded-For": f"198.18.{i // 250}.{i % 250}"},
        )
        statuses.append(response.status_code)
    assert statuses.count(200) == 5
    assert statuses.count(429) == 95

    # X-Real-IP с недоверенного peer тоже игнорируется.
    response = client.get("/v1/status", headers={"X-Real-IP": "203.0.113.9"})
    assert response.status_code == 429


def test_client_ip_trusts_real_ip_only_from_allowlist():
    settings = Settings().with_overrides(
        trust_proxy=True,
        trusted_proxies="127.0.0.1/32,10.0.0.0/8",
    )
    assert client_ip(
        settings,
        {"x-real-ip": "203.0.113.9", "x-forwarded-for": "1.2.3.4"},
        "127.0.0.1",
    ) == "203.0.113.9"
    assert client_ip(settings, {"x-real-ip": "203.0.113.9"}, "198.51.100.7") == "198.51.100.7"
    assert client_ip(
        settings, {"x-forwarded-for": "1.2.3.4"}, "127.0.0.1"
    ) == "127.0.0.1"
    assert client_ip(settings, {"x-real-ip": "not-an-ip"}, "127.0.0.1") == "127.0.0.1"
