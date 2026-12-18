-- Migration 008: MVP Architecture Alignment & Integrity Guards (Schema Version 8)
-- Keeps per-menu-item stock (per-ingredient recipes deferred/PLANNED as future work).

PRAGMA foreign_keys = ON;

-- 1. Shopping Cart (Module A - MVP)
CREATE TABLE IF NOT EXISTS carts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE ON UPDATE CASCADE,
    status      TEXT NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'CHECKED_OUT', 'ABANDONED')),
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_carts_one_active_per_user
    ON carts(user_id) WHERE status = 'ACTIVE';

CREATE TABLE IF NOT EXISTS cart_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    cart_id         INTEGER NOT NULL REFERENCES carts(id) ON DELETE CASCADE ON UPDATE CASCADE,
    menu_item_id    INTEGER NOT NULL REFERENCES menu_items(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    qty             INTEGER NOT NULL CHECK (qty > 0),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (cart_id, menu_item_id)
);

CREATE INDEX IF NOT EXISTS idx_cart_items_cart_id
    ON cart_items(cart_id);

-- 2. Calendar Exceptions (Module E - MVP)
-- Precedence: highest priority DESC, then highest version DESC, then newest id DESC.
CREATE TABLE IF NOT EXISTS calendar_exceptions (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    exception_type      TEXT NOT NULL CHECK (
        exception_type IN ('HOLIDAY', 'EXAM', 'HALF_DAY', 'EVENT', 'SPECIAL', 'CLOSURE')
    ),
    title               TEXT NOT NULL CHECK (length(trim(title)) > 0),
    date_from           TEXT NOT NULL CHECK (length(date_from) = 10),
    date_to             TEXT NOT NULL CHECK (length(date_to) = 10 AND date_to >= date_from),
    priority            INTEGER NOT NULL DEFAULT 100,
    closed              INTEGER NOT NULL DEFAULT 0 CHECK (closed IN (0, 1)),
    break_pattern_json  TEXT,
    capacity_multiplier REAL NOT NULL DEFAULT 1.0 CHECK (capacity_multiplier >= 0.0),
    version             INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    is_active           INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_by          INTEGER REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_cal_exc_range_active
    ON calendar_exceptions(date_from, date_to, is_active, priority DESC, version DESC);

-- 3. Reliability Event Ledger (Extension E6)
CREATE TABLE IF NOT EXISTS reliability_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    order_id    INTEGER REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    event_type  TEXT NOT NULL CHECK (event_type IN ('NO_SHOW', 'COLLECTED', 'ADMIN_ADJUST')),
    delta       INTEGER NOT NULL,
    score_after INTEGER NOT NULL CHECK (score_after >= 0 AND score_after <= 100),
    reason      TEXT NOT NULL CHECK (length(trim(reason)) > 0),
    actor_id    INTEGER REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_reliability_events_user_ts
    ON reliability_events(user_id, created_at DESC);

CREATE TRIGGER IF NOT EXISTS trg_reliability_events_no_update
BEFORE UPDATE ON reliability_events
BEGIN
    SELECT RAISE(ABORT, 'RELIABILITY_EVENTS_ARE_APPEND_ONLY');
END;

CREATE TRIGGER IF NOT EXISTS trg_reliability_events_no_delete
BEFORE DELETE ON reliability_events
BEGIN
    SELECT RAISE(ABORT, 'RELIABILITY_EVENTS_ARE_APPEND_ONLY');
END;

-- 4. Offline Synchronization Idempotency Log (Extension E9 / /sync/batch)
CREATE TABLE IF NOT EXISTS offline_operations (
    op_id               TEXT PRIMARY KEY CHECK (length(trim(op_id)) > 0),
    device_id           TEXT NOT NULL CHECK (length(trim(device_id)) > 0),
    seq                 INTEGER NOT NULL CHECK (seq >= 0),
    op_type             TEXT NOT NULL CHECK (length(trim(op_type)) > 0),
    payload_json        TEXT NOT NULL,
    recorded_at_local   TEXT NOT NULL,
    received_at         TEXT,
    status              TEXT NOT NULL DEFAULT 'LOCAL' CHECK (
        status IN ('LOCAL', 'APPLIED', 'DUPLICATE', 'CONFLICT', 'REJECTED')
    ),
    conflict_reason     TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (device_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_offline_ops_device_status
    ON offline_operations(device_id, status);

-- 5. Uniqueness guards on payments.callback_ref and refunds(order_id, reason)
CREATE UNIQUE INDEX IF NOT EXISTS uq_payments_callback_ref
    ON payments(callback_ref) WHERE callback_ref IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_refunds_order_reason
    ON refunds(order_id, reason);

-- 6. Default architecture policy keys (Decisions D1-D8; INSERT OR IGNORE keeps custom overrides)
INSERT OR IGNORE INTO system_config (key, value) VALUES
    ('offline_release_lead_min', '15'),
    ('min_final_slot_min', '3'),
    ('cook_buffer_min', '3'),
    ('kitchen_util_target_pct', '85'),
    ('batch_cutoff_min', '45'),
    ('hold_extension_max', '1'),
    ('bita.base', '50'),
    ('bita.u_max', '30'),
    ('bita.a_per_min', '0.5'),
    ('bita.a_max', '20'),
    ('bita.slack_ref', '15'),
    ('reliability.start_score', '100'),
    ('reliability.no_show_delta', '-15'),
    ('reliability.collected_delta', '5'),
    ('reliability.restriction_threshold', '60'),
    ('refund.pct', '0.5'),
    ('refund.max_per_user_per_week', '1');

-- 7. Timetable privacy/planner columns (Decision D8) & status history source
ALTER TABLE timetable_entries
    ADD COLUMN block_type TEXT NOT NULL DEFAULT 'CLASS' CHECK (block_type IN ('CLASS', 'BREAK'));
ALTER TABLE timetable_entries
    ADD COLUMN walk_minutes INTEGER NOT NULL DEFAULT 5 CHECK (walk_minutes >= 0);
ALTER TABLE order_status_history
    ADD COLUMN source TEXT NOT NULL DEFAULT 'ONLINE' CHECK (source IN ('ONLINE', 'OFFLINE_SYNC'));
