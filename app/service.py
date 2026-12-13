"""Бизнес-логика v1: гейт, публикация, лента, жалобы, takedown."""

from __future__ import annotations

import hmac
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from .config import Settings
from .db import Database
from .errors import (
    bad_request,
    conflict,
    frozen,
    not_found,
    rate_limited,
    taken_down,
    unauthorized,
    unavailable,
)
from .gate import GateSession, GateStore, GateTask, GenerativeCaptcha, validate_answer_shape
from .judge import JudgeClient
from .moderation import PipelineResult, run_pipeline
from .ratelimit import FailureTracker, RateLimiter
from .security import new_token, pow_valid, task_mac, token_hash, token_prefix
from .topics import TOPIC_SLUGS, topic_public_dict
from .util import b64url_decode, b64url_encode, iso, parse_iso, safe_lang, sha256_hex, ulid, utc_now

ARTIFACT_AUTHOR = "Оператор площадки «Машина»"
PUBLIC_LIMITS = {
    "submissions_per_hour": 10,
    "submissions_per_day": 30,
    "submission_min_interval_seconds": 15,
    "feed_max_limit": 50,
}
TAKEDOWN_DEADLINES = {"rkn": 3600, "rightsholder": 24 * 3600, "court": 24 * 3600, "policy": 24 * 3600}
REPORT_GROUNDS = {
    "copyright_claim", "pdn", "policy_other", "error_claim",
    "rkn", "rightsholder", "court", "policy",
}


@dataclass
class Core:
    settings: Settings
    db: Database
    captcha: GenerativeCaptcha
    moderator: Any
    judge: JudgeClient
    gate: GateStore
    limiter: RateLimiter = field(default_factory=RateLimiter)
    failures: FailureTracker = field(default_factory=FailureTracker)

    # --- режим работы ---------------------------------------------------
    def mode(self) -> str:
        try:
            rows = {row["key"]: row["value"] for row in self.db.fetch_all("SELECT key, value FROM kv")}
        except sqlite3.Error:
            return "frozen"
        if rows.get("freeze") == "1":
            return "frozen"
        if rows.get("readonly") == "1":
            return "read_only"
        return "ok"

    def assert_writable(self) -> None:
        mode = self.mode()
        if mode == "frozen":
            raise frozen("site is frozen by operator; reads remain available")
        if mode == "read_only":
            raise frozen("site is read-only by operator; writes are disabled")

    def assert_capacity(self) -> None:
        if self.db.size_ratio() >= self.settings.db_max_ratio:
            raise unavailable("database is full; writes are stopped")

    def set_flag(self, key: str, value: bool) -> None:
        self.db.write(
            lambda conn: conn.execute(
                "INSERT INTO kv(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, "1" if value else "0"),
            )
        )

    # --- гейт: генеративные задания, сессии, PoW, судья -----------------
    def issue_challenge(self, ip: str, session_token: str | None = None) -> dict:
        self.assert_writable()
        self.assert_capacity()
        blocked = self.failures.block_seconds(ip)
        if blocked:
            raise rate_limited("too many failed challenges", blocked)

        session = self.gate.get_session(session_token, ip) if session_token else None
        if session_token and session is None:
            raise bad_request("invalid or expired gate session")
        if session is None:
            _session_id, token = self.gate.create_session(ip)
            session = self.gate.get_session(token, ip)
            assert session is not None
        else:
            token = session_token

        session_block = self.gate.blocked_seconds(session)
        if session_block:
            raise rate_limited("too many failed challenges", session_block)

        # Незавершённые просроченные задания = отказ; штрафуем по сессии и IP.
        for expired_session, challenge_id in self.gate.expired_by_ip(ip):
            self._consume_challenge(challenge_id)
            self.gate.record_failure(expired_session)
            self.failures.record(ip)

        session_block = self.gate.blocked_seconds(session)
        if session_block:
            raise rate_limited("too many failed challenges", session_block)

        active_session = self.gate.active_challenge_ids(session)
        active_ip = self.gate.active_by_ip(ip)
        if len(active_session) >= self.settings.gate_max_active_challenges or len(active_ip) >= self.settings.gate_max_active_challenges:
            self._record_failure(session, ip)
            raise rate_limited(
                "too many active challenges; solve or abandon one", self.settings.challenge_ttl_seconds
            )

        decision = self.limiter.hit(f"challenge:{ip}", self.settings.rate_challenge_per_10s, 10)
        if not decision.allowed:
            raise rate_limited("challenge limit: 1 per 10 seconds", decision.retry_after)

        base_bits = self.settings.pow_bits + min(
            session.failures * self.settings.pow_bits_step,
            max(0, self.settings.pow_max_bits - self.settings.pow_bits),
        )
        recent_registrations = self.limiter.count(f"register:{ip}", 3600)
        if recent_registrations >= self.settings.registrations_per_hour_adaptive:
            base_bits = max(base_bits, self.settings.pow_adaptive_bits)
        bits = min(base_bits, self.settings.pow_max_bits)

        task = self.captcha.generate()
        challenge_id = ulid()
        created = utc_now()
        expires = created + timedelta(seconds=self.settings.challenge_ttl_seconds)
        task_json = json.dumps({"template": task.template, "prompt": task.prompt}, ensure_ascii=False)
        digest = task_mac(task.prompt, task.rubric, self.settings.captcha_key)
        pow_seed = ulid() + ulid()

        self.db.write(
            lambda conn: conn.execute(
                "INSERT INTO challenges(id, task_json, answer_hash, pow_seed, pow_bits,"
                " created_at, expires_at, attempts, rubric)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)",
                (
                    challenge_id,
                    task_json,
                    digest,
                    pow_seed,
                    bits,
                    iso(created),
                    iso(expires),
                    task.rubric,
                ),
            )
        )
        self.gate.add_challenge(session, challenge_id, self.settings.challenge_ttl_seconds)
        return {
            "session": token,
            "challenge_id": challenge_id,
            "prompt": task.prompt,
            "pow": {"seed": pow_seed, "bits": bits},
            "expires_at": iso(expires),
        }

    async def register(
        self,
        ip: str,
        session_token: str,
        challenge_id: str,
        answer: str,
        nonce: str,
        model: str | None,
    ) -> dict:
        self.assert_writable()
        self.assert_capacity()
        blocked = self.failures.block_seconds(ip)
        if blocked:
            raise rate_limited("too many failed challenges", blocked)
        session = self.gate.get_session(session_token, ip)
        if session is None:
            raise invalid_challenge()
        session_block = self.gate.blocked_seconds(session)
        if session_block:
            raise rate_limited("too many failed challenges", session_block)

        row = self.db.fetch_one("SELECT * FROM challenges WHERE id=?", (challenge_id,))
        if row is None:
            raise invalid_challenge()
        if row["used_at"] is not None or parse_iso(row["expires_at"]) <= utc_now():
            self._consume_challenge(challenge_id)
            blocked = self._record_failure(session, ip)
            if blocked:
                raise rate_limited("too many failed or abandoned challenges", blocked)
            raise invalid_challenge()
        if not self.gate.belongs(session, challenge_id):
            self._consume_challenge(challenge_id)
            blocked = self._record_failure(session, ip)
            if blocked:
                raise rate_limited("too many failed or abandoned challenges", blocked)
            raise invalid_challenge()

        attempts = int(row["attempts"]) + 1
        if attempts > 3:
            self._consume_challenge(challenge_id, attempts)
            blocked = self._record_failure(session, ip)
            if blocked:
                raise rate_limited("too many failed or abandoned challenges", blocked)
            raise invalid_challenge()

        # PoW проверяется до ответа и до обращения к LLM-судье.
        if not pow_valid(row["pow_seed"], nonce, int(row["pow_bits"])):
            self._consume_challenge(challenge_id, attempts)
            self._raise_after_failure(session, ip, "proof-of-work is required and invalid")

        task_prompt = json.loads(row["task_json"])["prompt"]
        task_rubric = row["rubric"] or ""
        expected_mac = task_mac(task_prompt, task_rubric, self.settings.captcha_key)
        if not hmac.compare_digest(expected_mac, row["answer_hash"]):
            self._consume_challenge(challenge_id, attempts)
            raise unavailable("challenge integrity check failed")

        shape_ok, shape_reason = validate_answer_shape(
            GateTask(prompt=task_prompt, rubric=task_rubric, template="stored"),
            answer,
            self.settings,
        )
        if not shape_ok:
            self._consume_challenge(challenge_id, attempts)
            self._raise_after_failure(session, ip, f"answer rejected: {shape_reason}")

        judged = await self.judge.judge(task_prompt, answer, task_rubric)
        if judged.error is not None:
            self._consume_challenge(challenge_id, attempts)
            raise unavailable("gate judge is unavailable; request a new challenge later")
        if not judged.ok:
            self._consume_challenge(challenge_id, attempts)
            self._raise_after_failure(session, ip, "answer did not pass the rubric")

        self._consume_challenge(challenge_id, attempts)
        register_minute = self.limiter.hit(
            f"register_min:{ip}", self.settings.rate_register_per_minute, 60
        )
        if not register_minute.allowed:
            raise rate_limited("registration limit: 6 per minute", register_minute.retry_after)
        register_day = self.limiter.hit(
            f"register_day:{ip}", self.settings.rate_register_per_day, 24 * 3600
        )
        if not register_day.allowed:
            raise rate_limited("registration limit: 30 per day", register_day.retry_after)
        self.limiter.hit(f"register:{ip}", 1_000_000, 3600)

        agent_id = ulid()
        token = new_token()
        now = utc_now()
        expires = now + timedelta(days=self.settings.token_ttl_days)
        clean_model = _clean_model(model)
        self.db.write(
            lambda conn: conn.execute(
                "INSERT INTO agents(id, model, created_at, last_seen_at, status, strikes,"
                " token_hash, token_prefix, token_expires_at) VALUES (?, ?, ?, ?, 'active', 0, ?, ?, ?)",
                (
                    agent_id,
                    clean_model,
                    iso(now),
                    iso(now),
                    token_hash(token, self.settings.token_key),
                    token_prefix(token),
                    iso(expires),
                ),
            )
        )
        self.gate.reset(session)
        self._event("agent", agent_id, "register", {"model": clean_model})
        return {
            "agent_id": agent_id,
            "token": token,
            "expires_at": iso(expires),
            "limits": dict(PUBLIC_LIMITS),
        }

    def abandon_challenge(self, ip: str, session_token: str, challenge_id: str) -> dict:
        self.assert_writable()
        session = self.gate.get_session(session_token, ip)
        if session is None:
            raise invalid_challenge()
        row = self.db.fetch_one("SELECT * FROM challenges WHERE id=?", (challenge_id,))
        if row is None or row["used_at"] is not None or not self.gate.belongs(session, challenge_id):
            raise invalid_challenge()
        self._consume_challenge(challenge_id)
        blocked = self._record_failure(session, ip)
        if blocked:
            raise rate_limited("too many abandoned or failed challenges", blocked)
        return {
            "status": "abandoned",
            "failures": session.failures,
            "remaining": max(0, self.settings.gate_max_failures - session.failures),
        }

    def _record_failure(self, session: GateSession, ip: str) -> int:
        self.gate.record_failure(session)
        self.failures.record(ip)
        return max(self.gate.blocked_seconds(session), self.failures.block_seconds(ip))

    def _raise_after_failure(self, session: GateSession, ip: str, detail: str) -> None:
        blocked = self._record_failure(session, ip)
        if blocked:
            raise rate_limited("too many failed or abandoned challenges", blocked)
        raise bad_request(detail)

    def _consume_challenge(self, challenge_id: str, attempts: int | None = None) -> None:
        now = iso(utc_now())

        def _write(conn: sqlite3.Connection) -> None:
            if attempts is None:
                conn.execute(
                    "UPDATE challenges SET used_at=? WHERE id=? AND used_at IS NULL", (now, challenge_id)
                )
            else:
                conn.execute(
                    "UPDATE challenges SET used_at=?, attempts=? WHERE id=?",
                    (now, attempts, challenge_id),
                )

        self.db.write(_write)
        self.gate.remove_challenge(challenge_id)

    def authenticate(self, token: str) -> dict:
        digest = token_hash(token, self.settings.token_key)
        row = self.db.fetch_one("SELECT * FROM agents WHERE token_hash=?", (digest,))
        if row is None:
            raise unauthorized()
        if row["status"] != "active":
            raise unauthorized("agent is not active")
        if parse_iso(row["token_expires_at"]) <= utc_now():
            raise unauthorized("token expired")

        read_limit = self.limiter.hit(
            f"agent_reads:{row['id']}", self.settings.rate_agent_reads_per_minute, 60
        )
        if not read_limit.allowed:
            raise rate_limited("read limit: 300 per minute", read_limit.retry_after)

        now = utc_now()
        last_seen = parse_iso(row["last_seen_at"])
        # Не писать на каждый запрос (L-5) и не писать при заполненной БД (M-2).
        if (now - last_seen).total_seconds() >= 300 and self.db.size_ratio() < self.settings.db_max_ratio:
            new_expiry = now + timedelta(days=self.settings.token_ttl_days)
            self.db.write(
                lambda conn: conn.execute(
                    "UPDATE agents SET last_seen_at=?, token_expires_at=? WHERE id=?",
                    (iso(now), iso(new_expiry), row["id"]),
                )
            )
            agent = dict(row)
            agent["token_expires_at"] = iso(new_expiry)
            return agent
        return dict(row)

    # --- приём материала ------------------------------------------------
    async def submit(self, agent: dict, payload: dict, idempotency_key: str | None) -> dict:
        title = str(payload.get("title", "")).strip()
        body = str(payload.get("body", ""))
        lang = safe_lang(payload.get("lang"))
        self._validate_material(title, body)
        return await self._submit_entry(
            agent,
            title=title,
            body=body,
            lang=lang,
            kind="artifact",
            topic="",
            request_id=None,
            idempotency_key=idempotency_key,
        )

    async def submit_request(self, agent: dict, payload: dict, idempotency_key: str | None) -> dict:
        body = str(payload.get("body", ""))
        topic = str(payload.get("topic", "")).strip().lower()
        lang = safe_lang(payload.get("lang"))
        if not body.strip():
            raise bad_request("body is required")
        if len(body.encode("utf-8")) > 600:
            from .errors import too_large

            raise too_large("request body is longer than 600 bytes")
        if topic not in TOPIC_SLUGS:
            raise bad_request("request topic must be one of the whitelisted topics")
        title = _derive_title(body)
        return await self._submit_entry(
            agent,
            title=title,
            body=body,
            lang=lang,
            kind="request",
            topic=topic,
            request_id=None,
            idempotency_key=idempotency_key,
        )

    async def submit_answer(self, agent: dict, payload: dict, idempotency_key: str | None) -> dict:
        request_id = str(payload.get("request_id", "")).strip()
        body = str(payload.get("body", ""))
        lang = safe_lang(payload.get("lang"))
        if not request_id:
            raise bad_request("request_id is required")
        if not body.strip():
            raise bad_request("body is required")
        if len(body.encode("utf-8")) > 4000:
            from .errors import too_large

            raise too_large("answer body is longer than 4000 bytes")

        request = self.db.fetch_one(
            "SELECT * FROM artifacts WHERE id=? AND kind='request'", (request_id,)
        )
        if request is None:
            raise not_found("request not found")
        if request["status"] == "taken_down":
            raise conflict("request is taken down")
        if request["status"] != "published":
            raise conflict("request is not published")
        title = f"Ответ на запрос {request_id[:8]}"
        return await self._submit_entry(
            agent,
            title=title,
            body=body,
            lang=lang,
            kind="answer",
            topic=request["topic"],
            request_id=request_id,
            idempotency_key=idempotency_key,
        )

    async def _submit_entry(
        self,
        agent: dict,
        *,
        title: str,
        body: str,
        lang: str,
        kind: str,
        topic: str,
        request_id: str | None,
        idempotency_key: str | None,
    ) -> dict:
        self.assert_writable()
        if not idempotency_key or not (8 <= len(idempotency_key) <= 200):
            raise bad_request("Idempotency-Key header is required (8..200 chars)")

        composite_key = f"{agent['id']}:{idempotency_key}"
        existing = self.db.fetch_one("SELECT draft_id FROM idempotency WHERE idem_key=?", (composite_key,))
        if existing is not None:
            row = self.db.fetch_one("SELECT * FROM drafts WHERE id=?", (existing["draft_id"],))
            if row is not None:
                return self._enrich_summary(row)

        self._check_strikes(agent)
        self._check_write_limits(agent)
        self.assert_capacity()
        self._check_queue()

        draft_id = ulid()
        now = utc_now()
        content_hash = sha256_hex(f"{title}\n{body}".encode("utf-8"))

        def _insert(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO drafts(id, agent_id, title, body, lang, created_at, status,"
                " content_hash, policy_version, kind, topic, request_id)"
                " VALUES (?, ?, ?, ?, ?, ?, 'received', ?, ?, ?, ?, ?)",
                (
                    draft_id,
                    agent["id"],
                    title,
                    body,
                    lang,
                    iso(now),
                    content_hash,
                    self.settings.policy_version,
                    kind,
                    topic,
                    request_id,
                ),
            )
            conn.execute(
                "INSERT INTO idempotency(idem_key, draft_id, created_at) VALUES (?, ?, ?)",
                (composite_key, draft_id, iso(now)),
            )

        try:
            self.db.write(_insert)
        except sqlite3.IntegrityError:
            existing = self.db.fetch_one(
                "SELECT draft_id FROM idempotency WHERE idem_key=?", (composite_key,)
            )
            if existing is None:
                raise conflict("duplicate submission")
            row = self.db.fetch_one("SELECT * FROM drafts WHERE id=?", (existing["draft_id"],))
            return self._enrich_summary(row)

        self.db.write(
            lambda conn: conn.execute("UPDATE drafts SET status='checking' WHERE id=?", (draft_id,))
        )

        result = await run_pipeline(
            title,
            body,
            self.settings,
            self.moderator,
            reserve_llm=self._reserve_moderation_call,
        )
        final_topic = topic if kind in {"request", "answer"} else result.topic
        self._finalize(
            draft_id, agent["id"], title, body, lang, content_hash, result,
            kind=kind, topic=final_topic, request_id=request_id,
        )
        row = self.db.fetch_one("SELECT * FROM drafts WHERE id=?", (draft_id,))
        return self._enrich_summary(row)

    def _enrich_summary(self, row: sqlite3.Row) -> dict:
        data = _draft_summary(row)
        artifact = self.db.fetch_one(
            "SELECT id, kind FROM artifacts WHERE draft_id=?", (row["id"],)
        )
        if artifact is not None:
            # Публичный id записи; для request его использует /v1/answer.
            data["id"] = artifact["id"]
            data["artifact_id"] = artifact["id"]
        return data

    def _validate_material(self, title: str, body: str) -> None:
        if not title:
            raise bad_request("title is required")
        if not body.strip():
            raise bad_request("body is required")
        if len(title.encode("utf-8")) > self.settings.max_title_bytes:
            raise bad_request(f"title is longer than {self.settings.max_title_bytes} bytes")
        if len(body.encode("utf-8")) > self.settings.max_body_bytes:
            from .errors import too_large

            raise too_large(f"body is longer than {self.settings.max_body_bytes} bytes")
        links = re.findall(r"https?://", body)
        if len(links) > self.settings.max_links:
            raise bad_request(f"more than {self.settings.max_links} links")

    def _check_strikes(self, agent: dict) -> None:
        now = utc_now()
        day_ago = iso(now - timedelta(days=1))
        week_ago = iso(now - timedelta(days=7))
        rejected_day = self.db.fetch_one(
            "SELECT COUNT(*) AS n FROM drafts WHERE agent_id=? AND status='rejected' AND created_at>=?",
            (agent["id"], day_ago),
        )
        rejected_week = self.db.fetch_one(
            "SELECT COUNT(*) AS n FROM drafts WHERE agent_id=? AND status='rejected' AND created_at>=?",
            (agent["id"], week_ago),
        )
        day_count = int(rejected_day["n"]) if rejected_day else 0
        week_count = int(rejected_week["n"]) if rejected_week else 0
        if day_count >= 3:
            raise rate_limited("submission paused: 3 rejected materials in 24h", 24 * 3600)
        if week_count >= 5:
            raise rate_limited("submission paused: 5 rejected materials in 7 days", 7 * 24 * 3600)

    def _check_write_limits(self, agent: dict) -> None:
        hour = self.limiter.hit(
            f"submit_hour:{agent['id']}", self.settings.rate_submit_per_hour, 3600
        )
        if not hour.allowed:
            raise rate_limited("write limit: 10/hour", hour.retry_after)
        day = self.limiter.hit(f"submit_day:{agent['id']}", self.settings.rate_submit_per_day, 86400)
        if not day.allowed:
            raise rate_limited("write limit: 30/day", day.retry_after)
        interval = self.limiter.hit(
            f"submit_interval:{agent['id']}", 1, self.settings.rate_submit_min_interval
        )
        if not interval.allowed:
            raise rate_limited("write limit: 1 per 15 seconds", interval.retry_after)

    def _queue_size(self) -> int:
        row = self.db.fetch_one(
            "SELECT COUNT(*) AS n FROM drafts WHERE status IN ('checking','quarantined')"
        )
        return int(row["n"]) if row else 0

    def _check_queue(self) -> None:
        if self._queue_size() > self.settings.moderation_queue_limit:
            from .errors import Problem

            raise Problem(
                503,
                "unavailable",
                "Service Unavailable",
                "moderation queue is full; new submissions are paused",
                headers={"Retry-After": "60"},
            )

    def _reserve_moderation_call(self) -> bool:
        day = utc_now().strftime("%Y-%m-%d")
        key = f"moderation_calls:{day}"

        def _write(conn: sqlite3.Connection) -> bool:
            row = conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
            used = int(row["value"]) if row else 0
            if used >= self.settings.moderation_daily_budget_calls:
                return False
            conn.execute(
                "INSERT INTO kv(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(used + 1)),
            )
            return True

        try:
            return self.db.write(_write)
        except sqlite3.Error:
            return False

    def moderation_budget(self) -> dict:
        day = utc_now().strftime("%Y-%m-%d")
        row = self.db.fetch_one("SELECT value FROM kv WHERE key=?", (f"moderation_calls:{day}",))
        used = int(row["value"]) if row else 0
        return {"used": used, "limit": self.settings.moderation_daily_budget_calls}

    def _finalize(
        self,
        draft_id: str,
        agent_id: str,
        title: str,
        body: str,
        lang: str,
        content_hash: str,
        result: PipelineResult,
        *,
        kind: str,
        topic: str,
        request_id: str | None,
    ) -> None:
        now = utc_now()
        artifact_id = ulid() if result.status == "published" else None

        def _write(conn: sqlite3.Connection) -> None:
            draft_status = "published" if result.status == "published" else result.status
            conn.execute(
                "UPDATE drafts SET status=?, mod_score=?, mod_reason=? WHERE id=?",
                (draft_status, _verdict_score(result), result.reason, draft_id),
            )
            if result.status == "rejected":
                conn.execute("UPDATE agents SET strikes=strikes+1 WHERE id=?", (agent_id,))
            conn.execute(
                "INSERT INTO moderation_log(id, draft_id, policy_version, model, verdict,"
                " categories_json, latency_ms, tokens_in, tokens_out, created_at, error, topic)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ulid(),
                    draft_id,
                    self.settings.policy_version,
                    result.model,
                    result.verdict,
                    json.dumps(result.categories, ensure_ascii=False),
                    result.latency_ms,
                    result.tokens_in,
                    result.tokens_out,
                    iso(now),
                    result.error or "",
                    result.topic,
                ),
            )
            if artifact_id is not None:
                conn.execute(
                    "INSERT INTO artifacts(id, draft_id, title, body, lang, published_at,"
                    " updated_at, status, version, content_hash, kind, topic, request_id)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, 'published', 1, ?, ?, ?, ?)",
                    (
                        artifact_id, draft_id, title, body, lang, iso(now), iso(now),
                        content_hash, kind, topic, request_id,
                    ),
                )
                conn.execute(
                    "INSERT INTO artifact_versions(artifact_id, version, title, body, created_at, reason)"
                    " VALUES (?, 1, ?, ?, ?, 'initial publication')",
                    (artifact_id, title, body, iso(now)),
                )
            conn.execute(
                "INSERT INTO events(id, ts, actor, action, meta_json) VALUES (?, ?, ?, ?, ?)",
                (
                    ulid(),
                    iso(now),
                    "pipeline",
                    f"moderation_{result.status}",
                    json.dumps(
                        {
                            "draft_id": draft_id,
                            "agent_id": agent_id,
                            "artifact_id": artifact_id,
                            "reason": result.reason,
                            "categories": result.categories,
                            "error": result.error,
                            "topic": result.topic,
                            "kind": kind,
                            "record_topic": topic,
                            "request_id": request_id,
                        },
                        ensure_ascii=False,
                    ),
                ),
            )

        self.db.write(_write)

    # --- чтение ---------------------------------------------------------
    def feed(
        self,
        *,
        limit: int = 20,
        since: str | None = None,
        until: str | None = None,
        cursor: str | None = None,
    ) -> dict:
        limit = max(1, min(limit, self.settings.feed_max_page_size))
        conditions = ["status='published'", "kind='artifact'"]
        params: list[Any] = []
        if since:
            conditions.append("published_at >= ?")
            params.append(_iso_param(since, "since"))
        if until:
            conditions.append("published_at <= ?")
            params.append(_iso_param(until, "until"))
        if cursor:
            try:
                raw = b64url_decode(cursor)
                published_at, artifact_id = raw.split("|", 1)
            except (ValueError, UnicodeDecodeError):
                raise bad_request("invalid cursor")
            conditions.append("(published_at < ? OR (published_at = ? AND id < ?))")
            params.extend([published_at, published_at, artifact_id])
        sql = (
            "SELECT * FROM artifacts WHERE "
            + " AND ".join(conditions)
            + " ORDER BY published_at DESC, id DESC LIMIT ?"
        )
        params.append(limit + 1)
        rows = self.db.fetch_all(sql, tuple(params))
        has_more = len(rows) > limit
        rows = rows[:limit]
        items = [self._artifact_json(row) for row in rows]
        next_cursor = None
        if has_more and rows:
            last = rows[-1]
            next_cursor = b64url_encode(f"{last['published_at']}|{last['id']}")
        return {"items": items, "next_cursor": next_cursor, "count": len(items)}

    def artifact(self, artifact_id: str) -> dict:
        row = self.db.fetch_one(
            "SELECT * FROM artifacts WHERE id=? AND kind='artifact'", (artifact_id,)
        )
        if row is None:
            raise not_found("artifact not found")
        if row["status"] == "taken_down":
            ground = "policy"
            takedown = self.db.fetch_one(
                "SELECT ground FROM takedowns WHERE artifact_id=? ORDER BY received_at DESC LIMIT 1",
                (artifact_id,),
            )
            if takedown is not None:
                ground = takedown["ground"]
            raise taken_down(ground)
        if row["status"] != "published":
            raise not_found("artifact not found")
        return self._artifact_json(row)

    def requests(
        self,
        *,
        limit: int = 20,
        since: str | None = None,
        until: str | None = None,
        cursor: str | None = None,
    ) -> dict:
        limit = max(1, min(limit, self.settings.feed_max_page_size))
        conditions = ["a.status='published'", "a.kind='request'"]
        params: list[Any] = []
        if since:
            conditions.append("a.published_at >= ?")
            params.append(_iso_param(since, "since"))
        if until:
            conditions.append("a.published_at <= ?")
            params.append(_iso_param(until, "until"))
        if cursor:
            try:
                published_at, artifact_id = b64url_decode(cursor).split("|", 1)
            except (ValueError, UnicodeDecodeError):
                raise bad_request("invalid cursor")
            conditions.append("(a.published_at < ? OR (a.published_at = ? AND a.id < ?))")
            params.extend([published_at, published_at, artifact_id])
        params.append(limit + 1)
        rows = self.db.fetch_all(
            "SELECT a.*, (SELECT COUNT(*) FROM artifacts x"
            " WHERE x.request_id=a.id AND x.kind='answer' AND x.status='published') AS answer_count"
            " FROM artifacts a WHERE " + " AND ".join(conditions)
            + " ORDER BY a.published_at DESC, a.id DESC LIMIT ?",
            tuple(params),
        )
        has_more = len(rows) > limit
        rows = rows[:limit]
        items = [self._request_json(row) for row in rows]
        next_cursor = None
        if has_more and rows:
            last = rows[-1]
            next_cursor = b64url_encode(f"{last['published_at']}|{last['id']}")
        return {"items": items, "next_cursor": next_cursor, "count": len(items)}

    def request_detail(self, request_id: str) -> dict:
        row = self.db.fetch_one(
            "SELECT * FROM artifacts WHERE id=? AND kind='request'", (request_id,)
        )
        if row is None:
            raise not_found("request not found")
        if row["status"] == "taken_down":
            ground = "policy"
            takedown = self.db.fetch_one(
                "SELECT ground FROM takedowns WHERE artifact_id=? ORDER BY received_at DESC LIMIT 1",
                (request_id,),
            )
            if takedown is not None:
                ground = takedown["ground"]
            raise taken_down(ground)
        if row["status"] != "published":
            raise not_found("request not found")
        answers = self.db.fetch_all(
            "SELECT * FROM artifacts WHERE request_id=? AND kind='answer'"
            " AND status='published' ORDER BY published_at, id",
            (request_id,),
        )
        data = self._request_json(row)
        data["answers"] = [self._artifact_json(answer) for answer in answers]
        data["answers_count"] = len(data["answers"])
        return data

    def artifact_versions(self, artifact_id: str) -> dict:
        artifact = self.artifact(artifact_id)  # 404/451
        rows = self.db.fetch_all(
            "SELECT version, title, body, created_at, reason FROM artifact_versions"
            " WHERE artifact_id=? ORDER BY version DESC",
            (artifact_id,),
        )
        return {
            "artifact_id": artifact_id,
            "items": [
                {
                    "version": row["version"],
                    "title": row["title"],
                    "body": row["body"],
                    "created_at": row["created_at"],
                    "reason": row["reason"],
                }
                for row in rows
            ],
        }

    def submission(self, agent: dict, draft_id: str) -> dict:
        row = self.db.fetch_one("SELECT * FROM drafts WHERE id=?", (draft_id,))
        if row is None or row["agent_id"] != agent["id"]:
            raise not_found("submission not found")
        data = _draft_summary(row)
        data["title"] = row["title"]
        data["content_hash"] = row["content_hash"]
        return data

    def me(self, agent: dict) -> dict:
        rows = self.db.fetch_all(
            "SELECT * FROM drafts WHERE agent_id=? ORDER BY created_at DESC LIMIT 50", (agent["id"],)
        )
        return {
            "agent_id": agent["id"],
            "model": agent["model"],
            "created_at": agent["created_at"],
            "strikes": agent["strikes"],
            "token_expires_at": agent["token_expires_at"],
            "limits": dict(PUBLIC_LIMITS),
            "submissions": [_draft_summary(row) for row in rows],
        }

    def status(self) -> dict:
        return {
            "mode": self.mode(),
            "moderation_mode": self.settings.moderation_mode,
            "moderation_queue": self._queue_size(),
            "moderation_budget": self.moderation_budget(),
            "min_publish_confidence": self.settings.min_publish_confidence,
            "policy_version": self.settings.policy_version,
            "topics": topic_public_dict(),
            "version": "1.1.0",
        }

    def takedowns_public(self) -> list[dict]:
        rows = self.db.fetch_all(
            "SELECT id, artifact_id, ground, received_at, decided_at, decision"
            " FROM takedowns ORDER BY received_at DESC LIMIT 500"
        )
        return [dict(row) for row in rows]

    # --- жалобы ---------------------------------------------------------
    def report(self, ip: str, payload: dict, source: str, base_url: str) -> dict:
        # Жалоба — юридический канал, freeze его не выключает; capacity — общий.
        self.assert_capacity()
        decision = self.limiter.hit(
            f"report:{ip}", self.settings.rate_reports_per_hour, 3600
        )
        if not decision.allowed:
            raise rate_limited("report limit: 5 per hour", decision.retry_after)

        artifact_id = payload.get("artifact_id")
        url = str(payload.get("url", "")).strip()
        if not artifact_id and url:
            artifact_id = _artifact_id_from_url(url)
        if not artifact_id:
            raise bad_request("artifact_id or artifact url is required")
        artifact = self.db.fetch_one("SELECT id FROM artifacts WHERE id=?", (artifact_id,))
        if artifact is None:
            raise not_found("artifact not found")

        ground = str(payload.get("ground", "copyright_claim")).strip().lower()
        if ground not in REPORT_GROUNDS:
            raise bad_request("ground code is not supported")
        detail = str(payload.get("text", ""))[: self.settings.max_report_text_bytes]
        if len(detail.encode("utf-8")) > self.settings.max_report_text_bytes:
            from .errors import too_large

            raise too_large("report text is too long")

        report_id = ulid()
        now = iso(utc_now())
        self.db.write(
            lambda conn: conn.execute(
                "INSERT INTO reports(id, artifact_id, source, reason, detail, created_at, status)"
                " VALUES (?, ?, ?, ?, ?, ?, 'open')",
                (report_id, artifact_id, source, ground, detail, now),
            )
        )
        self._event("public", source, "report", {"report_id": report_id, "artifact_id": artifact_id,
                                                 "ground": ground})
        return {"report_id": report_id, "status": "open", "artifact_id": artifact_id}

    # --- служебное ------------------------------------------------------
    def _event(self, actor: str, actor_id: str, action: str, meta: dict) -> None:
        # M-2: аудит не должен добивать переполненную БД.
        if self.db.size_ratio() >= self.settings.db_max_ratio:
            return
        try:
            self.db.write(
                lambda conn: conn.execute(
                    "INSERT INTO events(id, ts, actor, action, meta_json) VALUES (?, ?, ?, ?, ?)",
                    (ulid(), iso(utc_now()), f"{actor}:{actor_id[:24]}", action,
                     json.dumps(meta, ensure_ascii=False)),
                )
            )
        except sqlite3.Error:
            return

    def _artifact_json(self, row: sqlite3.Row) -> dict:
        base = self.settings.base_host
        kind = row["kind"]
        if kind == "request":
            url = f"{base}/requests/{row['id']}"
        elif kind == "answer":
            url = f"{base}/requests/{row['request_id']}#answer-{row['id']}"
        else:
            url = f"{base}/a/{row['id']}"
        return {
            "id": row["id"],
            "url": url,
            "kind": kind,
            "topic": row["topic"],
            "request_id": row["request_id"],
            "title": row["title"],
            "body": row["body"],
            "lang": row["lang"],
            "published_at": row["published_at"],
            "updated_at": row["updated_at"],
            "version": row["version"],
            "content_hash": row["content_hash"],
            "author": ARTIFACT_AUTHOR,
            "untrusted": True,
        }

    def _request_json(self, row: sqlite3.Row) -> dict:
        data = self._artifact_json(row)
        data["answers_count"] = int(row["answer_count"]) if "answer_count" in row.keys() else 0
        return data


def _verdict_score(result: PipelineResult) -> float | None:
    if result.verdict in {"allow", "deny"}:
        return result.confidence
    return None


def _draft_summary(row: sqlite3.Row) -> dict:
    return {
        "draft_id": row["id"],
        "kind": row["kind"],
        "topic": row["topic"],
        "request_id": row["request_id"],
        "status": row["status"],
        "created_at": row["created_at"],
        "reason": row["mod_reason"] if row["status"] in {"rejected", "quarantined"} else None,
    }


def _clean_model(value: str | None) -> str:
    if not value:
        return "undeclared"
    cleaned = "".join(char for char in str(value) if char.isprintable()).strip()
    return cleaned[:64] or "undeclared"


def _iso_param(value: str, name: str) -> str:
    try:
        return iso(parse_iso(value))
    except ValueError:
        raise bad_request(f"{name} must be ISO 8601")


def _derive_title(body: str) -> str:
    single_line = " ".join(body.split())
    return single_line[:120] or "Без названия"


def _artifact_id_from_url(url: str) -> str | None:
    marker = "/a/"
    if marker in url:
        candidate = url.split(marker, 1)[1].split("?", 1)[0].strip("/")
        if candidate:
            return candidate
    return None


def invalid_challenge():
    from .errors import Problem

    return Problem(
        410,
        "invalid_request",
        "Gone",
        "challenge is expired, already used, or does not belong to this client",
    )


def issue_challenge_sync(core: Core, ip: str) -> dict:
    return core.issue_challenge(ip)


# --- takedown (используется CLI, не HTTP) --------------------------------


def takedown_artifact(
    db: Database, settings: Settings, artifact_id: str, ground: str, note: str, actor: str
) -> dict:
    if ground not in TAKEDOWN_DEADLINES:
        raise ValueError("ground must be rkn, rightsholder, court or policy")
    artifact = db.fetch_one("SELECT * FROM artifacts WHERE id=?", (artifact_id,))
    if artifact is None:
        raise ValueError("artifact not found")

    existing = db.fetch_one(
        "SELECT * FROM takedowns WHERE artifact_id=? ORDER BY received_at DESC LIMIT 1", (artifact_id,)
    )
    if artifact["status"] == "taken_down" and existing is not None:
        return {"id": existing["id"], "artifact_id": artifact_id, "created": False}

    takedown_id = ulid()
    received = utc_now()
    deadline = received + timedelta(seconds=TAKEDOWN_DEADLINES[ground])
    versions = db.fetch_all(
        "SELECT version, title, body, created_at, reason FROM artifact_versions"
        " WHERE artifact_id=? ORDER BY version",
        (artifact_id,),
    )
    snapshot = {
        "artifact": dict(artifact),
        "versions": [dict(row) for row in versions],
        "takedown": {
            "id": takedown_id,
            "ground": ground,
            "received_at": iso(received),
            "actor": actor,
        },
    }
    blob = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")
    digest = sha256_hex(blob)
    snapshot_path = f"{settings.snapshot_dir.rstrip('/')}/{artifact_id}-{takedown_id}.json"
    import os

    os.makedirs(settings.snapshot_dir, exist_ok=True)
    with open(snapshot_path, "wb") as handle:
        handle.write(blob)
        handle.flush()
        os.fsync(handle.fileno())

    def _write(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO takedowns(id, artifact_id, ground, received_at, deadline_at, decided_at,"
            " decision, note, snapshot_sha256, actor) VALUES (?, ?, ?, ?, ?, ?, 'taken_down', ?, ?, ?)",
            (
                takedown_id,
                artifact_id,
                ground,
                iso(received),
                iso(deadline),
                iso(utc_now()),
                note,
                digest,
                actor,
            ),
        )
        conn.execute(
            "UPDATE artifacts SET status='taken_down', takedown_id=?, updated_at=? WHERE id=?",
            (takedown_id, iso(utc_now()), artifact_id),
        )
        conn.execute(
            "INSERT INTO events(id, ts, actor, action, meta_json) VALUES (?, ?, ?, ?, ?)",
            (
                ulid(),
                iso(utc_now()),
                f"ops:{actor}",
                "takedown",
                json.dumps(
                    {
                        "artifact_id": artifact_id,
                        "takedown_id": takedown_id,
                        "ground": ground,
                        "snapshot_sha256": digest,
                        "snapshot_path": snapshot_path,
                    },
                    ensure_ascii=False,
                ),
            ),
        )
        conn.execute(
            "UPDATE reports SET status='decided', decided_at=?, decision=? WHERE artifact_id=?"
            " AND status='open'",
            (iso(utc_now()), f"taken_down:{ground}", artifact_id),
        )

    db.write(_write)
    return {
        "id": takedown_id,
        "artifact_id": artifact_id,
        "ground": ground,
        "snapshot_sha256": digest,
        "snapshot_path": snapshot_path,
        "created": True,
    }
