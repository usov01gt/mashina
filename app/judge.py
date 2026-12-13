"""Клиент LLM-судьи гейта: POST /v1/judge через прокси.

Контракт: {"task","answer","rubric"} → {"ok": bool, "reason": str}.
Сравнения строк нет; ошибки судьи — fail-closed.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass

import httpx


@dataclass
class JudgeResult:
    ok: bool | None
    reason: str = ""
    error: str | None = None
    latency_ms: int = 0


class JudgeClient:
    def __init__(
        self,
        url: str,
        timeout: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = (url or "").strip()
        self._timeout = timeout
        self._transport = transport

    async def judge(self, task: str, answer: str, rubric: str) -> JudgeResult:
        started = time.monotonic()
        if not self._url:
            return JudgeResult(ok=None, error="not_configured")
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.post(
                    self._url, json={"task": task, "answer": answer, "rubric": rubric}
                )
        except httpx.TimeoutException:
            return JudgeResult(
                ok=None, error="timeout", latency_ms=int((time.monotonic() - started) * 1000)
            )
        except httpx.TransportError:
            return JudgeResult(
                ok=None, error="connection_error",
                latency_ms=int((time.monotonic() - started) * 1000),
            )
        except Exception:
            return JudgeResult(
                ok=None, error="client_error",
                latency_ms=int((time.monotonic() - started) * 1000),
            )

        latency = int((time.monotonic() - started) * 1000)
        if not 200 <= response.status_code < 300:
            return JudgeResult(ok=None, error=f"http_{response.status_code}", latency_ms=latency)
        try:
            data = response.json()
            if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
                raise ValueError("invalid judge response")
            reason = data.get("reason", "")
            if not isinstance(reason, str):
                raise ValueError("invalid reason")
            return JudgeResult(ok=data["ok"], reason=reason[:2000], latency_ms=latency)
        except (ValueError, json.JSONDecodeError):
            return JudgeResult(ok=None, error="invalid_response", latency_ms=latency)
