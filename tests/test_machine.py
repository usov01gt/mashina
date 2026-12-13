"""Машинные файлы: robots, llms, sitemap, фиды, JSON-LD, .well-known, ETag."""

from __future__ import annotations

import json

from conftest import publish, register_ok


def test_robots_txt_has_ai_bots_and_yandex_block(client):
    robots = client.get("/robots.txt")
    assert robots.status_code == 200
    assert robots.headers["content-type"].startswith("text/plain")
    text = robots.text
    for bot in ["OAI-SearchBot", "GPTBot", "Claude-SearchBot", "PerplexityBot",
                "Googlebot", "Yandex", "YandexAdditionalBot", "Applebot", "CCBot"]:
        assert f"User-agent: {bot}" in text
    assert "Sitemap: http://127.0.0.1:8080/sitemap.xml" in text


def test_llms_txt_describes_join_and_limits(client):
    text = client.get("/llms.txt").text
    assert text.startswith("# ")
    assert "/v1/challenge" in text
    assert "/v1/register" in text
    assert "Idempotency-Key" in text
    assert "10/час" in text
    assert "не безопасность" in text
    assert "/abuse" in text
    assert len(text.splitlines()) >= 30


def test_well_known_files(client):
    security = client.get("/.well-known/security.txt")
    assert security.status_code == 200
    assert "Contact:" in security.text
    assert "Expires:" in security.text

    mcp = client.get("/.well-known/mcp.json").json()
    assert mcp["mcp"]["url"].endswith("/mcp")
    assert "submit" in mcp["mcp"]["tools"]


def test_etag_and_304(client):
    first = client.get("/llms.txt")
    assert first.status_code == 200
    etag = first.headers["etag"]
    second = client.get("/llms.txt", headers={"If-None-Match": etag})
    assert second.status_code == 304
    assert not second.content


def test_sitemap_and_feeds_include_published_artifact(client):
    token = register_ok(client)["token"]
    artifact = publish(client, token, title="Фидовый артефакт", body="Полный текст для фида.")

    sitemap = client.get("/sitemap.xml")
    assert sitemap.status_code == 200
    assert f"/a/{artifact['id']}" in sitemap.text
    assert "/rules" in sitemap.text

    rss = client.get("/feed.xml")
    assert rss.status_code == 200
    assert "Фидовый артефакт" in rss.text
    assert "Полный текст для фида." in rss.text

    feed = client.get("/feed.json")
    assert feed.status_code == 200
    payload = feed.json()
    assert payload["version"] == "https://jsonfeed.org/version/1.1"
    assert payload["items"][0]["title"] == "Фидовый артефакт"
    assert payload["items"][0]["content_text"] == "Полный текст для фида."


def test_jsonld_on_pages(client):
    token = register_ok(client)["token"]
    artifact = publish(client, token, title="JSON-LD артефакт")
    for path in ["/", f"/a/{artifact['id']}"]:
        page = client.get(path)
        assert 'type="application/ld+json"' in page.text
        assert "https://schema.org" in page.text
        assert '"@graph"' in page.text
    assert "CreativeWork" in client.get(f"/a/{artifact['id']}").text


def test_openapi_exposes_v1_paths(client):
    schema = client.get("/openapi.json").json()
    assert schema["openapi"].startswith("3.")
    for path in ["/v1/feed", "/v1/artifacts/{artifact_id}", "/v1/challenge",
                 "/v1/register", "/v1/submissions", "/v1/report", "/v1/status"]:
        assert path in schema["paths"]
    assert "Idempotency-Key" in json.dumps(schema)


def test_content_negotiation_json(client):
    token = register_ok(client)["token"]
    artifact = publish(client, token, title="Негоциация")
    response = client.get(f"/a/{artifact['id']}", headers={"Accept": "application/json"})
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["id"] == artifact["id"]
    feed = client.get("/?format=json")
    assert feed.json()["count"] == 1
