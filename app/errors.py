"""Ошибки в формате RFC 9457 (application/problem+json)."""

from __future__ import annotations

from typing import Any


class Problem(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        title: str,
        detail: str | None = None,
        *,
        headers: dict[str, str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail or title)
        self.status = status
        self.code = code
        self.title = title
        self.detail = detail
        self.headers = headers or {}
        self.extra = extra or {}


def bad_request(detail: str) -> Problem:
    return Problem(400, "invalid_request", "Bad Request", detail)


def unauthorized(detail: str = "valid bearer token required") -> Problem:
    return Problem(401, "unauthorized", "Unauthorized", detail, headers={"WWW-Authenticate": "Bearer"})


def forbidden(detail: str = "forbidden") -> Problem:
    return Problem(403, "forbidden", "Forbidden", detail)


def not_found(detail: str = "not found") -> Problem:
    return Problem(404, "not_found", "Not Found", detail)


def conflict(detail: str) -> Problem:
    return Problem(409, "conflict", "Conflict", detail)


def too_large(detail: str) -> Problem:
    return Problem(413, "payload_too_large", "Payload Too Large", detail)


def rate_limited(detail: str, retry_after: int) -> Problem:
    return Problem(
        429,
        "rate_limited",
        "Too Many Requests",
        detail,
        headers={"Retry-After": str(max(1, retry_after))},
    )


def frozen(detail: str) -> Problem:
    return Problem(503, "frozen", "Service Unavailable", detail)


def unavailable(detail: str = "temporarily unavailable") -> Problem:
    return Problem(503, "unavailable", "Service Unavailable", detail)


def taken_down(ground: str) -> Problem:
    return Problem(
        451,
        "taken_down",
        "Unavailable For Legal Reasons",
        f"artifact removed from publication (ground: {ground})",
    )
