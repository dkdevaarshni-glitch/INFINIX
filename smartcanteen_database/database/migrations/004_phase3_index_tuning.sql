-- Migration 004: Phase 3 Index Tuning
-- 1. Drop redundant idx_pickup_slots_date_lane (covered by UNIQUE(service_date, lane, starts_at) autoindex).
-- 2. Replace idx_orders_pickup_slot with composite idx_orders_slot_status(pickup_slot_id, status).
-- 3. Add idx_audit_logs_created(created_at DESC, id DESC) for O(limit) admin audit log pagination.

PRAGMA foreign_keys = ON;

DROP INDEX IF EXISTS idx_pickup_slots_date_lane;

DROP INDEX IF EXISTS idx_orders_pickup_slot;
CREATE INDEX IF NOT EXISTS idx_orders_slot_status
    ON orders(pickup_slot_id, status);

CREATE INDEX IF NOT EXISTS idx_audit_logs_created
    ON audit_logs(created_at DESC, id DESC);
