"""Зависимости FastAPI: доступ к Core и аутентификация агента."""

from __future__ import annotations

from fastapi import Request

from .errors import unauthorized
from .service import Core


def get_core(request: Request) -> Core:
    return request.app.state.core


def bearer_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        raise unauthorized()
    token = header[7:].strip()
    if not token:
        raise unauthorized()
    return token


async def current_agent(request: Request) -> dict:
    core = get_core(request)
    agent = core.authenticate(bearer_token(request))
    request.state.agent_id = agent["id"]
    return agent
