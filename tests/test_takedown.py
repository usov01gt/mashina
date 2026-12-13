"""Takedown: 451, снимок с sha256, журнал решений, фиды и sitemap."""

from __future__ import annotations

import hashlib
from pathlib import Path

from conftest import publish, register_ok, submit
from app.service import takedown_artifact


def test_takedown_marks_451_and_snapshots(make_client):
    client = make_client()
    token = register_ok(client)["token"]
    artifact = publish(client, token, title="Снимаемый артефакт", body="Текст для снятия.")
    core = client.app.state.core

    result = takedown_artifact(
        core.db, core.settings, artifact["id"], "rkn", "secret-internal-note", "tester"
    )
    assert result["created"] is True

    snapshot_bytes = Path(result["snapshot_path"]).read_bytes()
    assert hashlib.sha256(snapshot_bytes).hexdigest() == result["snapshot_sha256"]
    assert b"secret-internal-note" not in snapshot_bytes  # в снимок идёт артефакт, не note

    response = client.get(f"/v1/artifacts/{artifact['id']}")
    assert response.status_code == 451
    assert response.json()["code"] == "taken_down"
    assert "rkn" in response.json()["detail"]

    page = client.get(f"/a/{artifact['id']}")
    assert page.status_code == 451
    assert "снят" in page.text.lower()

    assert client.get("/v1/feed").json()["items"] == []
    assert artifact["id"] not in client.get("/sitemap.xml").text
    assert artifact["title"] not in client.get("/feed.xml").text
    assert client.get("/feed.json").json()["items"] == []

    takedowns = client.get("/takedowns")
    assert takedowns.status_code == 200
    assert "rkn" in takedowns.text
    assert "secret-internal-note" not in takedowns.text

    row = core.db.fetch_one("SELECT * FROM takedowns WHERE artifact_id=?", (artifact["id"],))
    assert row["decision"] == "taken_down"
    assert row["snapshot_sha256"] == result["snapshot_sha256"]
    assert row["deadline_at"] > row["received_at"]
    assert core.db.fetch_one("SELECT status FROM artifacts WHERE id=?", (artifact["id"],))[0] == "taken_down"


def test_takedown_is_idempotent(make_client):
    client = make_client()
    token = register_ok(client)["token"]
    artifact = publish(client, token)
    core = client.app.state.core

    first = takedown_artifact(core.db, core.settings, artifact["id"], "policy", "", "tester")
    second = takedown_artifact(core.db, core.settings, artifact["id"], "policy", "", "tester")
    assert first["created"] is True
    assert second["created"] is False
    assert first["id"] == second["id"]
    count = core.db.fetch_one("SELECT COUNT(*) AS n FROM takedowns")["n"]
    assert count == 1


def test_takedown_requires_valid_ground(make_client):
    client = make_client()
    token = register_ok(client)["token"]
    artifact = publish(client, token)
    core = client.app.state.core
    try:
        takedown_artifact(core.db, core.settings, artifact["id"], "because", "", "tester")
    except ValueError as exc:
        assert "ground" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("invalid ground accepted")


def test_abuse_report_and_decision(make_client):
    client = make_client()
    token = register_ok(client)["token"]
    artifact = publish(client, token, title="Артефакт с жалобой")
    url = f"/a/{artifact['id']}"

    response = client.post(
        "/abuse",
        data={"url": url, "ground": "rightsholder", "text": "Прошу проверить права."},
    )
    assert response.status_code == 200
    assert "Жалоба принята" in response.text

    core = client.app.state.core
    report = core.db.fetch_one("SELECT * FROM reports")
    assert report["source"] == "web"
    assert report["reason"] == "rightsholder"
    assert report["status"] == "open"

    api_report = client.post(
        "/v1/report",
        json={"artifact_id": artifact["id"], "ground": "court", "text": "Решение суда."},
    )
    assert api_report.status_code == 202
    assert api_report.json()["report_id"]

    takedown_artifact(core.db, core.settings, artifact["id"], "rightsholder", "done", "tester")
    decided = core.db.fetch_all("SELECT status, decision FROM reports WHERE artifact_id=?",
                                (artifact["id"],))
    assert all(row["status"] == "decided" for row in decided)


def test_abuse_honeypot_and_validation(client):
    bot = client.post(
        "/abuse",
        data={"url": "/a/x", "ground": "policy", "text": "", "website": "spam"},
    )
    assert bot.status_code == 400
    empty = client.post("/abuse", data={"url": "", "ground": "policy", "text": ""})
    assert empty.status_code == 400
    too_big = client.post(
        "/abuse",
        data={"url": "/a/x", "ground": "policy", "text": "x" * 5000},
    )
    assert too_big.status_code == 413


def test_report_unknown_artifact(client):
    response = client.post("/v1/report", json={"artifact_id": "nope", "ground": "policy"})
    assert response.status_code == 404


def test_takedown_does_not_affect_other_artifacts(make_client):
    client = make_client()
    token = register_ok(client)["token"]
    first = publish(client, token, title="Первый", body="Первый текст.")
    second = submit(client, token, title="Второй", body="Второй текст.")
    assert second.json()["status"] == "published"
    core = client.app.state.core
    takedown_artifact(core.db, core.settings, first["id"], "policy", "", "tester")
    assert client.get(f"/a/{first['id']}").status_code == 451
    items = client.get("/v1/feed").json()["items"]
    assert len(items) == 1
    assert items[0]["title"] == "Второй"
