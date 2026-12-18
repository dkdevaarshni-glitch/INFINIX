PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('STUDENT', 'STAFF', 'KITCHEN', 'ADMIN')),
    is_active INTEGER NOT NULL DEFAULT 1,
    reliability_score REAL NOT NULL DEFAULT 100.0,
    no_show_count INTEGER NOT NULL DEFAULT 0,
    walk_to_canteen_min INTEGER,
    walk_back_min INTEGER,
    break_start_utc TEXT,
    break_end_utc TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kitchen_stations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    max_prep_minutes REAL NOT NULL DEFAULT 40.0,
    is_active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS menu_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    price_paise INTEGER NOT NULL CHECK(price_paise >= 0),
    is_available INTEGER NOT NULL DEFAULT 1,
    cook_to_order INTEGER NOT NULL DEFAULT 0,
    prep_time_min REAL NOT NULL DEFAULT 3.0,
    counter_service_sec REAL NOT NULL DEFAULT 15.0,
    station_id INTEGER REFERENCES kitchen_stations(id),
    safe_hold_minutes INTEGER NOT NULL DEFAULT 45,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inventory (
    menu_item_id INTEGER PRIMARY KEY REFERENCES menu_items(id),
    on_hand INTEGER NOT NULL DEFAULT 0 CHECK(on_hand >= 0),
    reserved INTEGER NOT NULL DEFAULT 0 CHECK(reserved >= 0),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inventory_audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    menu_item_id INTEGER NOT NULL REFERENCES menu_items(id),
    delta_on_hand INTEGER NOT NULL DEFAULT 0,
    delta_reserved INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL,
    order_id INTEGER,
    actor_user_id INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS system_config (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    description TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS config_audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    config_key TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT NOT NULL,
    changed_by INTEGER NOT NULL REFERENCES users(id),
    changed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pickup_slots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lane TEXT NOT NULL CHECK(lane IN ('STUDENT', 'STAFF', 'OFFLINE')),
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    capacity INTEGER NOT NULL CHECK(capacity > 0),
    booked INTEGER NOT NULL DEFAULT 0 CHECK(booked >= 0),
    offline_booked INTEGER NOT NULL DEFAULT 0 CHECK(offline_booked >= 0),
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK(status IN ('OPEN', 'CLOSED')),
    is_exceptional_final INTEGER NOT NULL DEFAULT 0,
    prep_capacity_min REAL,
    counter_capacity_sec REAL
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    lane TEXT NOT NULL CHECK(lane IN ('STUDENT', 'STAFF')),
    status TEXT NOT NULL CHECK(status IN (
        'PLACED', 'SLOT_HELD', 'CONFIRMED', 'PREPARING', 'READY',
        'COLLECTED', 'CANCELLED', 'EXPIRED', 'NO_SHOW_FLAGGED'
    )),
    total_paise INTEGER NOT NULL CHECK(total_paise >= 0),
    slot_id INTEGER REFERENCES pickup_slots(id),
    ready_at TEXT,
    collected_at TEXT,
    cancelled_at TEXT,
    cancellation_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    menu_item_id INTEGER NOT NULL REFERENCES menu_items(id),
    item_name_snapshot TEXT NOT NULL,
    unit_price_paise INTEGER NOT NULL,
    qty INTEGER NOT NULL CHECK(qty > 0),
    line_total_paise INTEGER NOT NULL,
    station_id INTEGER REFERENCES kitchen_stations(id),
    prep_time_min_snapshot REAL NOT NULL DEFAULT 3.0,
    counter_service_sec_snapshot REAL NOT NULL DEFAULT 15.0
);

CREATE TABLE IF NOT EXISTS order_status_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    from_status TEXT,
    to_status TEXT NOT NULL,
    changed_by INTEGER REFERENCES users(id),
    reason TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS slot_reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id),
    slot_id INTEGER NOT NULL REFERENCES pickup_slots(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    status TEXT NOT NULL CHECK(status IN ('HELD', 'CONFIRMED', 'EXPIRED', 'CANCELLED')),
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workload_reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id INTEGER REFERENCES slot_reservations(id),
    order_id INTEGER REFERENCES orders(id),
    slot_id INTEGER NOT NULL REFERENCES pickup_slots(id),
    lane TEXT NOT NULL CHECK(lane IN ('STUDENT', 'STAFF', 'OFFLINE')),
    station_id INTEGER REFERENCES kitchen_stations(id),
    prep_load_min REAL NOT NULL DEFAULT 0.0,
    counter_load_sec REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL CHECK(status IN ('HELD', 'CONFIRMED', 'RELEASED')),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bita_decision_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    slot_id INTEGER NOT NULL REFERENCES pickup_slots(id),
    user_category TEXT NOT NULL,
    feasible INTEGER NOT NULL,
    remaining_slack_min REAL NOT NULL,
    priority_score REAL NOT NULL,
    is_estimated INTEGER NOT NULL DEFAULT 1,
    reasoning TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    amount_paise INTEGER NOT NULL,
    method TEXT NOT NULL CHECK(method = 'MOCK'),
    provider TEXT NOT NULL DEFAULT 'MOCK',
    status TEXT NOT NULL CHECK(status IN ('SUCCESS', 'FAILED')),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pickup_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id),
    slot_id INTEGER NOT NULL REFERENCES pickup_slots(id),
    token_no INTEGER NOT NULL,
    qr_hash TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'ACTIVE' CHECK(status IN ('ACTIVE', 'COLLECTED', 'EXPIRED', 'CANCELLED')),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rescue_offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER UNIQUE REFERENCES orders(id),
    menu_item_id INTEGER NOT NULL REFERENCES menu_items(id),
    item_name TEXT NOT NULL,
    qty INTEGER NOT NULL CHECK(qty > 0),
    price_paise INTEGER NOT NULL CHECK(price_paise >= 0),
    status TEXT NOT NULL CHECK(status IN ('OPEN', 'CLAIMED', 'EXPIRED')),
    claimed_by INTEGER REFERENCES users(id),
    expires_at TEXT NOT NULL,
    safe_until TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rescue_claims (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    offer_id INTEGER NOT NULL UNIQUE REFERENCES rescue_offers(id),
    user_id INTEGER NOT NULL REFERENCES users(id),
    claimed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_pending_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    tool_name TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    summary TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('PENDING', 'CONFIRMED', 'CANCELLED', 'EXPIRED')),
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS simulation_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT 'SIMULATED',
    baseline_avg_wait_min REAL NOT NULL,
    baseline_avg_queue_len REAL NOT NULL,
    smart_avg_wait_min REAL NOT NULL,
    smart_avg_queue_len REAL NOT NULL,
    notes TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS idempotency_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    scope TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_status INTEGER NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    UNIQUE(user_id, scope, idempotency_key)
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    event_type TEXT NOT NULL,
    message TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_user_id ON orders(user_id);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS idx_slots_lane_starts ON pickup_slots(lane, starts_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_pickup_slots_lane_window ON pickup_slots(lane, starts_at, ends_at);
CREATE INDEX IF NOT EXISTS idx_reservations_status_expires ON slot_reservations(status, expires_at);
CREATE INDEX IF NOT EXISTS idx_workload_slot_status ON workload_reservations(slot_id, status);
CREATE INDEX IF NOT EXISTS idx_rescue_status_expires ON rescue_offers(status, expires_at, safe_until);
CREATE INDEX IF NOT EXISTS idx_idempotency_lookup ON idempotency_records(user_id, scope, idempotency_key);
