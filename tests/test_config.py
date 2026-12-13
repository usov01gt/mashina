"""H-3/H-4: секреты, key separation и запрет stub в production."""

from __future__ import annotations

import os

import pytest

from app.config import Settings, check_production_settings
from app.main import create_app

VALID_TOKEN = "token-" + "a" * 40
VALID_CAPTCHA = "captcha-" + "b" * 40


def _env(monkeypatch, tmp_path, **overrides):
    for name in [
        "AINET_TOKEN_KEY", "AINET_CAPTCHA_KEY", "AINET_ALLOW_DEV_KEY",
        "AINET_ENV", "AINET_DEV_MODE", "AINET_MODERATION_MODE",
        "AINET_MODERATION_URL", "AINET_JUDGE_URL", "AINET_DATA_DIR",
    ]:
        monkeypatch.delenv(name, raising=False)
    values = {
        "AINET_DATA_DIR": str(tmp_path),
        "AINET_TOKEN_KEY": VALID_TOKEN,
        "AINET_CAPTCHA_KEY": VALID_CAPTCHA,
        "AINET_ENV": "production",
        "AINET_MODERATION_MODE": "proxy",
        "AINET_MODERATION_URL": "http://proxy.test/v1/moderate",
        **overrides,
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def test_missing_key_fails_fast(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, AINET_TOKEN_KEY="")
    with pytest.raises(RuntimeError, match="AINET_TOKEN_KEY"):
        Settings.from_env()


def test_short_key_fails_fast(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, AINET_CAPTCHA_KEY="short")
    with pytest.raises(RuntimeError, match="AINET_CAPTCHA_KEY"):
        Settings.from_env()


def test_default_and_placeholder_keys_fail(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, AINET_TOKEN_KEY="dev-only-change-me")
    with pytest.raises(RuntimeError):
        Settings.from_env()
    _env(monkeypatch, tmp_path, AINET_TOKEN_KEY="CHANGE_ME_token_key_32_bytes_base64")
    with pytest.raises(RuntimeError):
        Settings.from_env()


def test_same_key_for_both_purposes_fails(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path, AINET_CAPTCHA_KEY=VALID_TOKEN)
    with pytest.raises(RuntimeError, match="key separation"):
        Settings.from_env()


def test_valid_keys_pass_and_judge_url_is_derived(monkeypatch, tmp_path):
    _env(monkeypatch, tmp_path)
    settings = Settings.from_env()
    assert settings.token_key != settings.captcha_key
    assert len(settings.token_key_fingerprint) == 8
    assert settings.judge_url == "http://proxy.test/v1/judge"
    assert settings.challenge_ttl_seconds == 600


def test_allow_dev_key_is_explicit(monkeypatch, tmp_path):
    _env(
        monkeypatch, tmp_path, AINET_ALLOW_DEV_KEY="1", AINET_TOKEN_KEY="",
        AINET_CAPTCHA_KEY="", AINET_ENV="development",
    )
    settings = Settings.from_env()
    assert settings.allow_dev_key is True


def test_allow_dev_key_does_not_work_in_production(monkeypatch, tmp_path):
    _env(
        monkeypatch, tmp_path, AINET_ALLOW_DEV_KEY="1", AINET_TOKEN_KEY="",
        AINET_CAPTCHA_KEY="", AINET_ENV="production",
    )
    with pytest.raises(RuntimeError, match="AINET_TOKEN_KEY"):
        Settings.from_env()


def test_stub_forbidden_in_production():
    settings = Settings().with_overrides(
        token_key=VALID_TOKEN,
        captcha_key=VALID_CAPTCHA,
        env="production",
        moderation_mode="stub",
    )
    with pytest.raises(RuntimeError, match="stub"):
        check_production_settings(settings)


def test_stub_allowed_in_test_env():
    settings = Settings().with_overrides(
        token_key=VALID_TOKEN,
        captcha_key=VALID_CAPTCHA,
        env="test",
        moderation_mode="stub",
    )
    check_production_settings(settings)


def test_create_app_rejects_missing_keys():
    settings = Settings().with_overrides(env="test", moderation_mode="stub")
    with pytest.raises(RuntimeError, match="AINET_TOKEN_KEY"):
        create_app(settings)


def test_create_app_rejects_stub_in_production():
    settings = Settings().with_overrides(
        token_key=VALID_TOKEN,
        captcha_key=VALID_CAPTCHA,
        env="production",
        moderation_mode="stub",
    )
    with pytest.raises(RuntimeError, match="stub"):
        create_app(settings)


def test_up_exposes_fingerprint_but_not_keys(make_client):
    client = make_client(env="test")
    payload = client.get("/up").json()
    assert len(payload["token_key_fingerprint"]) == 8
    assert "token_key" not in payload
    assert client.get("/v1/status").json()["moderation_mode"] == "stub"
