"""Публичные страницы, юридические тексты, отсутствие куки и гейта на чтение."""

from __future__ import annotations

import sqlite3

LEGAL = ["/rules", "/privacy", "/disclaimer", "/abuse", "/takedowns"]


def test_legal_pages_are_open_without_captcha(client):
    for path in LEGAL:
        response = client.get(path)
        assert response.status_code == 200, path
        assert "text/html" in response.headers["content-type"]
        assert "set-cookie" not in response.headers
    for path in ["/rules", "/privacy", "/disclaimer", "/abuse"]:
        text = client.get(path).text
        assert "черновик" not in text.lower()
        assert "ожидает проверки юристом" not in text.lower()
    privacy = client.get("/privacy").text
    assert "privacy@obkatka54.ru" in privacy
    abuse = client.get("/abuse").text
    for code in ["copyright_claim", "pdn", "policy_other", "error_claim"]:
        assert code in abuse
    assert client.get("/").status_code == 200
    assert client.get("/about").status_code == 200


def test_read_pages_do_not_require_token(client):
    for path in ["/", "/v1/feed", "/v1/status", "/feed.xml", "/feed.json", "/sitemap.xml"]:
        assert client.get(path).status_code == 200, path


def test_security_headers_and_no_js(client):
    response = client.get("/")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    csp = response.headers["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "form-action 'self'" in csp
    assert "<script src=" not in response.text
    assert "javascript:" not in response.text
    assert "set-cookie" not in response.headers


def test_machine_files_survive_database_failure(client, monkeypatch):
    core = client.app.state.core

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("db is down")

    monkeypatch.setattr(core.db, "fetch_all", broken)

    for path in ["/robots.txt", "/llms.txt", "/llms-full.txt",
                 "/.well-known/security.txt", "/.well-known/mcp.json"]:
        response = client.get(path)
        assert response.status_code == 200, path

    sitemap = client.get("/sitemap.xml")
    assert sitemap.status_code == 200
    assert "/rules" in sitemap.text
    assert client.get("/feed.json").status_code == 200
    assert client.get("/feed.xml").status_code == 200
    assert client.get("/feed.json").json()["items"] == []


def test_html_404_is_textual(client):
    response = client.get("/no-such-page")
    assert response.status_code == 404
    assert "text/html" in response.headers["content-type"]
    assert "Страница не найдена" in response.text


def test_api_404_is_problem_json(client):
    response = client.get("/v1/artifacts/does-not-exist")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["code"] == "not_found"
