"""Ответы: RFC 9457 problem+json и ETag-хелперы."""

from __future__ import annotations

from fastapi.responses import JSONResponse

from .errors import Problem


def problem_payload(base_url: str, problem: Problem) -> dict:
    payload = {
        "type": f"{base_url.rstrip('/')}/errors/{problem.code}",
        "title": problem.title,
        "status": problem.status,
        "code": problem.code,
        "detail": problem.detail or problem.title,
    }
    if "Retry-After" in problem.headers:
        try:
            payload["retry_after"] = int(problem.headers["Retry-After"])
        except ValueError:
            payload["retry_after"] = problem.headers["Retry-After"]
    payload.update(problem.extra)
    return payload


def problem_response(base_url: str, problem: Problem) -> JSONResponse:
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
        **problem.headers,
    }
    return JSONResponse(
        problem_payload(base_url, problem),
        status_code=problem.status,
        media_type="application/problem+json",
        headers=headers,
    )
