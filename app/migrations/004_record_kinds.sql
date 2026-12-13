-- v1.1: три типа записей: artifact, request, answer.
ALTER TABLE drafts ADD COLUMN kind TEXT NOT NULL DEFAULT 'artifact';
ALTER TABLE drafts ADD COLUMN topic TEXT NOT NULL DEFAULT '';
ALTER TABLE drafts ADD COLUMN request_id TEXT;

ALTER TABLE artifacts ADD COLUMN kind TEXT NOT NULL DEFAULT 'artifact';
ALTER TABLE artifacts ADD COLUMN topic TEXT NOT NULL DEFAULT '';
ALTER TABLE artifacts ADD COLUMN request_id TEXT;

CREATE INDEX IF NOT EXISTS ix_artifacts_kind_feed
    ON artifacts(kind, status, published_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS ix_artifacts_topic
    ON artifacts(topic, status, published_at DESC);
CREATE INDEX IF NOT EXISTS ix_artifacts_request
    ON artifacts(request_id, status, published_at DESC);
