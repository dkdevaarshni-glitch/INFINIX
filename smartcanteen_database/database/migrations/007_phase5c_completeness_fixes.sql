-- Migration 007: Phase 5C Final Database Completeness Fixes
-- 1. Link ai_pending_actions to ai_conversations via nullable FK (preserves legacy rows).
-- 2. Enforce append-only immutability on role_audit_history via triggers.
-- 3. Configure campus_utc_offset_min ('330' = IST +05:30) and align v_daily_orders & v_revenue_summaries
--    to consistent campus-local service_date semantics.

PRAGMA foreign_keys = ON;

-- Fix C: Link ai_pending_actions to ai_conversations (ON DELETE RESTRICT protects audit history)
ALTER TABLE ai_pending_actions
    ADD COLUMN conversation_id INTEGER REFERENCES ai_conversations(id) ON DELETE RESTRICT ON UPDATE CASCADE;

CREATE INDEX IF NOT EXISTS idx_ai_pending_conv_status
    ON ai_pending_actions(conversation_id, status, expires_at);

-- Fix B(C): Immutable role_audit_history triggers
CREATE TRIGGER IF NOT EXISTS trg_role_audit_no_update
BEFORE UPDATE ON role_audit_history
BEGIN
    SELECT RAISE(ABORT, 'ROLE_AUDIT_HISTORY_IS_APPEND_ONLY');
END;

CREATE TRIGGER IF NOT EXISTS trg_role_audit_no_delete
BEFORE DELETE ON role_audit_history
BEGIN
    SELECT RAISE(ABORT, 'ROLE_AUDIT_HISTORY_IS_APPEND_ONLY');
END;

-- Fix D: Configured campus timezone offset (minutes from UTC; 330 = +05:30 IST)
INSERT OR IGNORE INTO system_config (key, value)
VALUES ('campus_utc_offset_min', '330');

-- Align v_daily_orders & v_revenue_summaries to campus-local service_date
DROP VIEW IF EXISTS v_daily_orders;
CREATE VIEW v_daily_orders AS
SELECT
    COALESCE(
        ps.service_date,
        substr(
            datetime(
                o.created_at,
                printf('%+d minutes', COALESCE((SELECT CAST(value AS INTEGER) FROM system_config WHERE key = 'campus_utc_offset_min'), 330))
            ),
            1,
            10
        )
    ) AS service_date,
    o.lane,
    COUNT(o.id) AS total_orders,
    SUM(CASE WHEN o.status = 'COLLECTED' THEN 1 ELSE 0 END) AS collected_orders,
    SUM(CASE WHEN o.status = 'CANCELLED' THEN 1 ELSE 0 END) AS cancelled_orders,
    SUM(CASE WHEN o.status IN ('NO_SHOW_FLAGGED', 'WASTED') THEN 1 ELSE 0 END) AS no_show_or_wasted_orders
FROM orders o
LEFT JOIN pickup_slots ps ON ps.id = o.pickup_slot_id
GROUP BY
    COALESCE(
        ps.service_date,
        substr(
            datetime(
                o.created_at,
                printf('%+d minutes', COALESCE((SELECT CAST(value AS INTEGER) FROM system_config WHERE key = 'campus_utc_offset_min'), 330))
            ),
            1,
            10
        )
    ),
    o.lane;

DROP VIEW IF EXISTS v_revenue_summaries;
CREATE VIEW v_revenue_summaries AS
SELECT
    COALESCE(
        ps.service_date,
        substr(
            datetime(
                p.created_at,
                printf('%+d minutes', COALESCE((SELECT CAST(value AS INTEGER) FROM system_config WHERE key = 'campus_utc_offset_min'), 330))
            ),
            1,
            10
        )
    ) AS service_date,
    COUNT(p.id) AS successful_payments,
    SUM(p.amount_paise) AS gross_paise,
    COALESCE(SUM(r.refunded_paise), 0) AS refunded_paise,
    SUM(p.amount_paise) - COALESCE(SUM(r.refunded_paise), 0) AS net_paise
FROM payments p
JOIN orders o ON o.id = p.order_id
LEFT JOIN pickup_slots ps ON ps.id = o.pickup_slot_id
LEFT JOIN (
    SELECT payment_id, SUM(amount_paise) AS refunded_paise
    FROM refunds
    WHERE status = 'PROCESSED'
    GROUP BY payment_id
) r ON r.payment_id = p.id
WHERE p.status IN ('SUCCEEDED', 'PARTIALLY_REFUNDED', 'REFUNDED')
GROUP BY
    COALESCE(
        ps.service_date,
        substr(
            datetime(
                p.created_at,
                printf('%+d minutes', COALESCE((SELECT CAST(value AS INTEGER) FROM system_config WHERE key = 'campus_utc_offset_min'), 330))
            ),
            1,
            10
        )
    );
