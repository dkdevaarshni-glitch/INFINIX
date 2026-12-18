-- Migration 002: Database triggers and analytics views for SmartCanteen

PRAGMA foreign_keys = ON;

-- 1. Enforce valid order status transitions
CREATE TRIGGER IF NOT EXISTS trg_orders_status_transition
BEFORE UPDATE OF status ON orders
FOR EACH ROW
WHEN OLD.status != NEW.status
BEGIN
    SELECT CASE
        WHEN OLD.status = 'PLACED' AND NEW.status IN ('SLOT_HELD', 'CANCELLED') THEN 1
        WHEN OLD.status = 'SLOT_HELD' AND NEW.status IN ('CONFIRMED', 'CANCELLED') THEN 1
        WHEN OLD.status = 'CONFIRMED' AND NEW.status IN ('PREPARING', 'CANCELLED') THEN 1
        WHEN OLD.status = 'PREPARING' AND NEW.status IN ('READY', 'CANCELLED') THEN 1
        WHEN OLD.status = 'READY' AND NEW.status IN ('COLLECTED', 'NO_SHOW_FLAGGED', 'WASTED') THEN 1
        WHEN OLD.status = 'NO_SHOW_FLAGGED' AND NEW.status IN ('COLLECTED', 'WASTED') THEN 1
        ELSE RAISE(ABORT, 'INVALID_ORDER_STATUS_TRANSITION')
    END;
END;

-- 2. Prevent refunds from exceeding payment amount
CREATE TRIGGER IF NOT EXISTS trg_refunds_amount_cap
BEFORE INSERT ON refunds
FOR EACH ROW
WHEN NEW.status != 'FAILED'
BEGIN
    SELECT CASE
        WHEN (
            SELECT COALESCE(SUM(amount_paise), 0)
            FROM refunds
            WHERE payment_id = NEW.payment_id AND status != 'FAILED'
        ) + NEW.amount_paise > (
            SELECT amount_paise FROM payments WHERE id = NEW.payment_id
        )
        THEN RAISE(ABORT, 'REFUND_EXCEEDS_PAYMENT')
    END;
END;

-- 3. Keep audit_logs strictly append-only
CREATE TRIGGER IF NOT EXISTS trg_audit_logs_no_update
BEFORE UPDATE ON audit_logs
BEGIN
    SELECT RAISE(ABORT, 'AUDIT_LOGS_ARE_APPEND_ONLY');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_logs_no_delete
BEFORE DELETE ON audit_logs
BEGIN
    SELECT RAISE(ABORT, 'AUDIT_LOGS_ARE_APPEND_ONLY');
END;

-- 4. Validate critical system_config numeric thresholds
CREATE TRIGGER IF NOT EXISTS trg_system_config_validate_insert
BEFORE INSERT ON system_config
FOR EACH ROW
BEGIN
    SELECT CASE
        WHEN NEW.key IN (
            'slot_minutes', 'counters_student', 'counters_staff', 'counters_offline',
            'grace_min', 'prep_capacity_min', 'counter_capacity_sec'
        ) AND (CAST(NEW.value AS INTEGER) <= 0 OR NEW.value GLOB '*[^0-9]*')
        THEN RAISE(ABORT, 'INVALID_SYSTEM_CONFIG_POSITIVE_INT')
        WHEN NEW.key IN ('handover_min_student', 'handover_min_staff', 'handover_min_offline')
             AND CAST(NEW.value AS REAL) <= 0.0
        THEN RAISE(ABORT, 'INVALID_SYSTEM_CONFIG_POSITIVE_REAL')
        WHEN NEW.key = 'offline_pct'
             AND (CAST(NEW.value AS REAL) < 0.0 OR CAST(NEW.value AS REAL) > 1.0)
        THEN RAISE(ABORT, 'INVALID_SYSTEM_CONFIG_RATIO')
    END;
END;

CREATE TRIGGER IF NOT EXISTS trg_system_config_validate_update
BEFORE UPDATE ON system_config
FOR EACH ROW
BEGIN
    SELECT CASE
        WHEN NEW.key IN (
            'slot_minutes', 'counters_student', 'counters_staff', 'counters_offline',
            'grace_min', 'prep_capacity_min', 'counter_capacity_sec'
        ) AND (CAST(NEW.value AS INTEGER) <= 0 OR NEW.value GLOB '*[^0-9]*')
        THEN RAISE(ABORT, 'INVALID_SYSTEM_CONFIG_POSITIVE_INT')
        WHEN NEW.key IN ('handover_min_student', 'handover_min_staff', 'handover_min_offline')
             AND CAST(NEW.value AS REAL) <= 0.0
        THEN RAISE(ABORT, 'INVALID_SYSTEM_CONFIG_POSITIVE_REAL')
        WHEN NEW.key = 'offline_pct'
             AND (CAST(NEW.value AS REAL) < 0.0 OR CAST(NEW.value AS REAL) > 1.0)
        THEN RAISE(ABORT, 'INVALID_SYSTEM_CONFIG_RATIO')
    END;
END;

-- ANALYTICS VIEWS (MODULE P)
CREATE VIEW IF NOT EXISTS v_daily_orders AS
SELECT
    COALESCE(ps.service_date, substr(o.created_at, 1, 10)) AS service_date,
    o.lane,
    COUNT(o.id) AS total_orders,
    SUM(CASE WHEN o.status = 'COLLECTED' THEN 1 ELSE 0 END) AS collected_orders,
    SUM(CASE WHEN o.status = 'CANCELLED' THEN 1 ELSE 0 END) AS cancelled_orders,
    SUM(CASE WHEN o.status IN ('NO_SHOW_FLAGGED', 'WASTED') THEN 1 ELSE 0 END) AS no_show_or_wasted_orders
FROM orders o
LEFT JOIN pickup_slots ps ON ps.id = o.pickup_slot_id
GROUP BY COALESCE(ps.service_date, substr(o.created_at, 1, 10)), o.lane;

CREATE VIEW IF NOT EXISTS v_revenue_summaries AS
SELECT
    substr(p.created_at, 1, 10) AS payment_date_utc,
    COUNT(p.id) AS successful_payments,
    SUM(p.amount_paise) AS gross_paise,
    COALESCE(SUM(r.refunded_paise), 0) AS refunded_paise,
    SUM(p.amount_paise) - COALESCE(SUM(r.refunded_paise), 0) AS net_paise
FROM payments p
LEFT JOIN (
    SELECT payment_id, SUM(amount_paise) AS refunded_paise
    FROM refunds
    WHERE status = 'PROCESSED'
    GROUP BY payment_id
) r ON r.payment_id = p.id
WHERE p.status IN ('SUCCEEDED', 'PARTIALLY_REFUNDED', 'REFUNDED')
GROUP BY substr(p.created_at, 1, 10);

CREATE VIEW IF NOT EXISTS v_order_status_summaries AS
SELECT
    status,
    lane,
    COUNT(*) AS order_count,
    SUM(total_paise) AS total_paise
FROM orders
GROUP BY status, lane;

CREATE VIEW IF NOT EXISTS v_lane_utilization AS
SELECT
    service_date,
    lane,
    COUNT(*) AS slot_count,
    SUM(capacity) AS total_capacity,
    SUM(booked) AS total_booked,
    CASE WHEN SUM(capacity) > 0
         THEN ROUND(100.0 * SUM(booked) / SUM(capacity), 2)
         ELSE 0.0
    END AS utilization_pct
FROM pickup_slots
GROUP BY service_date, lane;

CREATE VIEW IF NOT EXISTS v_slot_occupancy AS
SELECT
    ps.id AS slot_id,
    ps.service_date,
    ps.lane,
    ps.starts_at,
    ps.ends_at,
    ps.capacity,
    ps.booked,
    (ps.capacity - ps.booked) AS remaining_capacity,
    ps.status,
    COALESCE(SUM(CASE WHEN sr.status IN ('HELD', 'CONFIRMED', 'COLLECTED') THEN 1 ELSE 0 END), 0) AS active_reservation_count
FROM pickup_slots ps
LEFT JOIN slot_reservations sr ON sr.slot_id = ps.id
GROUP BY ps.id;

CREATE VIEW IF NOT EXISTS v_kitchen_workload AS
SELECT
    ps.id AS slot_id,
    ps.service_date,
    ps.lane,
    ps.starts_at,
    COALESCE(sw.prep_workload_sec, 0) AS prep_workload_sec,
    COALESCE(sw.counter_workload_sec, 0) AS counter_workload_sec,
    ks.station_name,
    COALESCE(ssw.workload_sec, 0) AS station_workload_sec,
    COALESCE(ssw.capacity_sec, ks.capacity_sec) AS station_capacity_sec
FROM pickup_slots ps
CROSS JOIN kitchen_stations ks
LEFT JOIN slot_workload sw ON sw.slot_id = ps.id
LEFT JOIN slot_station_workload ssw ON ssw.slot_id = ps.id AND ssw.station_id = ks.id;

CREATE VIEW IF NOT EXISTS v_inventory_availability AS
SELECT
    mi.id AS menu_item_id,
    mc.name AS category_name,
    mi.name AS item_name,
    mi.price_paise,
    mi.cook_to_order,
    mi.is_available,
    inv.on_hand,
    inv.reserved,
    (inv.on_hand - inv.reserved) AS available_qty,
    inv.updated_at
FROM menu_items mi
JOIN menu_categories mc ON mc.id = mi.category_id
JOIN inventory inv ON inv.menu_item_id = mi.id;

CREATE VIEW IF NOT EXISTS v_food_rescue_performance AS
SELECT
    status,
    COUNT(*) AS offer_count,
    SUM(qty) AS total_units,
    SUM(price_paise * qty) AS total_value_paise
FROM rescue_offers
GROUP BY status;

CREATE VIEW IF NOT EXISTS v_no_show_statistics AS
SELECT
    status,
    COUNT(*) AS record_count,
    SUM(reliability_impact) AS total_reliability_impact
FROM no_show_records
GROUP BY status;

CREATE VIEW IF NOT EXISTS v_student_reliability AS
SELECT
    u.id AS user_id,
    u.name,
    u.role,
    u.is_active,
    ur.score AS reliability_score,
    ur.updated_at
FROM users u
JOIN user_reliability ur ON ur.user_id = u.id
WHERE u.role = 'STUDENT';

CREATE VIEW IF NOT EXISTS v_simulation_comparisons AS
SELECT
    sr.id AS run_id,
    sr.seed,
    sr.student_count,
    sr.status AS run_status,
    rec.system,
    rec.label,
    json_extract(rec.metrics_json, '$.avg_wait_min') AS avg_wait_min,
    json_extract(rec.metrics_json, '$.avg_queue_len') AS avg_queue_len,
    json_extract(rec.metrics_json, '$.orders_per_min') AS orders_per_min,
    json_extract(rec.metrics_json, '$.food_waste_pct') AS food_waste_pct,
    json_extract(rec.metrics_json, '$.utilization_pct') AS utilization_pct,
    rec.created_at
FROM simulation_runs sr
JOIN simulation_records rec ON rec.run_id = sr.id
WHERE rec.label = 'SIMULATED';
