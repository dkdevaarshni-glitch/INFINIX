-- Migration 001: Initial core tables and indexes for SmartCanteen (Modules A-P)

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version     INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    checksum    TEXT NOT NULL,
    applied_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- MODULE A: Authentication and user management
CREATE TABLE IF NOT EXISTS users (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    email           TEXT NOT NULL UNIQUE COLLATE NOCASE
                    CHECK (length(trim(email)) >= 5 AND instr(email, '@') > 1),
    password_hash   TEXT NOT NULL CHECK (length(password_hash) >= 20),
    name            TEXT NOT NULL CHECK (length(trim(name)) > 0),
    role            TEXT NOT NULL CHECK (role IN ('STUDENT', 'STAFF', 'KITCHEN', 'ADMIN')),
    is_active       INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    email_verified  INTEGER NOT NULL DEFAULT 0 CHECK (email_verified IN (0, 1)),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    last_login_at   TEXT
);

CREATE TABLE IF NOT EXISTS user_reliability (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    score       INTEGER NOT NULL DEFAULT 100 CHECK (score >= 0 AND score <= 100),
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS user_sessions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE ON UPDATE CASCADE,
    token_jti_hash  TEXT NOT NULL UNIQUE,
    expires_at      TEXT NOT NULL,
    revoked_at      TEXT,
    user_agent      TEXT,
    ip_address      TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS password_reset_tokens (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE ON UPDATE CASCADE,
    token_hash  TEXT NOT NULL UNIQUE,
    expires_at  TEXT NOT NULL,
    used_at     TEXT,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS role_audit_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    old_role    TEXT NOT NULL CHECK (old_role IN ('STUDENT', 'STAFF', 'KITCHEN', 'ADMIN')),
    new_role    TEXT NOT NULL CHECK (new_role IN ('STUDENT', 'STAFF', 'KITCHEN', 'ADMIN')),
    changed_by  INTEGER REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    reason      TEXT,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- MODULE E (BASE STATIONS) & MODULE B: Menu management
CREATE TABLE IF NOT EXISTS kitchen_stations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    station_name    TEXT NOT NULL UNIQUE CHECK (station_name IN ('TAWA', 'FRYER', 'BEVERAGE', 'COLD_FOOD')),
    capacity_sec    INTEGER NOT NULL CHECK (capacity_sec > 0),
    is_available    INTEGER NOT NULL DEFAULT 1 CHECK (is_available IN (0, 1))
);

CREATE TABLE IF NOT EXISTS menu_categories (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
    description     TEXT,
    is_active       INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    display_order   INTEGER NOT NULL DEFAULT 0 CHECK (display_order >= 0),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS menu_items (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    category_id         INTEGER NOT NULL REFERENCES menu_categories(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    name                TEXT NOT NULL UNIQUE CHECK (length(trim(name)) > 0),
    description         TEXT,
    price_paise         INTEGER NOT NULL CHECK (price_paise > 0),
    image_url           TEXT,
    prep_elapsed_sec    INTEGER NOT NULL CHECK (prep_elapsed_sec >= 0),
    cook_to_order       INTEGER NOT NULL DEFAULT 0 CHECK (cook_to_order IN (0, 1)),
    max_hold_minutes    INTEGER NOT NULL CHECK (max_hold_minutes > 0),
    is_available        INTEGER NOT NULL DEFAULT 1 CHECK (is_available IN (0, 1)),
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS menu_item_resource_requirements (
    id                              INTEGER PRIMARY KEY AUTOINCREMENT,
    menu_item_id                    INTEGER NOT NULL REFERENCES menu_items(id) ON DELETE CASCADE ON UPDATE CASCADE,
    station_name                    TEXT NOT NULL REFERENCES kitchen_stations(station_name) ON DELETE RESTRICT ON UPDATE CASCADE,
    workload_sec_per_unit           INTEGER NOT NULL CHECK (workload_sec_per_unit >= 0),
    counter_workload_sec_per_order  INTEGER NOT NULL DEFAULT 0 CHECK (counter_workload_sec_per_order >= 0),
    UNIQUE (menu_item_id, station_name)
);

-- MODULE C: Inventory management
CREATE TABLE IF NOT EXISTS inventory (
    menu_item_id    INTEGER PRIMARY KEY REFERENCES menu_items(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    on_hand         INTEGER NOT NULL DEFAULT 0 CHECK (on_hand >= 0),
    reserved        INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0 AND reserved <= on_hand),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS inventory_movements (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    menu_item_id    INTEGER NOT NULL REFERENCES menu_items(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    movement_type   TEXT NOT NULL CHECK (
        movement_type IN ('RESTOCK', 'RESERVE', 'RELEASE', 'CONSUME', 'EXPIRE_RELEASE', 'WASTE', 'ADJUSTMENT', 'RESCUE_RETURN')
    ),
    quantity        INTEGER NOT NULL CHECK (quantity != 0),
    reference_type  TEXT NOT NULL,
    reference_id    INTEGER,
    reason          TEXT,
    actor_id        INTEGER REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- MODULE D: Pickup-slot management
CREATE TABLE IF NOT EXISTS pickup_slots (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    service_date            TEXT NOT NULL CHECK (length(service_date) = 10),
    lane                    TEXT NOT NULL CHECK (lane IN ('STUDENT', 'STAFF', 'OFFLINE')),
    starts_at               TEXT NOT NULL,
    ends_at                 TEXT NOT NULL CHECK (ends_at > starts_at),
    duration_min            INTEGER NOT NULL CHECK (duration_min > 0),
    capacity                INTEGER NOT NULL CHECK (capacity >= 0),
    booked                  INTEGER NOT NULL DEFAULT 0 CHECK (booked >= 0 AND booked <= capacity),
    is_exceptional_final    INTEGER NOT NULL DEFAULT 0 CHECK (is_exceptional_final IN (0, 1)),
    status                  TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'CLOSED')),
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (service_date, lane, starts_at)
);

-- MODULE F: Orders and order history
CREATE TABLE IF NOT EXISTS orders (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    lane            TEXT NOT NULL CHECK (lane IN ('STUDENT', 'STAFF', 'OFFLINE')),
    status          TEXT NOT NULL CHECK (
        status IN ('PLACED', 'SLOT_HELD', 'CONFIRMED', 'PREPARING', 'READY', 'COLLECTED', 'CANCELLED', 'NO_SHOW_FLAGGED', 'WASTED')
    ),
    total_paise     INTEGER NOT NULL CHECK (total_paise >= 0),
    pickup_slot_id  INTEGER REFERENCES pickup_slots(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    idempotency_key TEXT NOT NULL UNIQUE,
    booked_at       TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS order_items (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id                    INTEGER NOT NULL REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    menu_item_id                INTEGER NOT NULL REFERENCES menu_items(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    item_name_snapshot          TEXT NOT NULL,
    qty                         INTEGER NOT NULL CHECK (qty > 0),
    unit_price_paise            INTEGER NOT NULL CHECK (unit_price_paise > 0),
    preparation_snapshot_json   TEXT NOT NULL,
    created_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS order_status_history (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id    INTEGER NOT NULL REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    from_status TEXT CHECK (
        from_status IS NULL OR from_status IN (
            'PLACED', 'SLOT_HELD', 'CONFIRMED', 'PREPARING', 'READY', 'COLLECTED', 'CANCELLED', 'NO_SHOW_FLAGGED', 'WASTED'
        )
    ),
    to_status   TEXT NOT NULL CHECK (
        to_status IN (
            'PLACED', 'SLOT_HELD', 'CONFIRMED', 'PREPARING', 'READY', 'COLLECTED', 'CANCELLED', 'NO_SHOW_FLAGGED', 'WASTED'
        )
    ),
    actor_id    INTEGER REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    reason      TEXT,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS inventory_reservations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id        INTEGER NOT NULL REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    menu_item_id    INTEGER NOT NULL REFERENCES menu_items(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    quantity        INTEGER NOT NULL CHECK (quantity > 0),
    status          TEXT NOT NULL CHECK (status IN ('RESERVED', 'CONSUMED', 'RELEASED', 'EXPIRED')),
    expires_at      TEXT NOT NULL,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (order_id, menu_item_id)
);

CREATE TABLE IF NOT EXISTS slot_reservations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id        INTEGER NOT NULL UNIQUE REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    slot_id         INTEGER NOT NULL REFERENCES pickup_slots(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    status          TEXT NOT NULL CHECK (status IN ('HELD', 'CONFIRMED', 'RELEASED', 'EXPIRED', 'COLLECTED')),
    expires_at      TEXT NOT NULL,
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- MODULE E (REMAINING): Kitchen workload and capacity management
CREATE TABLE IF NOT EXISTS slot_workload (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    slot_id                 INTEGER NOT NULL UNIQUE REFERENCES pickup_slots(id) ON DELETE CASCADE ON UPDATE CASCADE,
    prep_workload_sec       INTEGER NOT NULL DEFAULT 0 CHECK (prep_workload_sec >= 0),
    counter_workload_sec    INTEGER NOT NULL DEFAULT 0 CHECK (counter_workload_sec >= 0),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS slot_station_workload (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    slot_id         INTEGER NOT NULL REFERENCES pickup_slots(id) ON DELETE CASCADE ON UPDATE CASCADE,
    station_id      INTEGER NOT NULL REFERENCES kitchen_stations(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    workload_sec    INTEGER NOT NULL DEFAULT 0 CHECK (workload_sec >= 0 AND workload_sec <= capacity_sec),
    capacity_sec    INTEGER NOT NULL CHECK (capacity_sec > 0),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (slot_id, station_id)
);

CREATE TABLE IF NOT EXISTS station_assignments (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    order_item_id           INTEGER NOT NULL REFERENCES order_items(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    station_id              INTEGER NOT NULL REFERENCES kitchen_stations(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    assigned_workload_sec   INTEGER NOT NULL CHECK (assigned_workload_sec >= 0),
    status                  TEXT NOT NULL CHECK (status IN ('PENDING', 'IN_PROGRESS', 'COMPLETED', 'CANCELLED')),
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (order_item_id, station_id)
);

CREATE TABLE IF NOT EXISTS preparation_batches (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    station_id          INTEGER NOT NULL REFERENCES kitchen_stations(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    slot_id             INTEGER NOT NULL REFERENCES pickup_slots(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    status              TEXT NOT NULL CHECK (status IN ('PLANNED', 'PREPARING', 'READY', 'COMPLETED', 'CANCELLED')),
    planned_start_at    TEXT NOT NULL,
    planned_end_at      TEXT NOT NULL CHECK (planned_end_at >= planned_start_at),
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS workload_reservations (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id                INTEGER NOT NULL REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    slot_id                 INTEGER NOT NULL REFERENCES pickup_slots(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    station_id              INTEGER NOT NULL REFERENCES kitchen_stations(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    workload_sec            INTEGER NOT NULL CHECK (workload_sec >= 0),
    counter_workload_sec    INTEGER NOT NULL DEFAULT 0 CHECK (counter_workload_sec >= 0),
    status                  TEXT NOT NULL CHECK (status IN ('RESERVED', 'CONFIRMED', 'CONSUMED', 'RELEASED', 'EXPIRED')),
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    released_at             TEXT,
    UNIQUE (order_id, slot_id, station_id)
);

-- MODULE G: Payments and refunds
CREATE TABLE IF NOT EXISTS payments (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id        INTEGER NOT NULL REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    amount_paise    INTEGER NOT NULL CHECK (amount_paise > 0),
    provider        TEXT NOT NULL DEFAULT 'MOCK' CHECK (provider = 'MOCK'),
    status          TEXT NOT NULL CHECK (status IN ('PENDING', 'SUCCEEDED', 'FAILED', 'REFUNDED', 'PARTIALLY_REFUNDED')),
    idempotency_key TEXT NOT NULL UNIQUE,
    callback_ref    TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS refunds (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    payment_id      INTEGER NOT NULL REFERENCES payments(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    order_id        INTEGER NOT NULL REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    amount_paise    INTEGER NOT NULL CHECK (amount_paise > 0),
    reason          TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('PENDING', 'PROCESSED', 'FAILED')),
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    processed_at    TEXT
);

-- MODULE H: Token and QR management
CREATE TABLE IF NOT EXISTS tokens (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id        INTEGER NOT NULL UNIQUE REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    token_no        INTEGER NOT NULL CHECK (token_no > 0),
    service_date    TEXT NOT NULL CHECK (length(service_date) = 10),
    lane            TEXT NOT NULL CHECK (lane IN ('STUDENT', 'STAFF', 'OFFLINE')),
    qr_secret_hash  TEXT NOT NULL UNIQUE,
    status          TEXT NOT NULL CHECK (status IN ('ACTIVE', 'COLLECTED', 'CANCELLED', 'EXPIRED')),
    collected_by    INTEGER REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    collected_at    TEXT,
    UNIQUE (service_date, lane, token_no)
);

-- MODULE I: No-show management
CREATE TABLE IF NOT EXISTS no_show_records (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id            INTEGER NOT NULL UNIQUE REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    user_id             INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    scheduled_pickup_at TEXT NOT NULL,
    grace_deadline_at   TEXT NOT NULL CHECK (grace_deadline_at >= scheduled_pickup_at),
    detected_at         TEXT NOT NULL CHECK (detected_at >= grace_deadline_at),
    status              TEXT NOT NULL CHECK (status IN ('FLAGGED', 'RESCUED', 'WASTED', 'EXCUSED')),
    reliability_impact  INTEGER NOT NULL DEFAULT 0 CHECK (reliability_impact <= 0),
    resolution          TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- MODULE J: Food rescue system
CREATE TABLE IF NOT EXISTS rescue_offers (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    order_item_id   INTEGER NOT NULL REFERENCES order_items(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    item_name       TEXT NOT NULL,
    qty             INTEGER NOT NULL CHECK (qty > 0),
    price_paise     INTEGER NOT NULL CHECK (price_paise >= 0),
    safe_until      TEXT NOT NULL,
    expires_at      TEXT NOT NULL CHECK (expires_at <= safe_until),
    status          TEXT NOT NULL CHECK (status IN ('OPEN', 'CLAIMED', 'EXPIRED', 'WITHDRAWN')),
    claimed_by      INTEGER REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS rescue_claims (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    offer_id    INTEGER NOT NULL UNIQUE REFERENCES rescue_offers(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    claimed_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- MODULE K: BITA intelligent scheduling
CREATE TABLE IF NOT EXISTS bita_decision_logs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    order_id            INTEGER NOT NULL REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    slack_min           REAL NOT NULL,
    base_priority       REAL NOT NULL,
    urgency_boost       REAL NOT NULL,
    aging_adjustment    REAL NOT NULL,
    final_priority      REAL NOT NULL,
    feasible            INTEGER NOT NULL CHECK (feasible IN (0, 1)),
    selected_slot_id    INTEGER REFERENCES pickup_slots(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    reasoning           TEXT NOT NULL,
    decided_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS break_periods (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL,
    service_date    TEXT NOT NULL CHECK (length(service_date) = 10),
    starts_at       TEXT NOT NULL,
    ends_at         TEXT NOT NULL CHECK (ends_at > starts_at),
    target_role     TEXT NOT NULL CHECK (target_role IN ('STUDENT', 'STAFF', 'ALL')),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS timetable_entries (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE ON UPDATE CASCADE,
    day_of_week     INTEGER NOT NULL CHECK (day_of_week BETWEEN 0 AND 6),
    course_code     TEXT NOT NULL,
    starts_at_local TEXT NOT NULL,
    ends_at_local   TEXT NOT NULL CHECK (ends_at_local > starts_at_local),
    building        TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS scheduling_rules (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_name       TEXT NOT NULL UNIQUE,
    weight          REAL NOT NULL,
    parameters_json TEXT NOT NULL,
    is_active       INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- MODULE L: Gemini AI assistant
CREATE TABLE IF NOT EXISTS ai_conversations (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    session_reference   TEXT NOT NULL UNIQUE,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS ai_messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES ai_conversations(id) ON DELETE CASCADE ON UPDATE CASCADE,
    sender_type     TEXT NOT NULL CHECK (sender_type IN ('USER', 'ASSISTANT', 'SYSTEM')),
    message         TEXT NOT NULL,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS ai_pending_actions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    tool        TEXT NOT NULL,
    args_json   TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('PENDING', 'CONFIRMED', 'CANCELLED', 'EXPIRED')),
    expires_at  TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    confirmed_at TEXT,
    executed_at TEXT
);

CREATE TABLE IF NOT EXISTS ai_action_logs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    pending_action_id   INTEGER NOT NULL REFERENCES ai_pending_actions(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    action              TEXT NOT NULL,
    result_status       TEXT NOT NULL CHECK (result_status IN ('SUCCESS', 'DENIED', 'EXPIRED', 'FAILED')),
    result_json         TEXT NOT NULL,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- MODULE M: Notifications
CREATE TABLE IF NOT EXISTS notifications (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE ON UPDATE CASCADE,
    notification_type   TEXT NOT NULL CHECK (
        notification_type IN (
            'ORDER_CONFIRMED', 'PICKUP_REMINDER', 'ORDER_READY', 'ORDER_CANCELLED',
            'REFUND_UPDATE', 'RESCUE_OFFER', 'NO_SHOW_ALERT', 'AI_SERVICE_UPDATE', 'SYSTEM'
        )
    ),
    title               TEXT NOT NULL,
    message             TEXT NOT NULL,
    reference_type      TEXT,
    reference_id        INTEGER,
    is_read             INTEGER NOT NULL DEFAULT 0 CHECK (is_read IN (0, 1)),
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    read_at             TEXT
);

-- MODULE N: Feedback and complaints
CREATE TABLE IF NOT EXISTS feedback (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    order_id    INTEGER NOT NULL UNIQUE REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    rating      INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    comments    TEXT,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS complaints (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    order_id            INTEGER REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    category            TEXT NOT NULL CHECK (
        category IN ('FOOD_QUALITY', 'DELAY', 'WRONG_ITEM', 'PAYMENT', 'SLOT_ISSUE', 'STAFF_BEHAVIOR', 'OTHER')
    ),
    description         TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'IN_REVIEW', 'RESOLVED', 'DISMISSED')),
    resolution          TEXT,
    assigned_admin_id   INTEGER REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- MODULE O: Admin configuration and audit
CREATE TABLE IF NOT EXISTS system_config (
    key         TEXT PRIMARY KEY CHECK (length(trim(key)) > 0),
    value       TEXT NOT NULL,
    updated_by  INTEGER REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id    INTEGER REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    action      TEXT NOT NULL,
    entity      TEXT NOT NULL,
    entity_id   TEXT,
    before_json TEXT,
    after_json  TEXT,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- MODULE P: Simulation and analytics
CREATE TABLE IF NOT EXISTS simulation_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    seed            INTEGER NOT NULL,
    student_count   INTEGER NOT NULL CHECK (student_count > 0),
    parameters_json TEXT NOT NULL,
    started_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    completed_at    TEXT,
    status          TEXT NOT NULL CHECK (status IN ('RUNNING', 'COMPLETED', 'FAILED'))
);

CREATE TABLE IF NOT EXISTS simulation_records (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          INTEGER REFERENCES simulation_runs(id) ON DELETE CASCADE ON UPDATE CASCADE,
    system          TEXT NOT NULL CHECK (system IN ('BASELINE', 'SMART')),
    metrics_json    TEXT NOT NULL,
    label           TEXT NOT NULL DEFAULT 'SIMULATED' CHECK (label = 'SIMULATED'),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- INDEXES
CREATE INDEX IF NOT EXISTS idx_orders_user_status ON orders(user_id, status);
CREATE INDEX IF NOT EXISTS idx_pickup_slots_date_lane ON pickup_slots(service_date, lane);
CREATE INDEX IF NOT EXISTS idx_slot_res_slot_status ON slot_reservations(slot_id, status);
CREATE INDEX IF NOT EXISTS idx_slot_res_expires_status ON slot_reservations(expires_at, status);
CREATE INDEX IF NOT EXISTS idx_rescue_offers_status_expires ON rescue_offers(status, expires_at);
CREATE INDEX IF NOT EXISTS idx_order_items_order_id ON order_items(order_id);
CREATE INDEX IF NOT EXISTS idx_order_status_history_order_created ON order_status_history(order_id, created_at);
CREATE INDEX IF NOT EXISTS idx_payments_order_id ON payments(order_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_payments_order_succeeded
    ON payments(order_id) WHERE status IN ('SUCCEEDED', 'REFUNDED', 'PARTIALLY_REFUNDED');
CREATE INDEX IF NOT EXISTS idx_bita_logs_user_decided ON bita_decision_logs(user_id, decided_at);
CREATE INDEX IF NOT EXISTS idx_workload_res_slot_station ON workload_reservations(slot_id, station_id, status);
CREATE INDEX IF NOT EXISTS idx_notifications_user_read ON notifications(user_id, is_read);
CREATE INDEX IF NOT EXISTS idx_inventory_movements_item_ts ON inventory_movements(menu_item_id, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_logs_actor_ts ON audit_logs(actor_id, created_at);
CREATE INDEX IF NOT EXISTS idx_inv_res_expires_status ON inventory_reservations(expires_at, status);
CREATE INDEX IF NOT EXISTS idx_ai_pending_user_status ON ai_pending_actions(user_id, status, expires_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_ai_action_success
    ON ai_action_logs(pending_action_id) WHERE result_status = 'SUCCESS';
