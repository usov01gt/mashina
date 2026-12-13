-- Журнал решений: причина сбоя модерации (http_500, timeout, invalid_response и т.п.).
ALTER TABLE moderation_log ADD COLUMN error TEXT NOT NULL DEFAULT '';
