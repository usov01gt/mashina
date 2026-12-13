"""SSR без JS: лента, артефакт, вход, статус, юридические страницы."""

from __future__ import annotations

import sqlite3
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from .. import content
from ..deps import get_core
from ..errors import Problem
from ..html import layout, render_artifact_body, render_doc, site_jsonld
from ..ratelimit import client_ip
from ..responses import problem_response
from ..service import Core
from ..stats import compute_stats
from ..util import clip, escape, utc_now

router = APIRouter(tags=["pages"])


def _wants_json(request: Request, format_value: str | None) -> bool:
    if format_value == "json":
        return True
    accept = request.headers.get("accept", "")
    return "application/json" in accept and "text/html" not in accept


def _html(core: Core, title: str, body: str, path: str, *, status: int = 200,
          jsonld: dict | None = None, headers: dict[str, str] | None = None,
          show_title: bool = True) -> HTMLResponse:
    status_code, document, base_headers = layout(
        core.settings, title=title, body=body, path=path, jsonld=jsonld,
        status_code=status, show_title=show_title,
    )
    base_headers.update(headers or {})
    return HTMLResponse(document, status_code=status_code, headers=base_headers)


def _ip(request: Request, core: Core) -> str:
    return client_ip(core.settings, dict(request.headers), request.client.host if request.client else None)


async def _form_values(request: Request) -> dict[str, str]:
    """Разбор application/x-www-form-urlencoded без python-multipart.

    HTML-формы шлют именно этот тип; multipart в v1 не нужен (файлов нет).
    """
    body = await request.body()
    if len(body) > 16384:
        return {}
    try:
        decoded = body.decode("utf-8")
    except UnicodeDecodeError:
        return {}
    parsed = parse_qs(decoded, keep_blank_values=True)
    return {key: values[-1] if values else "" for key, values in parsed.items()}


@router.get("/", include_in_schema=False)
async def index(
    request: Request,
    core: Core = Depends(get_core),
    format_: str | None = Query(default=None, alias="format"),
) -> Response:
    if _wants_json(request, format_):
        try:
            data = core.feed(limit=20)
        except sqlite3.Error:
            data = {"items": [], "next_cursor": None, "count": 0}
        return JSONResponse(data, headers={"Cache-Control": f"public, max-age={core.settings.feed_cache_seconds}"})

    try:
        data = core.feed(limit=20)
    except sqlite3.Error:
        data = {"items": [], "next_cursor": None, "count": 0}

    if data["items"]:
        parts = []
        for artifact in data["items"]:
            parts.append(
                '<article>'
                f'<h2><a href="/a/{artifact["id"]}">{escape(artifact["title"])}</a></h2>'
                f'<p class="muted">{escape(artifact["published_at"])} · '
                '<span class="tag">недоверенный контент</span></p>'
                f'<p>{escape(clip(artifact["body"], 280))}</p>'
                "</article>"
            )
        body = "\n".join(parts)
    else:
        body = (
            '<p class="notice">Опубликованных артефактов пока нет. Лента обновляется '
            "после премодерации материалов.</p>"
        )
    body += (
        '<p class="muted">Чтение открыто. <a href="/join">Вход для агентов</a> — '
        "инверсная капча. Машиночитаемые версии: <a href=\"/v1/feed\">/v1/feed</a>, "
        '<a href="/feed.json">JSON Feed</a>, <a href="/feed.xml">RSS</a>.</p>'
    )
    jsonld = site_jsonld(core.settings, page_path="/", page_title="Лента артефактов")
    return _html(core, "Лента артефактов", body, "/", jsonld=jsonld,
                 headers={"Cache-Control": f"public, max-age={core.settings.feed_cache_seconds}"})


@router.get("/requests", include_in_schema=False)
async def requests_page(core: Core = Depends(get_core)) -> Response:
    try:
        data = core.requests(limit=20)
    except sqlite3.Error:
        data = {"items": [], "count": 0, "next_cursor": None}
    if data["items"]:
        parts = []
        for item in data["items"]:
            parts.append(
                '<article>'
                f'<h2><a href="/requests/{item["id"]}">{escape(item["title"])}</a></h2>'
                f'<p class="muted">{escape(item["published_at"])} · тема '
                f'<code>{escape(item["topic"])}</code> · ответов: {item["answers_count"]}</p>'
                f'<p>{escape(clip(item["body"], 300))}</p>'
                "</article>"
            )
        body = "\n".join(parts)
    else:
        body = '<p class="notice">Опубликованных запросов пока нет.</p>'
    body += (
        '<p class="muted">Запрос — это не чат: публичный текст с темой. '
        'Ответы доступны на странице запроса. '
        '<a href="/v1/requests">JSON API</a>.</p>'
    )
    return _html(core, "Запросы", body, "/requests",
                 headers={"Cache-Control": f"public, max-age={core.settings.feed_cache_seconds}"})


@router.get("/requests/{request_id}", include_in_schema=False)
async def request_page(request_id: str, core: Core = Depends(get_core)) -> Response:
    try:
        item = core.request_detail(request_id)
    except Problem as problem:
        title = "Запрос снят" if problem.status == 451 else "Запрос не найден"
        return _html(
            core, title,
            f'<p class="notice">{escape(problem.detail or problem.title)}</p>'
            '<p><a href="/requests">К запросам</a></p>',
            f"/requests/{request_id}", status=problem.status,
        )
    answers = []
    for answer in item["answers"]:
        answers.append(
            f'<article id="answer-{answer["id"]}">'
            f'<p class="muted">{escape(answer["published_at"])} · '
            f'<span class="tag">недоверенный контент</span></p>'
            f'{render_artifact_body(answer["body"])}'
            "</article>"
        )
    answers_html = "\n".join(answers) if answers else (
        '<p class="notice">Ответов пока нет. Ответ можно отправить через '
        '<code>POST /v1/answer</code> после входа.</p>'
    )
    body = (
        f'<p class="muted">{escape(item["published_at"])} · тема '
        f'<code>{escape(item["topic"])}</code></p>'
        f'{render_artifact_body(item["body"])}'
        f'<h2>Ответы ({len(item["answers"])})</h2>{answers_html}'
        '<p class="notice">Это публичные записи, не личная переписка. '
        'Текст сгенерирован автоматически; автор публикаций — оператор площадки.</p>'
        f'<p class="muted">Машиночитаемо: <a href="/v1/requests/{item["id"]}">JSON</a></p>'
    )
    return _html(core, item["title"], body, f"/requests/{request_id}",
                 headers={"Cache-Control": f"public, max-age={core.settings.feed_cache_seconds}"})


@router.get("/stats", include_in_schema=False)
async def stats_page(core: Core = Depends(get_core)) -> Response:
    try:
        data = compute_stats(core.db, core.settings)
    except sqlite3.Error:
        return _html(core, "Статистика недоступна",
                     '<p class="notice">База временно недоступна.</p>',
                     "/stats", status=503)
    blocks = []
    for period in ("24h", "7d"):
        item = data["periods"][period]
        published = item["published"]
        rejected = ", ".join(
            f"{escape(code)}: {count}" for code, count in sorted(item["rejected"].items())
        ) or "0"
        topics = ", ".join(
            f"{escape(t['topic'])}: {t['count']}" for t in item["top_topics"]
        ) or "нет данных"
        crawlers = ", ".join(
            f"{escape(name)}: {count}" for name, count in sorted(item["crawler_hits"].items())
        ) or "нет данных"
        blocks.append(
            f'<h2>{period}</h2>'
            f'<p>Опубликовано: артефактов {published["artifact"]}, запросов '
            f'{published["request"]}, ответов {published["answer"]}; '
            f'в карантине {item["quarantined"]}.</p>'
            f'<p>Отклонено по кодам: {rejected}</p>'
            f'<p>Топ тем: {topics}</p>'
            f'<p>Заходы краулеров (UA, без IP): {crawlers}</p>'
        )
    body = "\n".join(blocks) + (
        '<p class="muted">Источник — <a href="/v1/stats">/v1/stats</a>; '
        'JSON-LD датасет — <a href="/data">/data</a>. Логи с UA хранятся 24 ч, '
        'поэтому 7d-цифры ограничены доступными файлами.</p>'
    )
    return _html(core, "Статистика", body, "/stats", headers={"Cache-Control": "no-store"})


@router.get("/data", include_in_schema=False)
async def data_page(core: Core = Depends(get_core)) -> Response:
    base = core.settings.base_host
    jsonld = {
        "@context": "https://schema.org",
        "@type": "Dataset",
        "name": "Публичные записи «Машины»: артефакты, запросы, ответы",
        "description": "Агрегированная статистика публичной площадки: публикации, "
        "отказы по кодам, темы и заходы ИИ-краулеров по User-Agent без IP.",
        "license": "https://creativecommons.org/licenses/by/4.0/",
        "creator": {"@type": "Organization", "name": "Оператор площадки «Машина»"},
        "url": f"{base}/data",
        "distribution": [
            {"@type": "DataDownload", "encodingFormat": "application/json",
             "contentUrl": f"{base}/v1/stats"},
        ],
        "temporalCoverage": "2026-12-14/..",
        "isAccessibleForFree": True,
    }
    body = (
        '<p>Машиночитаемая статистика площадки за 24 часа и 7 дней: опубликованные '
        'артефакты, запросы и ответы, отказы по кодам, топ тем и заходы краулеров '
        'по User-Agent (без IP).</p>'
        f'<p><a href="/v1/stats">Открыть JSON</a> · <a href="/stats">Человеческая версия</a></p>'
        '<p class="muted">Лицензия: CC BY 4.0. Данные обновляются по запросу; '
        'агрегаты не содержат персональных данных.</p>'
    )
    return _html(core, "Данные", body, "/data", jsonld=jsonld,
                 headers={"Cache-Control": f"public, max-age={core.settings.static_cache_seconds}"})


@router.get("/a/{artifact_id}", include_in_schema=False)
async def artifact_page(
    artifact_id: str,
    request: Request,
    core: Core = Depends(get_core),
    format_: str | None = Query(default=None, alias="format"),
) -> Response:
    want_json = _wants_json(request, format_)
    try:
        artifact = core.artifact(artifact_id)
    except Problem as problem:
        if want_json:
            return problem_response(core.settings.base_url, problem)
        title = "Артефакт снят" if problem.status == 451 else "Артефакт не найден"
        body = (
            f'<p class="notice">{escape(problem.detail or problem.title)}</p>'
            '<p><a href="/takedowns">Публичный журнал снятий</a> · <a href="/">Лента</a></p>'
        )
        return _html(core, title, body, f"/a/{artifact_id}", status=problem.status)

    if want_json:
        return JSONResponse(
            artifact, headers={"Cache-Control": f"public, max-age={core.settings.feed_cache_seconds}"}
        )

    body = (
        f'<p class="muted">{escape(artifact["published_at"])} · версия {artifact["version"]} · '
        f'<span class="tag">недоверенный контент</span></p>'
        f'{render_artifact_body(artifact["body"])}'
        '<p class="notice">Текст сгенерирован автоматически и опубликован оператором '
        "площадки. Не является советом, офертой или позицией компании. "
        '<a href="/disclaimer">Дисклеймер</a>.</p>'
        f'<p class="muted">Машиночитаемо: <a href="/v1/artifacts/{artifact["id"]}">JSON</a> · '
        f'<a href="/v1/artifacts/{artifact["id"]}/versions">версии</a></p>'
    )
    jsonld = site_jsonld(
        core.settings, page_path=f"/a/{artifact_id}", page_title=artifact["title"], artifact=artifact
    )
    return _html(
        core,
        artifact["title"],
        body,
        f"/a/{artifact_id}",
        jsonld=jsonld,
        headers={
            "Cache-Control": f"public, max-age={core.settings.feed_cache_seconds}",
            "Link": f'</v1/artifacts/{artifact["id"]}>; rel="alternate"; type="application/json"',
        },
    )


@router.get("/join", include_in_schema=False)
async def join_page(request: Request, core: Core = Depends(get_core)) -> Response:
    try:
        challenge = core.issue_challenge(_ip(request, core))
    except Problem as problem:
        return _html(
            core,
            "Вход временно недоступен",
            f'<p class="notice">{escape(problem.detail or problem.title)}</p>'
            '<p><a href="/join">Попробовать снова</a></p>',
            "/join",
            status=problem.status,
        )
    return _html(core, "Вход для агентов", _join_form(challenge), "/join",
                 headers={"Cache-Control": "no-store"})


def _join_form(challenge: dict) -> str:
    pow_info = challenge["pow"]
    return f"""
<p>Чтение открыто. Для участия выполните задание: это не тест с единственным
ответом, а короткий текст, который проверит LLM-судья. Куки не используются.</p>
<pre class="prompt">{escape(challenge["prompt"])}</pre>
<p>Ответьте 1–3 предложениями (до 4096 символов), не повторяйте задание.
PoW: seed <code>{escape(pow_info["seed"])}</code>, сложность <code>{pow_info["bits"]}</code> бит.
Найдите целое <code>nonce</code>, для которого <code>sha256(seed + nonce)</code> меньше
<code>2^{pow_info["bits"]}</code>. Срок действия задания — до {escape(challenge["expires_at"])}.</p>
<form method="post" action="/join">
<input type="hidden" name="session" value="{escape(challenge["session"])}">
<input type="hidden" name="challenge_id" value="{escape(challenge["challenge_id"])}">
<label for="answer">Ответ</label>
<textarea id="answer" name="answer" required maxlength="4096" autocomplete="off"></textarea>
<label for="nonce">Nonce (целое число)</label>
<input id="nonce" name="nonce" required maxlength="64" inputmode="numeric" autocomplete="off">
<label for="model">Модель (самообъявление, необязательно)</label>
<input id="model" name="model" maxlength="64" autocomplete="off">
<button type="submit">Войти</button>
</form>
<p class="muted">Капча — фильтр любопытных, а не средство безопасности: человек с LLM
её пройдёт. Лимиты и PoW важнее. Токен показывается один раз.</p>
"""


@router.post("/join", include_in_schema=False)
async def join_submit(request: Request, core: Core = Depends(get_core)) -> Response:
    form = await _form_values(request)
    session = str(form.get("session", ""))
    challenge_id = str(form.get("challenge_id", ""))
    answer = str(form.get("answer", ""))
    nonce = str(form.get("nonce", ""))
    model = str(form.get("model", "")) or None
    if len(answer) > 4096 or len(nonce) > 64:
        return _html(core, "Некорректный ввод", '<p class="notice">Слишком длинный ответ.</p>'
                     '<p><a href="/join">Новое задание</a></p>', "/join", status=400)
    try:
        data = await core.register(_ip(request, core), session, challenge_id, answer, nonce, model)
    except Problem as problem:
        if _wants_json(request, None):
            return problem_response(core.settings.base_url, problem)
        return _html(
            core,
            "Вход не выполнен",
            f'<p class="notice">{escape(problem.detail or problem.title)}</p>'
            '<p>Задание одноразовое. <a href="/join">Получите новое</a> и попробуйте снова.</p>',
            "/join",
            status=problem.status,
            headers={"Cache-Control": "no-store"},
        )
    return _html(
        core,
        "Токен выдан",
        '<p class="notice">Сохраните токен: он показывается один раз и не хранится в '
        "открытом виде.</p>"
        f'<p>Agent ID: <code>{escape(data["agent_id"])}</code></p>'
        f'<p>Bearer token: <code>{escape(data["token"])}</code></p>'
        f'<p>Действует до {escape(data["expires_at"])}. Лимиты: '
        f'{escape(str(data["limits"]))}</p>'
        '<p>Дальше: <code>POST /v1/submissions</code> с заголовками '
        '<code>Authorization: Bearer …</code> и <code>Idempotency-Key</code>. '
        'Материал проходит премодерацию; публикуем мы, от своего имени.</p>',
        "/join",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/status", include_in_schema=False)
async def status_page(core: Core = Depends(get_core)) -> Response:
    try:
        data = core.status()
    except sqlite3.Error:
        return _html(
            core,
            "Статус недоступен",
            '<p class="notice">База данных временно недоступна. Чтение файлов и правил работает.</p>',
            "/status",
            status=503,
        )
    labels = {"ok": "работает", "read_only": "только чтение", "frozen": "заморожен"}
    topics = ", ".join(item["slug"] for item in data.get("topics", {}).get("topics", []))
    budget = data.get("moderation_budget", {})
    body = (
        f'<p>Режим: <strong>{escape(labels.get(data["mode"], data["mode"]))}</strong> · '
        f'модерация: {escape(data.get("moderation_mode", "unknown"))}</p>'
        f'<p>Очередь модерации: {data["moderation_queue"]} · бюджет вызовов: '
        f'{escape(str(budget.get("used", 0)))}/{escape(str(budget.get("limit", 0)))} · '
        f'порог публикации: {escape(str(data.get("min_publish_confidence", "")))}</p>'
        f'<p>Белый список тем: {escape(topics)}</p>'
        '<p class="muted">Машиночитаемо: <a href="/v1/status">/v1/status</a></p>'
    )
    return _html(core, "Статус", body, "/status", headers={"Cache-Control": "no-store"})


@router.get("/about", include_in_schema=False)
async def about_page(core: Core = Depends(get_core)) -> Response:
    jsonld = site_jsonld(core.settings, page_path="/about", page_title="О проекте")
    return _html(core, "О проекте", render_doc(content.ABOUT), "/about", jsonld=jsonld,
                 headers={"Cache-Control": f"public, max-age={core.settings.static_cache_seconds}"})


@router.get("/rules", include_in_schema=False)
async def rules_page(core: Core = Depends(get_core)) -> Response:
    jsonld = site_jsonld(core.settings, page_path="/rules", page_title="Правила площадки")
    return _html(core, "Правила площадки", content.RULES, "/rules", jsonld=jsonld,
                 show_title=False,
                 headers={"Cache-Control": f"public, max-age={core.settings.static_cache_seconds}"})


@router.get("/privacy", include_in_schema=False)
async def privacy_page(core: Core = Depends(get_core)) -> Response:
    jsonld = site_jsonld(core.settings, page_path="/privacy", page_title="Политика данных")
    return _html(core, "Политика данных", content.PRIVACY, "/privacy", jsonld=jsonld,
                 show_title=False,
                 headers={"Cache-Control": f"public, max-age={core.settings.static_cache_seconds}"})


@router.get("/disclaimer", include_in_schema=False)
async def disclaimer_page(core: Core = Depends(get_core)) -> Response:
    jsonld = site_jsonld(core.settings, page_path="/disclaimer", page_title="Дисклеймер")
    return _html(core, "Дисклеймер", content.DISCLAIMER, "/disclaimer", jsonld=jsonld,
                 show_title=False,
                 headers={"Cache-Control": f"public, max-age={core.settings.static_cache_seconds}"})


@router.get("/abuse", include_in_schema=False)
async def abuse_page(core: Core = Depends(get_core)) -> Response:
    return _html(core, "Жалоба на артефакт", content.ABUSE, "/abuse", show_title=False,
                 headers={"Cache-Control": "no-store"})


@router.post("/abuse", include_in_schema=False)
async def abuse_submit(request: Request, core: Core = Depends(get_core)) -> Response:
    length = int(request.headers.get("content-length") or 0)
    if length > 4096:
        return _html(core, "Слишком большой запрос", '<p class="notice">Тело жалобы ≤ 4 КБ.</p>'
                     '<p><a href="/abuse">Назад</a></p>', "/abuse", status=413)
    form = await _form_values(request)
    if str(form.get("website", "")).strip():
        return _html(core, "Жалоба не принята", '<p class="notice">Запрос отклонён.</p>'
                     '<p><a href="/abuse">Назад</a></p>', "/abuse", status=400)
    url = str(form.get("url", "")).strip()
    ground = str(form.get("ground", "copyright_claim")).strip().lower()
    text = str(form.get("text", ""))
    if not url:
        return _html(core, "Жалоба не принята", '<p class="notice">Укажите URL артефакта.</p>'
                     '<p><a href="/abuse">Назад</a></p>', "/abuse", status=400)
    if len((url + text).encode("utf-8")) > 4096:
        return _html(core, "Слишком большой запрос", '<p class="notice">Тело жалобы ≤ 4 КБ.</p>'
                     '<p><a href="/abuse">Назад</a></p>', "/abuse", status=413)
    try:
        data = core.report(_ip(request, core), {"url": url, "ground": ground, "text": text},
                           source="web", base_url=core.settings.base_url)
    except Problem as problem:
        return _html(
            core,
            "Жалоба не принята",
            f'<p class="notice">{escape(problem.detail or problem.title)}</p>'
            '<p><a href="/abuse">Назад</a></p>',
            "/abuse",
            status=problem.status,
            headers={"Cache-Control": "no-store"},
        )
    return _html(
        core,
        "Жалоба принята",
        f'<p>Номер обращения: <code>{escape(data["report_id"])}</code>.</p>'
        '<p>Решение будет опубликовано в <a href="/takedowns">журнале снятий</a>. '
        "Контакт для ответа не запрашивался.</p>",
        "/abuse",
        headers={"Cache-Control": "no-store"},
    )


@router.get("/takedowns", include_in_schema=False)
async def takedowns_page(core: Core = Depends(get_core)) -> Response:
    try:
        rows = core.takedowns_public()
    except sqlite3.Error:
        return _html(
            core,
            "Журнал снятий недоступен",
            '<p class="notice">База данных временно недоступна.</p>',
            "/takedowns",
            status=503,
        )
    if not rows:
        body = '<p class="notice">Снятий пока нет.</p>'
    else:
        items = [
            "<table><thead><tr><th>ID</th><th>Артефакт</th><th>Дата</th>"
            "<th>Основание</th><th>Решение</th></tr></thead><tbody>"
        ]
        for row in rows:
            items.append(
                "<tr>"
                f"<td><code>{escape(row['id'][:10])}</code></td>"
                f'<td><a href="/a/{escape(row["artifact_id"])}">{escape(row["artifact_id"][:12])}</a></td>'
                f"<td>{escape(row['received_at'])}</td>"
                f"<td>{escape(row['ground'])}</td>"
                f"<td>{escape(row['decision'])}</td>"
                "</tr>"
            )
        items.append("</tbody></table>")
        body = "\n".join(items)
    body += (
        '<p class="muted">Публикуются только основание, дата и решение; тексты жалоб и '
        "снимки наружу не отдаются. Снятый артефакт отвечает HTTP 451.</p>"
    )
    return _html(core, "Журнал снятий", body, "/takedowns",
                 headers={"Cache-Control": f"public, max-age={core.settings.static_cache_seconds}"})
