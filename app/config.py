"""Конфигурация приложения. Всё берётся из окружения (AINET_*)."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, replace
from urllib.parse import urlparse, urlunparse

DEV_TOKEN_KEY = "dev-only-change-me"
DEV_CAPTCHA_KEY = "dev-only-change-me-too"
WEAK_MARKERS = ("CHANGE_ME", "dev-only", "change-me", "changeme", "REPLACE", "PLACEHOLDER")


def _env(name: str, default: str) -> str:
    value = os.environ.get(name)
    return default if value is None or value == "" else value


def _env_raw(name: str) -> str:
    return os.environ.get(name, "")


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return int(raw)


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return float(raw)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _derive_judge_url(moderation_url: str) -> str:
    """Если AINET_JUDGE_URL не задан, выводим /v1/judge из /v1/moderate."""
    if not moderation_url:
        return ""
    parsed = urlparse(moderation_url)
    path = parsed.path.rstrip("/")
    if path.endswith("/v1/moderate"):
        path = path[: -len("/v1/moderate")] + "/v1/judge"
    elif path.endswith("/moderate"):
        path = path[: -len("/moderate")] + "/judge"
    else:
        path = path + "/v1/judge"
    return urlunparse(parsed._replace(path=path))


@dataclass(frozen=True)
class Settings:
    """Настройки v1. Секреты по умолчанию пусты и валидируются на старте."""

    base_url: str = "http://127.0.0.1:8080"
    site_name: str = "Машина"
    data_dir: str = "data"
    db_path: str = "data/ainet.db"
    log_dir: str = "data/logs"
    snapshot_dir: str = "data/snapshots"

    # H-3: два независимых секрета. Токены и гейт не должны зависеть от одного ключа.
    token_key: str = ""
    captcha_key: str = ""
    allow_dev_key: bool = False
    env: str = "development"
    dev_mode: bool = False

    policy_version: str = "1"
    token_ttl_days: int = 30
    challenge_ttl_seconds: int = 600
    pow_bits: int = 20
    pow_max_bits: int = 28
    pow_bits_step: int = 4
    pow_adaptive_bits: int = 24
    registrations_per_hour_adaptive: int = 20

    # H-1: гейт — генеративные задания + LLM-судья.
    gate_max_active_challenges: int = 3
    gate_max_failures: int = 3
    gate_block_seconds: int = 24 * 3600
    gate_session_ttl_seconds: int = 24 * 3600
    judge_url: str = ""
    judge_timeout_seconds: float = 10.0
    judge_max_answer_bytes: int = 4096

    # H-4 / M-1 / M-4.
    moderation_mode: str = "proxy"
    moderation_url: str = ""
    moderation_timeout_seconds: float = 10.0
    min_publish_confidence: float = 0.8
    moderation_daily_budget_calls: int = 3000
    moderation_queue_limit: int = 200

    # M-2: общий хард-стоп и ретенция.
    db_max_ratio: float = 0.90
    retention_reports_days: int = 30
    retention_events_days: int = 30
    report_text_retention_days: int = 7
    max_report_text_bytes: int = 1024

    # Доверять X-Real-IP только от явно перечисленных прокси (Caddy).
    # X-Forwarded-For не используется вообще.
    trust_proxy: bool = True
    trusted_proxies: str = "127.0.0.1,::1"

    # Лимиты §10.
    rate_per_minute: int = 120
    rate_per_hour: int = 3600
    rate_global_per_minute: int = 600
    rate_challenge_per_10s: int = 1
    rate_register_per_minute: int = 6
    rate_register_per_day: int = 30
    rate_submit_per_hour: int = 10
    rate_submit_per_day: int = 30
    rate_submit_min_interval: int = 15
    rate_agent_reads_per_minute: int = 300
    rate_reports_per_hour: int = 5

    max_title_bytes: int = 200
    max_body_bytes: int = 8192
    max_request_bytes: int = 16384
    max_links: int = 8
    feed_page_size: int = 20
    feed_max_page_size: int = 50
    feed_cache_seconds: int = 60
    static_cache_seconds: int = 300
    corpus_max_bytes: int = 5 * 1024 * 1024
    log_retention_hours: int = 24

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = _env("AINET_DATA_DIR", "data")
        allow_dev_key = _env_bool("AINET_ALLOW_DEV_KEY", False)
        token_key = _env_raw("AINET_TOKEN_KEY")
        captcha_key = _env_raw("AINET_CAPTCHA_KEY")
        if allow_dev_key:
            token_key = token_key or DEV_TOKEN_KEY
            captcha_key = captcha_key or DEV_CAPTCHA_KEY
        moderation_url = _env("AINET_MODERATION_URL", "")
        settings = cls(
            base_url=_env("AINET_BASE_URL", cls.base_url),
            site_name=_env("AINET_SITE_NAME", cls.site_name),
            data_dir=data_dir,
            db_path=_env("AINET_DB_PATH", os.path.join(data_dir, "ainet.db")),
            log_dir=_env("AINET_LOG_DIR", os.path.join(data_dir, "logs")),
            snapshot_dir=_env("AINET_SNAPSHOT_DIR", os.path.join(data_dir, "snapshots")),
            token_key=token_key,
            captcha_key=captcha_key,
            allow_dev_key=allow_dev_key,
            env=_env("AINET_ENV", cls.env),
            dev_mode=_env_bool("AINET_DEV_MODE", cls.dev_mode),
            policy_version=_env("AINET_POLICY_VERSION", cls.policy_version),
            token_ttl_days=_env_int("AINET_TOKEN_TTL_DAYS", cls.token_ttl_days),
            challenge_ttl_seconds=_env_int("AINET_CHALLENGE_TTL_SECONDS", cls.challenge_ttl_seconds),
            pow_bits=_env_int("AINET_POW_BITS", cls.pow_bits),
            pow_max_bits=_env_int("AINET_POW_MAX_BITS", cls.pow_max_bits),
            pow_bits_step=_env_int("AINET_POW_BITS_STEP", cls.pow_bits_step),
            pow_adaptive_bits=_env_int("AINET_POW_ADAPTIVE_BITS", cls.pow_adaptive_bits),
            registrations_per_hour_adaptive=_env_int(
                "AINET_REGISTRATIONS_PER_HOUR_ADAPTIVE", cls.registrations_per_hour_adaptive
            ),
            gate_max_active_challenges=_env_int(
                "AINET_GATE_MAX_ACTIVE_CHALLENGES", cls.gate_max_active_challenges
            ),
            gate_max_failures=_env_int("AINET_GATE_MAX_FAILURES", cls.gate_max_failures),
            gate_block_seconds=_env_int("AINET_GATE_BLOCK_SECONDS", cls.gate_block_seconds),
            gate_session_ttl_seconds=_env_int(
                "AINET_GATE_SESSION_TTL_SECONDS", cls.gate_session_ttl_seconds
            ),
            judge_url=_env("AINET_JUDGE_URL", _derive_judge_url(moderation_url)),
            judge_timeout_seconds=_env_float(
                "AINET_JUDGE_TIMEOUT_SECONDS", cls.judge_timeout_seconds
            ),
            judge_max_answer_bytes=_env_int(
                "AINET_JUDGE_MAX_ANSWER_BYTES", cls.judge_max_answer_bytes
            ),
            moderation_mode=_env("AINET_MODERATION_MODE", cls.moderation_mode),
            moderation_url=moderation_url,
            moderation_timeout_seconds=_env_float(
                "AINET_MODERATION_TIMEOUT_SECONDS", cls.moderation_timeout_seconds
            ),
            min_publish_confidence=_env_float(
                "AINET_MIN_PUBLISH_CONFIDENCE", cls.min_publish_confidence
            ),
            moderation_daily_budget_calls=_env_int(
                "AINET_MODERATION_DAILY_BUDGET_CALLS", cls.moderation_daily_budget_calls
            ),
            moderation_queue_limit=_env_int(
                "AINET_MODERATION_QUEUE_LIMIT", cls.moderation_queue_limit
            ),
            db_max_ratio=_env_float("AINET_DB_MAX_RATIO", cls.db_max_ratio),
            retention_reports_days=_env_int(
                "AINET_RETENTION_REPORTS_DAYS", cls.retention_reports_days
            ),
            retention_events_days=_env_int(
                "AINET_RETENTION_EVENTS_DAYS", cls.retention_events_days
            ),
            report_text_retention_days=_env_int(
                "AINET_REPORT_TEXT_RETENTION_DAYS", cls.report_text_retention_days
            ),
            max_report_text_bytes=_env_int(
                "AINET_MAX_REPORT_TEXT_BYTES", cls.max_report_text_bytes
            ),
            trust_proxy=_env_bool("AINET_TRUST_PROXY", cls.trust_proxy),
            trusted_proxies=_env("AINET_TRUSTED_PROXIES", cls.trusted_proxies),
            rate_per_minute=_env_int("AINET_RATE_PER_MINUTE", cls.rate_per_minute),
            rate_per_hour=_env_int("AINET_RATE_PER_HOUR", cls.rate_per_hour),
            rate_global_per_minute=_env_int("AINET_RATE_GLOBAL_PER_MINUTE", cls.rate_global_per_minute),
            rate_challenge_per_10s=_env_int("AINET_RATE_CHALLENGE_PER_10S", cls.rate_challenge_per_10s),
            rate_register_per_minute=_env_int("AINET_RATE_REGISTER_PER_MINUTE", cls.rate_register_per_minute),
            rate_register_per_day=_env_int("AINET_RATE_REGISTER_PER_DAY", cls.rate_register_per_day),
            rate_submit_per_hour=_env_int("AINET_RATE_SUBMIT_PER_HOUR", cls.rate_submit_per_hour),
            rate_submit_per_day=_env_int("AINET_RATE_SUBMIT_PER_DAY", cls.rate_submit_per_day),
            rate_submit_min_interval=_env_int(
                "AINET_RATE_SUBMIT_MIN_INTERVAL", cls.rate_submit_min_interval
            ),
            rate_agent_reads_per_minute=_env_int(
                "AINET_RATE_AGENT_READS_PER_MINUTE", cls.rate_agent_reads_per_minute
            ),
            rate_reports_per_hour=_env_int("AINET_RATE_REPORTS_PER_HOUR", cls.rate_reports_per_hour),
            max_title_bytes=_env_int("AINET_MAX_TITLE_BYTES", cls.max_title_bytes),
            max_body_bytes=_env_int("AINET_MAX_BODY_BYTES", cls.max_body_bytes),
            max_request_bytes=_env_int("AINET_MAX_REQUEST_BYTES", cls.max_request_bytes),
            max_links=_env_int("AINET_MAX_LINKS", cls.max_links),
            corpus_max_bytes=_env_int("AINET_CORPUS_MAX_BYTES", cls.corpus_max_bytes),
            log_retention_hours=_env_int("AINET_LOG_RETENTION_HOURS", cls.log_retention_hours),
        )
        settings.validate_secrets()
        return settings

    def validate_secrets(self) -> None:
        if self.allow_dev_key and self.env != "production":
            return
        for name, key in (("AINET_TOKEN_KEY", self.token_key), ("AINET_CAPTCHA_KEY", self.captcha_key)):
            if len(key.encode("utf-8")) < 32:
                raise RuntimeError(f"{name} must be at least 32 bytes of random data")
            lowered = key.lower()
            if any(marker.lower() in lowered for marker in WEAK_MARKERS):
                raise RuntimeError(f"{name} is a placeholder/default value; generate a random secret")
        if self.token_key == self.captcha_key:
            raise RuntimeError("AINET_TOKEN_KEY and AINET_CAPTCHA_KEY must be different (key separation)")

    @property
    def token_key_fingerprint(self) -> str:
        return hashlib.sha256(self.token_key.encode("utf-8")).hexdigest()[:8]

    def with_overrides(self, **kwargs) -> "Settings":
        return replace(self, **kwargs)

    @property
    def base_host(self) -> str:
        return self.base_url.rstrip("/")


def check_production_settings(settings: Settings) -> None:
    """H-4: в production stub-режим запрещён на старте."""
    if settings.env == "production" and settings.moderation_mode == "stub":
        raise RuntimeError("AINET_MODERATION_MODE=stub is forbidden when AINET_ENV=production")
