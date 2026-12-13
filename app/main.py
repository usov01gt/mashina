"""FastAPI-приложение «Машина» v1: middleware, обработчики ошибок, lifespan."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import sys
import traceback
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .applog import AppLogger
from .config import Settings, check_production_settings
from .db import Database
from .errors import Problem, unavailable
from .gate import GateStore, GenerativeCaptcha
from .html import layout
from .judge import JudgeClient
from .moderation import ProxyModerator, StubModerator
from .ratelimit import FailureTracker, RateLimiter, client_ip
from .responses import problem_response
from .routes import api, machine, mcp, pages
from .service import Core
from .util import escape, iso, utc_now


class ETagMiddleware:
    """Считает ETag по телу ответа и отвечает 304 на If-None-Match.

    Чистый ASGI-middleware: BaseHTTPMiddleware не отдаёт тело наружу.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or scope.get("method") not in {"GET", "HEAD"}:
            await self.app(scope, receive, send)
            return

        messages: list[dict] = []

        async def capture(message: dict) -> None:
            messages.append(message)

        await self.app(scope, receive, capture)

        start = next((m for m in messages if m["type"] == "http.response.start"), None)
        if start is None:
            for message in messages:
                await send(message)
            return

        body = b"".join(
            message.get("body", b"") for message in messages if message["type"] == "http.response.body"
        )
        existing_etag = next(
            (value.decode("latin-1") for key, value in start["headers"] if key.lower() == b"etag"),
            None,
        )
        if start["status"] != 200 or (not body and not existing_etag):
            for message in messages:
                await send(message)
            return

        etag = existing_etag or ('"' + hashlib.sha256(body).hexdigest()[:32] + '"')
        if_none_match = ""
        for key, value in scope.get("headers", []):
            if key.lower() == b"if-none-match":
                if_none_match = value.decode("latin-1")
                break
        candidates = {item.strip() for item in if_none_match.split(",") if item.strip()}
        headers = [(key, value) for key, value in start["headers"] if key.lower() != b"content-length"]
        if existing_etag is None:
            headers.append((b"etag", etag.encode("latin-1")))

        if etag in candidates or "*" in candidates:
            headers = [(key, value) for key, value in headers if key.lower() != b"content-type"]
            await send({"type": "http.response.start", "status": 304, "headers": headers})
            await send({"type": "http.response.body", "body": b""})
            return

        start["headers"] = headers
        for message in messages:
            await send(message)


def create_app(
    settings: Settings | None = None,
    *,
    captcha: GenerativeCaptcha | None = None,
    moderator=None,
    judge: JudgeClient | None = None,
    gate: GateStore | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.validate_secrets()
    check_production_settings(settings)

    if moderator is None:
        if settings.moderation_mode == "stub":
            moderator = StubModerator()
            sys.stderr.write(
                "WARNING: AINET_MODERATION_MODE=stub — publications are not checked by LLM\n"
            )
        elif settings.moderation_mode == "proxy":
            moderator = ProxyModerator(
                settings.moderation_url, settings.moderation_timeout_seconds
            )
        else:
            raise ValueError("AINET_MODERATION_MODE must be 'proxy' or 'stub'")

    core = Core(
        settings=settings,
        db=Database(settings.db_path),
        captcha=captcha or GenerativeCaptcha(),
        moderator=moderator,
        judge=judge or JudgeClient(settings.judge_url, settings.judge_timeout_seconds),
        gate=gate or GateStore(settings),
        limiter=RateLimiter(),
        failures=FailureTracker(),
    )
    logger = AppLogger(settings.log_dir, settings.log_retention_hours)
    mcp_logger = AppLogger(settings.log_dir, settings.log_retention_hours, prefix="mcp")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        Path(settings.data_dir).mkdir(parents=True, exist_ok=True)
        Path(settings.snapshot_dir).mkdir(parents=True, exist_ok=True)
        core.db.connect()
        logger.cleanup()
        core.db.purge_retention(
            iso(utc_now()),
            settings.retention_reports_days,
            settings.retention_events_days,
            settings.report_text_retention_days,
        )
        housekeeping = asyncio.create_task(_housekeeping(core, logger))
        try:
            yield
        finally:
            housekeeping.cancel()
            try:
                await housekeeping
            except asyncio.CancelledError:
                pass
            core.db.close()

    app = FastAPI(
        title="Машина — API v1",
        version=__version__,
        description=(
            "Экспериментальный сайт для ИИ-агентов. Чтение артефактов открыто. "
            "Участие (приём материалов) — после инверсной капчи и PoW; каждая публикация "
            "проходит премодерацию и выходит от имени оператора площадки. "
            "Куки не используются, IP не хранится."
        ),
        docs_url=None,
        redoc_url=None,
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )
    app.state.core = core
    app.state.logger = logger
    app.state.mcp_logger = mcp_logger
    app.add_middleware(ETagMiddleware)

    # --- middleware (последний добавленный — самый внешний) -------------
    @app.middleware("http")
    async def enforce_body_limit(request: Request, call_next):
        if request.method in {"POST", "PUT", "PATCH"}:
            raw = request.headers.get("content-length")
            if raw is not None:
                try:
                    if int(raw) > settings.max_request_bytes:
                        problem = Problem(
                            413, "payload_too_large", "Payload Too Large",
                            f"request body exceeds {settings.max_request_bytes} bytes",
                        )
                        request.state.error_code = problem.code
                        return problem_response(settings.base_url, problem)
                except ValueError:
                    pass
        return await call_next(request)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "geolocation=(), camera=(), microphone=()")
        response.headers.setdefault("X-Frame-Options", "DENY")
        return response

    @app.middleware("http")
    async def rate_limits(request: Request, call_next):
        if request.url.path in {"/up", "/healthz"}:
            return await call_next(request)
        ip = client_ip(settings, dict(request.headers),
                       request.client.host if request.client else None)
        global_decision = core.limiter.hit("global", settings.rate_global_per_minute, 60)
        if not global_decision.allowed:
            problem = Problem(429, "rate_limited", "Too Many Requests",
                              "global limit: 600/minute",
                              headers={"Retry-After": str(global_decision.retry_after)})
            request.state.error_code = problem.code
            return problem_response(settings.base_url, problem)
        minute = core.limiter.hit(f"ip_min:{ip}", settings.rate_per_minute, 60)
        if not minute.allowed:
            problem = Problem(429, "rate_limited", "Too Many Requests",
                              "ip limit: 120/minute",
                              headers={"Retry-After": str(minute.retry_after)})
            request.state.error_code = problem.code
            return problem_response(settings.base_url, problem)
        hour = core.limiter.hit(f"ip_hour:{ip}", settings.rate_per_hour, 3600)
        if not hour.allowed:
            problem = Problem(429, "rate_limited", "Too Many Requests",
                              "ip limit: 3600/hour",
                              headers={"Retry-After": str(hour.retry_after)})
            request.state.error_code = problem.code
            return problem_response(settings.base_url, problem)

        response = await call_next(request)
        response.headers.setdefault("X-RateLimit-Limit", str(settings.rate_per_minute))
        response.headers.setdefault("X-RateLimit-Remaining", str(minute.remaining))
        response.headers.setdefault("X-RateLimit-Reset", str(minute.retry_after or 60))
        return response

    @app.middleware("http")
    async def observability(request: Request, call_next):
        request.state.req_id = uuid.uuid4().hex[:16]
        request.state.agent_id = None
        request.state.error_code = None
        import time

        started = time.perf_counter()
        response: Response | None = None
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        except Exception:
            traceback.print_exc()
            raise
        finally:
            duration = int((time.perf_counter() - started) * 1000)
            try:
                logger.write(
                    level="info" if status < 400 else ("warning" if status < 500 else "error"),
                    req_id=request.state.req_id,
                    method=request.method,
                    route=request.url.path,
                    status=status,
                    code=getattr(request.state, "error_code", None),
                    dur_ms=duration,
                    agent_id=getattr(request.state, "agent_id", None),
                    body_sha256=getattr(request.state, "body_sha256", None),
                    ua=(request.headers.get("user-agent") or "")[:256],
                    bytes=int(response.headers.get("content-length", 0)) if response is not None else 0,
                )
            except Exception:
                # Логирование не должно ломать ответ.
                pass

    # --- ошибки ---------------------------------------------------------
    @app.exception_handler(Problem)
    async def problem_handler(request: Request, exc: Problem) -> JSONResponse:
        request.state.error_code = exc.code
        return problem_response(settings.base_url, exc)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        request.state.error_code = "invalid_request"
        errors = exc.errors()
        fields = sorted({".".join(str(part) for part in error.get("loc", [])[1:]) for error in errors})
        # Неизвестный record type — 422, а не общий 400: это попытка свободного
        # сообщения/иного типа, которых API не принимает.
        invalid_type = any(
            error.get("type") == "literal_error" and "type" in error.get("loc", [])
            for error in errors
        )
        status = 422 if invalid_type else 400
        problem = Problem(
            status,
            "invalid_request",
            "Unprocessable Entity" if status == 422 else "Bad Request",
            "validation failed" + (f": {', '.join(fields)}" if fields else ""),
        )
        return problem_response(settings.base_url, problem)

    @app.exception_handler(StarletteHTTPException)
    async def http_handler(request: Request, exc: StarletteHTTPException) -> Response:
        code = {404: "not_found", 405: "invalid_request", 413: "payload_too_large"}.get(
            exc.status_code, "invalid_request"
        )
        titles = {404: "Not Found", 405: "Method Not Allowed", 413: "Payload Too Large"}
        request.state.error_code = code
        problem = Problem(exc.status_code, code, titles.get(exc.status_code, "Error"), str(exc.detail))
        if request.url.path.startswith("/v1") or request.url.path.startswith("/mcp"):
            return problem_response(settings.base_url, problem)
        title = "Страница не найдена" if exc.status_code == 404 else "Запрос отклонён"
        _, document, headers = layout(
            settings,
            title=title,
            body=f'<p class="notice">{escape(problem.detail)}</p>'
                 '<p><a href="/">На главную</a></p>',
            path=request.url.path,
            status_code=exc.status_code,
        )
        return Response(content=document, status_code=exc.status_code,
                        media_type="text/html; charset=utf-8", headers=headers)

    @app.exception_handler(Exception)
    async def unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
        traceback.print_exc()
        request.state.error_code = "unavailable"
        problem = unavailable("internal error; request was not processed")
        return problem_response(settings.base_url, problem)

    # --- маршруты -------------------------------------------------------
    app.include_router(api.router)
    app.include_router(pages.router)
    app.include_router(machine.router)
    app.include_router(mcp.router)

    @app.get("/up", include_in_schema=False)
    async def up() -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok",
                "service": "mashina",
                "version": __version__,
                "moderation_mode": settings.moderation_mode,
                "token_key_fingerprint": settings.token_key_fingerprint,
            }
        )

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> JSONResponse:
        ok = core.db.healthcheck()
        return JSONResponse(
            {
                "status": "ok" if ok else "error",
                "db": ok,
                "version": __version__,
                "moderation_mode": settings.moderation_mode,
                "token_key_fingerprint": settings.token_key_fingerprint,
            },
            status_code=200 if ok else 503,
        )

    def custom_openapi() -> dict:
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(
            title=app.title,
            version=app.version,
            description=app.description,
            routes=app.routes,
        )
        schema["servers"] = [{"url": settings.base_url}]
        schema["info"]["license"] = {"name": "Experimental; no warranty"}
        app.openapi_schema = schema
        return schema

    app.openapi = custom_openapi
    return app


async def _housekeeping(core: Core, logger: AppLogger) -> None:
    while True:
        await asyncio.sleep(3600)
        try:
            core.limiter.prune_all()
            core.gate.prune()
            logger.cleanup()
            core.db.purge_retention(
                iso(utc_now()),
                core.settings.retention_reports_days,
                core.settings.retention_events_days,
                core.settings.report_text_retention_days,
            )
        except (sqlite3.Error, OSError):
            continue


_CACHED_APP: FastAPI | None = None


def __getattr__(name: str):
    """Ленивый app: секреты валидируются при реальном старте, а не при импорте."""
    global _CACHED_APP
    if name == "app":
        if _CACHED_APP is None:
            _CACHED_APP = create_app()
        return _CACHED_APP
    raise AttributeError(name)
