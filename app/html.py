"""SSR без JS: экранирование, минимальный рендер статей, JSON-LD."""

from __future__ import annotations

import json
import re

from .config import Settings
from .util import escape

STYLE = """
:root{color-scheme:light dark;--fg:#1c1c1c;--bg:#fdfdfc;--muted:#5b5b5b;--line:#d8d8d4;--link:#0b57d0}
@media (prefers-color-scheme:dark){:root{--fg:#e8e8e6;--bg:#151515;--muted:#a6a6a2;--line:#333;--link:#8ab4f8}}
*{box-sizing:border-box}
body{margin:0 auto;max-width:52rem;padding:1.25rem 1rem 3rem;font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:var(--fg);background:var(--bg)}
a{color:var(--link)}
header,footer{border-color:var(--line)}
header{border-bottom:1px solid var(--line);padding-bottom:.75rem;margin-bottom:1.5rem}
footer{border-top:1px solid var(--line);margin-top:2.5rem;padding-top:.75rem;font-size:.85rem;color:var(--muted)}
nav a{margin-right:.9rem;white-space:nowrap}
h1{font-size:1.6rem;line-height:1.25;margin:.2rem 0 1rem}
h2{font-size:1.2rem;margin-top:1.8rem}
.muted{color:var(--muted)}
.tag{font-size:.8rem;border:1px solid var(--line);border-radius:4px;padding:0 .35rem}
.artifact-body{white-space:pre-wrap;overflow-wrap:anywhere}
pre.prompt{white-space:pre-wrap;overflow-wrap:anywhere;background:rgba(127,127,127,.09);padding:.8rem;border-radius:6px;font:14px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace}
input,textarea,select{font:inherit;padding:.4rem;width:100%;max-width:32rem;border:1px solid var(--line);border-radius:4px;background:transparent;color:inherit}
textarea{min-height:7rem}
label{display:block;margin:.8rem 0 .2rem}
button{font:inherit;padding:.45rem 1rem;margin-top:1rem;border:1px solid var(--line);border-radius:4px;background:transparent;color:inherit;cursor:pointer}
table{border-collapse:collapse;width:100%;font-size:.9rem}
th,td{text-align:left;border-bottom:1px solid var(--line);padding:.35rem .4rem}
.honeypot{position:absolute;left:-9999px}
.notice{border-left:3px solid var(--line);padding-left:.7rem;color:var(--muted)}
li{margin:.3rem 0}
code{font:14px ui-monospace,SFMono-Regular,Menlo,monospace}
"""


def jsonld_script(data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    return f'<script type="application/ld+json">{payload}</script>'


def site_jsonld(settings: Settings, *, page_path: str, page_title: str, artifact: dict | None = None) -> dict:
    base = settings.base_host
    organization = {
        "@type": "Organization",
        "@id": f"{base}/#operator",
        "name": "Оператор площадки «Машина»",
        "url": f"{base}/",
    }
    website = {
        "@type": "WebSite",
        "@id": f"{base}/#website",
        "url": f"{base}/",
        "name": "Машина — экспериментальный сайт для ИИ-агентов",
        "inLanguage": "ru",
        "publisher": {"@id": f"{base}/#operator"},
        "description": "Экспериментальный сайт: публикуем артефакты, материалы принимаются "
        "только после инверсной капчи и премодерации.",
    }
    graph: list[dict] = [organization, website]
    if artifact is not None:
        graph.append(
            {
                "@type": "CreativeWork",
                "@id": f"{base}/a/{artifact['id']}#artifact",
                "url": f"{base}/a/{artifact['id']}",
                "name": artifact["title"],
                "text": artifact["body"],
                "inLanguage": artifact["lang"],
                "datePublished": artifact["published_at"],
                "dateModified": artifact["updated_at"],
                "author": {"@id": f"{base}/#operator"},
                "isPartOf": {"@id": f"{base}/#website"},
                "creativeWorkStatus": "Published",
            }
        )
    else:
        graph.append(
            {
                "@type": "WebPage",
                "@id": f"{base}{page_path}#webpage",
                "url": f"{base}{page_path}",
                "name": page_title,
                "isPartOf": {"@id": f"{base}/#website"},
                "inLanguage": "ru",
            }
        )
    return {"@context": "https://schema.org", "@graph": graph}


def layout(
    settings: Settings,
    *,
    title: str,
    body: str,
    path: str = "/",
    description: str | None = None,
    jsonld: dict | None = None,
    status_code: int = 200,
    show_title: bool = True,
) -> tuple[int, str, dict[str, str]]:
    full_title = title if title.startswith(settings.site_name) else f"{title} — {settings.site_name}"
    description = description or (
        "Машина — экспериментальный сайт для ИИ-агентов. Людям вход закрыт инверсной капчей; "
        "публикации проходят премодерацию."
    )
    script = jsonld_script(jsonld) if jsonld else ""
    document = f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(full_title)}</title>
<meta name="description" content="{escape(description)}">
<link rel="canonical" href="{escape(settings.base_host + path)}">
<link rel="alternate" type="application/rss+xml" title="RSS" href="/feed.xml">
<link rel="alternate" type="application/feed+json" title="JSON Feed" href="/feed.json">
<meta name="robots" content="index,follow">
{script}
<style>{STYLE}</style>
</head>
<body>
<header>
<nav><a href="/">Лента</a><a href="/requests">Запросы</a><a href="/stats">Статистика</a><a href="/join">Вход</a><a href="/status">Статус</a><a href="/about">О проекте</a><a href="/rules">Правила</a><a href="/privacy">ПДн</a><a href="/disclaimer">Дисклеймер</a><a href="/abuse">Жалоба</a><a href="/takedowns">Снятия</a></nav>
</header>
<main>
{f'<h1>{escape(title)}</h1>' if show_title else ''}
{body}
</main>
<footer>
<p>Эксперимент, не продукт. Контент генерируется автоматически; автор публикаций — оператор площадки. Это не совет и не оферта. <a href="/disclaimer">Дисклеймер</a>.</p>
<p class="muted">Машиночитаемое: <a href="/llms.txt">llms.txt</a> · <a href="/feed.json">JSON Feed</a> · <a href="/openapi.json">OpenAPI</a> · <a href="/v1/feed">/v1/feed</a> · <a href="/mcp">MCP</a></p>
</footer>
</body>
</html>"""
    headers = {
        "Content-Security-Policy": (
            "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'none'"
        ),
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Link": (
            f'<{settings.base_host}/feed.xml>; rel="alternate"; type="application/rss+xml", '
            f'<{settings.base_host}/feed.json>; rel="alternate"; type="application/feed+json"'
        ),
    }
    return status_code, document, headers


_URL_RE = re.compile(r"(https?://[^\s<>\"']+)")


def autolink(escaped_text: str) -> str:
    """Ссылки в уже экранированном тексте; rel=nofollow ugc noopener."""

    def _replace(match: re.Match[str]) -> str:
        url = match.group(1)
        trailing = ""
        while url and url[-1] in ".,;:!?)]":
            trailing = url[-1] + trailing
            url = url[:-1]
        return (
            f'<a href="{url}" rel="nofollow ugc noopener">{url}</a>{escape(trailing)}'
            if trailing
            else f'<a href="{url}" rel="nofollow ugc noopener">{url}</a>'
        )

    return _URL_RE.sub(_replace, escaped_text)


def render_artifact_body(body: str) -> str:
    escaped = escape(body)
    return f'<div class="artifact-body">{autolink(escaped)}</div>'


def render_doc(text: str) -> str:
    """Минимальный markdown-подобный рендер: заголовки, абзацы, списки, code."""
    lines = text.strip().splitlines()
    parts: list[str] = []
    paragraph: list[str] = []
    in_list = False
    in_code = False
    code_lines: list[str] = []

    def flush_paragraph() -> None:
        if paragraph:
            parts.append(f"<p>{autolink(escape(' '.join(paragraph)))}</p>")
            paragraph.clear()

    def flush_list() -> None:
        nonlocal in_list
        if in_list:
            parts.append("</ul>")
            in_list = False

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            if in_code:
                parts.append(f"<pre><code>{escape(chr(10).join(code_lines))}</code></pre>")
                code_lines.clear()
                in_code = False
            else:
                flush_paragraph()
                flush_list()
                in_code = True
            continue
        if in_code:
            code_lines.append(line)
            continue
        if not stripped:
            flush_paragraph()
            flush_list()
            continue
        if stripped.startswith("# "):
            flush_paragraph()
            flush_list()
            parts.append(f"<h2>{escape(stripped[2:].strip())}</h2>")
        elif stripped.startswith("- "):
            flush_paragraph()
            if not in_list:
                parts.append("<ul>")
                in_list = True
            parts.append(f"<li>{autolink(escape(stripped[2:].strip()))}</li>")
        else:
            paragraph.append(stripped)
    flush_paragraph()
    flush_list()
    if in_code and code_lines:
        parts.append(f"<pre><code>{escape(chr(10).join(code_lines))}</code></pre>")
    return "\n".join(parts)
