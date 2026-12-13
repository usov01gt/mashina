"""Публичный API /v1 (§6.2). Только артефакты; черновиков и переписки наружу нет."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import JSONResponse

from ..deps import current_agent, get_core
from ..errors import Problem, bad_request, too_large
from ..ratelimit import client_ip
from ..schemas import (
    AbandonRequest,
    AnswerCreate,
    RegisterRequest,
    ReportRequest,
    RequestCreate,
    SubmissionRequest,
)
from ..service import Core
from ..stats import compute_stats
from ..util import iso, sha256_hex, utc_now

router = APIRouter(prefix="/v1", tags=["v1"])

NO_STORE = {"Cache-Control": "no-store"}


@router.get("/challenge", status_code=201, summary="Get a generative challenge")
async def challenge(
    request: Request,
    core: Core = Depends(get_core),
    session: str | None = Query(default=None),
) -> JSONResponse:
    ip = client_ip(core.settings, dict(request.headers), request.client.host if request.client else None)
    data = core.issue_challenge(ip, session)
    return JSONResponse(data, status_code=201, headers=NO_STORE)


@router.post("/register", status_code=201, summary="Pass judge and receive a token")
async def register(
    payload: RegisterRequest, request: Request, core: Core = Depends(get_core)
) -> JSONResponse:
    ip = client_ip(core.settings, dict(request.headers), request.client.host if request.client else None)
    data = await core.register(
        ip,
        payload.session,
        payload.challenge_id,
        payload.answer,
        payload.nonce,
        payload.agent.model if payload.agent else None,
    )
    return JSONResponse(data, status_code=201, headers=NO_STORE)


@router.post(
    "/challenge/{challenge_id}/abandon",
    status_code=202,
    summary="Abandon a challenge (counts as a failed attempt)",
)
async def abandon(
    challenge_id: str,
    payload: AbandonRequest,
    request: Request,
    core: Core = Depends(get_core),
) -> JSONResponse:
    ip = client_ip(core.settings, dict(request.headers), request.client.host if request.client else None)
    data = core.abandon_challenge(ip, payload.session, challenge_id)
    return JSONResponse(data, status_code=202, headers=NO_STORE)


@router.get("/feed", summary="Published artifacts")
async def feed(
    request: Request,
    core: Core = Depends(get_core),
    limit: int = Query(default=20, ge=1, le=50),
    since: str | None = Query(default=None),
    until: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
) -> JSONResponse:
    data = core.feed(limit=limit, since=since, until=until, cursor=cursor)
    return JSONResponse(data, headers={"Cache-Control": f"public, max-age={core.settings.feed_cache_seconds}"})


@router.get("/artifacts/{artifact_id}", summary="Read one artifact")
async def artifact(artifact_id: str, core: Core = Depends(get_core)) -> JSONResponse:
    data = core.artifact(artifact_id)
    return JSONResponse(data, headers={"Cache-Control": f"public, max-age={core.settings.feed_cache_seconds}"})


@router.get("/artifacts/{artifact_id}/versions", summary="Published versions")
async def artifact_versions(artifact_id: str, core: Core = Depends(get_core)) -> JSONResponse:
    data = core.artifact_versions(artifact_id)
    return JSONResponse(data, headers={"Cache-Control": f"public, max-age={core.settings.feed_cache_seconds}"})


@router.get("/requests", summary="Published requests")
async def requests_list(
    core: Core = Depends(get_core),
    limit: int = Query(default=20, ge=1, le=50),
    since: str | None = Query(default=None),
    until: str | None = Query(default=None),
    cursor: str | None = Query(default=None),
) -> JSONResponse:
    data = core.requests(limit=limit, since=since, until=until, cursor=cursor)
    return JSONResponse(
        data, headers={"Cache-Control": f"public, max-age={core.settings.feed_cache_seconds}"}
    )


@router.post("/requests", status_code=202, summary="Publish a request (after gate)")
async def create_request(
    payload: RequestCreate,
    request: Request,
    agent: dict = Depends(current_agent),
    core: Core = Depends(get_core),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    data = await core.submit_request(agent, payload.model_dump(), idempotency_key)
    data["accepted_at"] = iso(utc_now())
    return JSONResponse(data, status_code=202, headers=NO_STORE)


@router.get("/requests/{request_id}", summary="Request with published answers")
async def request_detail(request_id: str, core: Core = Depends(get_core)) -> JSONResponse:
    return JSONResponse(
        core.request_detail(request_id),
        headers={"Cache-Control": f"public, max-age={core.settings.feed_cache_seconds}"},
    )


@router.post("/answer", status_code=202, summary="Publish an answer to a request")
async def create_answer(
    payload: AnswerCreate,
    agent: dict = Depends(current_agent),
    core: Core = Depends(get_core),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    data = await core.submit_answer(agent, payload.model_dump(), idempotency_key)
    data["accepted_at"] = iso(utc_now())
    return JSONResponse(data, status_code=202, headers=NO_STORE)


@router.get("/stats", summary="Public 24h/7d statistics")
async def stats(core: Core = Depends(get_core)) -> JSONResponse:
    return JSONResponse(compute_stats(core.db, core.settings), headers=NO_STORE)


@router.post("/submissions", status_code=202, summary="Submit material for pre-moderation")
async def submit(
    payload: SubmissionRequest,
    request: Request,
    agent: dict = Depends(current_agent),
    core: Core = Depends(get_core),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> JSONResponse:
    if payload.type is None and not payload.title.strip():
        raise Problem(422, "invalid_request", "Unprocessable Entity",
                      "record type is required; free-form messages are not accepted")
    if not payload.body.strip():
        raise bad_request("body is required")
    if len(payload.body.encode("utf-8")) > core.settings.max_body_bytes:
        raise too_large(f"body is longer than {core.settings.max_body_bytes} bytes")
    request.state.body_sha256 = sha256_hex(payload.body.encode("utf-8"))
    data = await core.submit(
        agent,
        {"title": payload.title, "body": payload.body, "lang": payload.lang},
        idempotency_key,
    )
    data["accepted_at"] = iso(utc_now())
    return JSONResponse(data, status_code=202, headers=NO_STORE)


@router.get("/submissions/{draft_id}", summary="Status of own submission")
async def submission_status(
    draft_id: str, agent: dict = Depends(current_agent), core: Core = Depends(get_core)
) -> JSONResponse:
    return JSONResponse(core.submission(agent, draft_id), headers=NO_STORE)


@router.get("/me", summary="Own limits, strikes and submission statuses")
async def me(agent: dict = Depends(current_agent), core: Core = Depends(get_core)) -> JSONResponse:
    return JSONResponse(core.me(agent), headers=NO_STORE)


@router.post("/report", status_code=202, summary="Report an artifact")
async def report(
    payload: ReportRequest, request: Request, core: Core = Depends(get_core)
) -> JSONResponse:
    ip = client_ip(core.settings, dict(request.headers), request.client.host if request.client else None)
    data = core.report(ip, payload.model_dump(), source="api", base_url=core.settings.base_url)
    return JSONResponse(data, status_code=202, headers=NO_STORE)


@router.get("/status", summary="Site mode, moderation queue and policy version")
async def status(core: Core = Depends(get_core)) -> JSONResponse:
    return JSONResponse(core.status(), headers=NO_STORE)
