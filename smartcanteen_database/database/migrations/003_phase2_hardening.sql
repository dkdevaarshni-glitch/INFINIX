-- Migration 003: Phase 2 Hardening — Shared physical kitchen window workload,
-- entity/query-plan indexes, and shared kitchen analytics view.

PRAGMA foreign_keys = ON;

-- 1. Shared physical kitchen station workload across all lanes (STUDENT, STAFF, OFFLINE)
CREATE TABLE IF NOT EXISTS window_station_workload (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    service_date    TEXT NOT NULL CHECK (length(service_date) = 10),
    starts_at       TEXT NOT NULL,
    ends_at         TEXT NOT NULL CHECK (ends_at > starts_at),
    station_id      INTEGER NOT NULL REFERENCES kitchen_stations(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    workload_sec    INTEGER NOT NULL DEFAULT 0 CHECK (workload_sec >= 0 AND workload_sec <= capacity_sec),
    capacity_sec    INTEGER NOT NULL CHECK (capacity_sec > 0),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (service_date, starts_at, station_id)
);

-- Backfill shared window workload from any existing active slot_station_workload rows
INSERT OR IGNORE INTO window_station_workload (
    service_date, starts_at, ends_at, station_id, workload_sec, capacity_sec, updated_at
)
SELECT
    ps.service_date,
    ps.starts_at,
    ps.ends_at,
    ssw.station_id,
    SUM(ssw.workload_sec),
    ks.capacity_sec,
    strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
FROM slot_station_workload ssw
JOIN pickup_slots ps ON ps.id = ssw.slot_id
JOIN kitchen_stations ks ON ks.id = ssw.station_id
GROUP BY ps.service_date, ps.starts_at, ps.ends_at, ssw.station_id, ks.capacity_sec;

-- 2. Shared physical kitchen workload view across all lanes
CREATE VIEW IF NOT EXISTS v_shared_kitchen_workload AS
SELECT
    wsw.service_date,
    wsw.starts_at,
    wsw.ends_at,
    ks.station_name,
    wsw.workload_sec AS shared_workload_sec,
    wsw.capacity_sec AS station_capacity_sec,
    (wsw.capacity_sec - wsw.workload_sec) AS remaining_sec,
    wsw.updated_at
FROM window_station_workload wsw
JOIN kitchen_stations ks ON ks.id = wsw.station_id;

-- 3. Justified EXPLAIN QUERY PLAN indexes (eliminating table scans & temp B-tree sorts)
CREATE INDEX IF NOT EXISTS idx_orders_user_created
    ON orders(user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_orders_pickup_slot
    ON orders(pickup_slot_id);

CREATE INDEX IF NOT EXISTS idx_menu_items_avail_cat_name
    ON menu_items(is_available, category_id, name);

DROP INDEX IF EXISTS idx_notifications_user_read;
CREATE INDEX IF NOT EXISTS idx_notifications_user_read_created
    ON notifications(user_id, is_read, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_audit_logs_entity_ts
    ON audit_logs(entity, entity_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_no_show_user_created
    ON no_show_records(user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_complaints_status_admin
    ON complaints(status, assigned_admin_id);
