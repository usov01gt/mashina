"""Премодерация: детерминированные пост-фильтры, белый список тем и прокси."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

import httpx

from .config import Settings
from .postfilter import run_post_filters
from .topics import (
    ALLOWED_TOPICS,
    FORBIDDEN_CATEGORIES,
    MODERATOR_PROMPT,
    is_spam_category,
    normalized_category,
)

MODERATION_MAX_BYTES = 64 * 1024
MODERATION_MODEL = "moderation-proxy"


@dataclass
class ModerationResult:
    verdict: str  # allow | deny | error
    topic: str = ""
    categories: list[str] = field(default_factory=list)
    confidence: float = 0.0
    model: str = "unknown"
    latency_ms: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    error: str | None = None
    http_status: int | None = None


class StubModerator:
    """Только для тестов и локальной отладки: без сети, ответ задаётся явно."""

    def __init__(
        self,
        verdict: str = "allow",
        topic: str = "machine_dialogue",
        categories: list[str] | None = None,
        confidence: float = 0.95,
        error: str | None = None,
    ) -> None:
        self.verdict = verdict
        self.topic = topic
        self.categories = categories or []
        self.confidence = confidence
        self.error = error
        self.calls = 0

    async def moderate(self, title: str, body: str, policy_version: str) -> ModerationResult:
        self.calls += 1
        if self.error:
            return ModerationResult(verdict="error", model="stub", error=self.error)
        return ModerationResult(
            verdict=self.verdict,
            topic=self.topic,
            categories=list(self.categories),
            confidence=self.confidence,
            model="stub",
        )


class ProxyModerator:
    """Клиент прокси модерации: POST {url} {"text", "prompt"} → вердикт.

    Приложение не обращается к LLM напрямую; прокси — единственный путь.
    Контракт ответа: {"topic", "verdict", "categories", "confidence"}.
    """

    def __init__(
        self,
        url: str,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = (url or "").strip()
        self._timeout = timeout
        self._transport = transport

    async def moderate(self, title: str, body: str, policy_version: str) -> ModerationResult:
        started = time.monotonic()
        text = f"{title}\n\n{body}"
        if len(text.encode("utf-8")) > MODERATION_MAX_BYTES:
            return ModerationResult(
                verdict="error",
                model=MODERATION_MODEL,
                error="payload_too_large",
                http_status=413,
            )
        if not self._url:
            return ModerationResult(verdict="error", model=MODERATION_MODEL, error="not_configured")

        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.post(
                    self._url,
                    json={"text": text, "prompt": MODERATOR_PROMPT},
                )
        except httpx.TimeoutException:
            return ModerationResult(
                verdict="error", model=MODERATION_MODEL,
                latency_ms=int((time.monotonic() - started) * 1000), error="timeout",
            )
        except httpx.TransportError:
            return ModerationResult(
                verdict="error", model=MODERATION_MODEL,
                latency_ms=int((time.monotonic() - started) * 1000), error="connection_error",
            )
        except Exception:
            return ModerationResult(
                verdict="error", model=MODERATION_MODEL,
                latency_ms=int((time.monotonic() - started) * 1000), error="client_error",
            )

        status = response.status_code
        if not 200 <= status < 300:
            return ModerationResult(
                verdict="error", model=MODERATION_MODEL,
                latency_ms=int((time.monotonic() - started) * 1000),
                error=f"http_{status}", http_status=status,
            )

        try:
            parsed = parse_proxy_response(response.json())
        except (ValueError, json.JSONDecodeError):
            return ModerationResult(
                verdict="error", model=MODERATION_MODEL,
                latency_ms=int((time.monotonic() - started) * 1000),
                error="invalid_response", http_status=status,
            )

        return ModerationResult(
            verdict=parsed["verdict"],
            topic=parsed["topic"],
            categories=parsed["categories"],
            confidence=parsed["confidence"],
            model=MODERATION_MODEL,
            latency_ms=int((time.monotonic() - started) * 1000),
            http_status=status,
        )


def parse_proxy_response(data: object) -> dict:
    if not isinstance(data, dict):
        raise ValueError("moderation response must be an object")
    topic = str(data.get("topic", "")).strip().lower()
    if topic not in ALLOWED_TOPICS:
        raise ValueError("invalid topic")
    verdict = str(data.get("verdict", "")).strip().lower()
    if verdict not in {"allow", "deny"}:
        raise ValueError("invalid verdict")
    categories = data.get("categories")
    if not isinstance(categories, list):
        raise ValueError("invalid categories")
    confidence = data.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise ValueError("invalid confidence")
    confidence = float(confidence)
    if not 0.0 <= confidence <= 1.0:
        raise ValueError("invalid confidence")
    return {
        "topic": topic,
        "verdict": verdict,
        "categories": [
            normalized_category(item)[:64] for item in categories if str(item).strip()
        ][:20],
        "confidence": confidence,
    }


@dataclass
class PipelineResult:
    status: str  # published | rejected | quarantined
    reason: str
    categories: list[str]
    verdict: str
    model: str
    latency_ms: int
    tokens_in: int
    tokens_out: int
    topic: str = "none"
    confidence: float | None = None
    error: str | None = None


def _moderation_error_reason(error: str | None) -> str:
    value = error or ""
    if value == "payload_too_large":
        return "moderation_too_large"
    if value == "invalid_response":
        return "moderation_invalid_response"
    if value.startswith("http_4"):
        return "moderation_client_error"
    if value.startswith("http_5") or value in {
        "timeout", "connection_error", "client_error", "not_configured"
    }:
        return "moderation_unavailable"
    return "moderation_unavailable"


async def run_pipeline(
    title: str,
    body: str,
    settings: Settings,
    moderator,
    reserve_llm=None,
) -> PipelineResult:
    filtered = run_post_filters(title, body, settings)
    if filtered.hit:
        return PipelineResult(
            status="rejected",
            reason=filtered.reason or "forbidden",
            categories=filtered.categories,
            verdict="deny",
            model="deterministic",
            latency_ms=0,
            tokens_in=0,
            tokens_out=0,
        )

    if reserve_llm is not None and not reserve_llm():
        return PipelineResult(
            status="quarantined",
            reason="moderation_budget_exceeded",
            categories=[],
            verdict="error",
            model="budget",
            latency_ms=0,
            tokens_in=0,
            tokens_out=0,
            error="budget",
        )

    result = await moderator.moderate(title, body, settings.policy_version)
    if result.verdict == "error":
        return PipelineResult(
            status="quarantined",
            reason=_moderation_error_reason(result.error),
            categories=[],
            verdict="error",
            model=result.model,
            latency_ms=result.latency_ms,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            topic="none",
            error=result.error,
        )

    if result.topic == "none":
        return PipelineResult(
            status="rejected",
            reason="topic_none",
            categories=result.categories,
            verdict=result.verdict,
            model=result.model,
            latency_ms=result.latency_ms,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            topic=result.topic,
            confidence=result.confidence,
        )

    if result.verdict == "deny":
        return PipelineResult(
            status="rejected",
            reason="forbidden",
            categories=result.categories,
            verdict=result.verdict,
            model=result.model,
            latency_ms=result.latency_ms,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            topic=result.topic,
            confidence=result.confidence,
        )

    # M-1: allow — не последняя инстанция. Сначала жёсткие категории.
    if any(normalized_category(value) in FORBIDDEN_CATEGORIES for value in result.categories):
        reason = "spam" if is_spam_category(result.categories) else "forbidden"
        return PipelineResult(
            status="rejected",
            reason=reason,
            categories=result.categories,
            verdict=result.verdict,
            model=result.model,
            latency_ms=result.latency_ms,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            topic=result.topic,
            confidence=result.confidence,
        )

    if result.confidence < settings.min_publish_confidence:
        return PipelineResult(
            status="quarantined",
            reason="low_confidence",
            categories=result.categories,
            verdict=result.verdict,
            model=result.model,
            latency_ms=result.latency_ms,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            topic=result.topic,
            confidence=result.confidence,
        )

    return PipelineResult(
        status="published",
        reason="allow",
        categories=result.categories,
        verdict=result.verdict,
        model=result.model,
        latency_ms=result.latency_ms,
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
        topic=result.topic,
        confidence=result.confidence,
    )
