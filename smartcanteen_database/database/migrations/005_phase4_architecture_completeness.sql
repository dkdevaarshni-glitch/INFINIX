-- Migration 005: Phase 4 Architecture Completeness
-- 1. Enrich bita_decision_logs with explicit reliability_adjustment, reliability_score_snapshot, and candidate_slots_json.
-- 2. Add is_active, updated_at, overlap-prevention triggers, and lookup index to timetable_entries.
-- 3. Add indexes for break_periods, preparation_batches, bita_decision_logs(selected_slot_id), and ai_conversations.

PRAGMA foreign_keys = ON;

ALTER TABLE bita_decision_logs
    ADD COLUMN reliability_adjustment REAL NOT NULL DEFAULT 0.0;

ALTER TABLE bita_decision_logs
    ADD COLUMN reliability_score_snapshot INTEGER
    CHECK (reliability_score_snapshot IS NULL OR (reliability_score_snapshot >= 0 AND reliability_score_snapshot <= 100));

ALTER TABLE bita_decision_logs
    ADD COLUMN candidate_slots_json TEXT;

CREATE INDEX IF NOT EXISTS idx_bita_logs_slot_decided
    ON bita_decision_logs(selected_slot_id, decided_at DESC);

ALTER TABLE timetable_entries
    ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1));

ALTER TABLE timetable_entries
    ADD COLUMN updated_at TEXT;

UPDATE timetable_entries
SET updated_at = created_at
WHERE updated_at IS NULL;

CREATE INDEX IF NOT EXISTS idx_timetable_user_dow
    ON timetable_entries(user_id, day_of_week, is_active, starts_at_local);

CREATE TRIGGER IF NOT EXISTS trg_timetable_no_overlap_insert
BEFORE INSERT ON timetable_entries
FOR EACH ROW
WHEN NEW.is_active = 1
BEGIN
    SELECT CASE
        WHEN EXISTS (
            SELECT 1 FROM timetable_entries
            WHERE user_id = NEW.user_id
              AND day_of_week = NEW.day_of_week
              AND is_active = 1
              AND NEW.starts_at_local < ends_at_local
              AND NEW.ends_at_local > starts_at_local
        )
        THEN RAISE(ABORT, 'TIMETABLE_OVERLAP')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_timetable_no_overlap_update
BEFORE UPDATE OF day_of_week, starts_at_local, ends_at_local, is_active ON timetable_entries
FOR EACH ROW
WHEN NEW.is_active = 1
BEGIN
    SELECT CASE
        WHEN EXISTS (
            SELECT 1 FROM timetable_entries
            WHERE user_id = NEW.user_id
              AND day_of_week = NEW.day_of_week
              AND is_active = 1
              AND id != NEW.id
              AND NEW.starts_at_local < ends_at_local
              AND NEW.ends_at_local > starts_at_local
        )
        THEN RAISE(ABORT, 'TIMETABLE_OVERLAP')
    END;
END;

CREATE INDEX IF NOT EXISTS idx_break_periods_date_role
    ON break_periods(service_date, target_role, starts_at);

CREATE INDEX IF NOT EXISTS idx_prep_batches_slot_station
    ON preparation_batches(slot_id, station_id, status);

CREATE INDEX IF NOT EXISTS idx_ai_conv_user_updated
    ON ai_conversations(user_id, updated_at DESC);
