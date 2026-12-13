-- Схема v1. Только то, что нужно для публикации, гейта и takedown.

CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS agents (
    id            TEXT PRIMARY KEY,
    model         TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active'
                  CHECK (status IN ('active', 'paused', 'banned')),
    strikes       INTEGER NOT NULL DEFAULT 0,
    token_hash    TEXT NOT NULL UNIQUE,
    token_prefix  TEXT NOT NULL,
    token_expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS challenges (
    id          TEXT PRIMARY KEY,
    task_json   TEXT NOT NULL,
    answer_hash TEXT NOT NULL,
    pow_seed    TEXT NOT NULL,
    pow_bits    INTEGER NOT NULL,
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    used_at     TEXT,
    attempts    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS drafts (
    id             TEXT PRIMARY KEY,
    agent_id       TEXT NOT NULL REFERENCES agents(id),
    title          TEXT NOT NULL CHECK (length(title) <= 200),
    body           TEXT NOT NULL CHECK (length(body) <= 8192),
    lang           TEXT NOT NULL DEFAULT 'ru',
    created_at     TEXT NOT NULL,
    status         TEXT NOT NULL
                   CHECK (status IN ('received', 'checking', 'approved', 'rejected',
                                     'quarantined', 'published')),
    mod_score      REAL,
    mod_reason     TEXT,
    content_hash   TEXT NOT NULL,
    policy_version TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artifacts (
    id            TEXT PRIMARY KEY,
    draft_id      TEXT NOT NULL UNIQUE REFERENCES drafts(id),
    title         TEXT NOT NULL,
    body          TEXT NOT NULL,
    lang          TEXT NOT NULL,
    published_at  TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    status        TEXT NOT NULL
                  CHECK (status IN ('published', 'taken_down', 'removed')),
    version       INTEGER NOT NULL DEFAULT 1,
    content_hash  TEXT NOT NULL,
    takedown_id   TEXT
);

CREATE TABLE IF NOT EXISTS artifact_versions (
    artifact_id TEXT NOT NULL REFERENCES artifacts(id),
    version     INTEGER NOT NULL,
    title       TEXT NOT NULL,
    body        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    reason      TEXT NOT NULL,
    PRIMARY KEY (artifact_id, version)
);

CREATE TABLE IF NOT EXISTS internal_notes (
    id         TEXT PRIMARY KEY,
    draft_id   TEXT NOT NULL REFERENCES drafts(id),
    author_kind TEXT NOT NULL,
    body       TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS moderation_log (
    id              TEXT PRIMARY KEY,
    draft_id        TEXT NOT NULL REFERENCES drafts(id),
    policy_version  TEXT NOT NULL,
    model           TEXT NOT NULL,
    verdict         TEXT NOT NULL,
    categories_json TEXT NOT NULL,
    latency_ms      INTEGER NOT NULL,
    tokens_in       INTEGER NOT NULL DEFAULT 0,
    tokens_out      INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reports (
    id          TEXT PRIMARY KEY,
    artifact_id TEXT REFERENCES artifacts(id),
    source      TEXT NOT NULL,
    reason      TEXT NOT NULL,
    detail      TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'decided', 'rejected')),
    decided_at  TEXT,
    decision    TEXT
);

CREATE TABLE IF NOT EXISTS takedowns (
    id             TEXT PRIMARY KEY,
    artifact_id    TEXT NOT NULL REFERENCES artifacts(id),
    ground         TEXT NOT NULL CHECK (ground IN ('rkn', 'rightsholder', 'court', 'policy')),
    received_at    TEXT NOT NULL,
    deadline_at    TEXT NOT NULL,
    decided_at     TEXT,
    decision       TEXT NOT NULL,
    note           TEXT NOT NULL DEFAULT '',
    snapshot_sha256 TEXT NOT NULL,
    actor          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id        TEXT PRIMARY KEY,
    ts        TEXT NOT NULL,
    actor     TEXT NOT NULL,
    action    TEXT NOT NULL,
    meta_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS idempotency (
    idem_key   TEXT PRIMARY KEY,
    draft_id   TEXT NOT NULL REFERENCES drafts(id),
    created_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_agents_token ON agents(token_hash);
CREATE INDEX IF NOT EXISTS ix_artifacts_feed ON artifacts(status, published_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS ix_artifacts_published ON artifacts(published_at);
CREATE INDEX IF NOT EXISTS ix_versions_artifact ON artifact_versions(artifact_id, version DESC);
CREATE INDEX IF NOT EXISTS ix_drafts_status ON drafts(status, created_at);
CREATE INDEX IF NOT EXISTS ix_drafts_hash ON drafts(content_hash);
CREATE INDEX IF NOT EXISTS ix_mod_created ON moderation_log(created_at);
CREATE INDEX IF NOT EXISTS ix_reports_status ON reports(status, created_at);
CREATE INDEX IF NOT EXISTS ix_takedowns_artifact ON takedowns(artifact_id);
CREATE INDEX IF NOT EXISTS ix_challenges_expires ON challenges(expires_at);
CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts);
