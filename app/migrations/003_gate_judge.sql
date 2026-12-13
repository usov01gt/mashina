-- H-1: генеративные задания проверяются судьёй; храним рубрику.
ALTER TABLE challenges ADD COLUMN rubric TEXT NOT NULL DEFAULT '';

-- Белый список тем: сохраняем классификацию в журнале решений.
ALTER TABLE moderation_log ADD COLUMN topic TEXT NOT NULL DEFAULT '';
