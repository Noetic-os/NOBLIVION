-- SPDX-License-Identifier: AGPL-3.0-or-later
-- Schema version 9 (NOBLIVION-296): the lessons of the new miner. A revision holds
-- when a lesson applies, why it matters and the questions that it answers, and the
-- miner and the job that made the change. An older revision has no such values.
ALTER TABLE learning_revisions ADD COLUMN applies_when TEXT;
ALTER TABLE learning_revisions ADD COLUMN why TEXT;
ALTER TABLE learning_revisions ADD COLUMN questions TEXT
    CHECK (questions IS NULL OR json_valid(questions));
ALTER TABLE learning_revisions ADD COLUMN miner TEXT;
ALTER TABLE learning_revisions ADD COLUMN job_id TEXT;
