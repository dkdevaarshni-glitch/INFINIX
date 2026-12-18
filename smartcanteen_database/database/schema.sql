-- SmartCanteen Relational Database Schema (SQLite 3 / WAL)
-- Authoritative schema v8 covering Modules A through P + MVP Alignment (per-menu-item stock).
-- Conventions:
--   * All identifiers in snake_case.
--   * All monetary values stored as integer paise (1 INR = 100 paise).
--   * All timestamps stored in UTC ISO-8601 format: YYYY-MM-DDTHH:MM:SSZ.
--   * Service dates stored separately in local YYYY-MM-DD format.
--   * Foreign keys must be enabled per connection: PRAGMA foreign_keys = ON.

PRAGMA foreign_keys = ON;

-- ============================================================================
-- SCHEMA VERSIONING
-- ============================================================================

CREATE TABLE IF NOT EXISTS schema_migrations (
    version     INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    checksum    TEXT NOT NULL,
    applied_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- ============================================================================
-- MODULE A: AUTHENTICATION AND USER MANAGEMENT
-- ============================================================================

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

-- ============================================================================
-- MODULE E (BASE STATIONS) & MODULE B: MENU MANAGEMENT
-- ============================================================================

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

-- ============================================================================
-- MODULE C: INVENTORY MANAGEMENT
-- ============================================================================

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

-- ============================================================================
-- MODULE D: PICKUP-SLOT MANAGEMENT
-- ============================================================================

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

-- ============================================================================
-- MODULE F: ORDERS AND ORDER HISTORY
-- ============================================================================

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
    source      TEXT NOT NULL DEFAULT 'ONLINE' CHECK (source IN ('ONLINE', 'OFFLINE_SYNC')),
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- Inventory Reservations (depends on orders and menu_items)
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

-- Slot Reservations (depends on orders and pickup_slots)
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

-- ============================================================================
-- MODULE E (REMAINING): KITCHEN WORKLOAD AND CAPACITY MANAGEMENT
-- ============================================================================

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

-- ============================================================================
-- MODULE G: PAYMENTS AND REFUNDS
-- ============================================================================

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

-- ============================================================================
-- MODULE H: TOKEN AND QR MANAGEMENT
-- ============================================================================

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

-- ============================================================================
-- MODULE I: NO-SHOW MANAGEMENT
-- ============================================================================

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

-- ============================================================================
-- MODULE J: FOOD RESCUE SYSTEM
-- ============================================================================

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

-- ============================================================================
-- MODULE K: BITA INTELLIGENT SCHEDULING
-- ============================================================================

CREATE TABLE IF NOT EXISTS bita_decision_logs (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id                     INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    order_id                    INTEGER NOT NULL REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    slack_min                   REAL NOT NULL,
    base_priority               REAL NOT NULL,
    urgency_boost               REAL NOT NULL,
    reliability_adjustment      REAL NOT NULL DEFAULT 0.0,
    reliability_score_snapshot  INTEGER CHECK (
        reliability_score_snapshot IS NULL OR (reliability_score_snapshot >= 0 AND reliability_score_snapshot <= 100)
    ),
    aging_adjustment            REAL NOT NULL,
    final_priority              REAL NOT NULL,
    feasible                    INTEGER NOT NULL CHECK (feasible IN (0, 1)),
    selected_slot_id            INTEGER REFERENCES pickup_slots(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    candidate_slots_json        TEXT,
    reasoning                   TEXT NOT NULL,
    decided_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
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
    is_active       INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    block_type      TEXT NOT NULL DEFAULT 'CLASS' CHECK (block_type IN ('CLASS', 'BREAK')),
    walk_minutes    INTEGER NOT NULL DEFAULT 5 CHECK (walk_minutes >= 0),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at      TEXT
);

CREATE TABLE IF NOT EXISTS scheduling_rules (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_name       TEXT NOT NULL UNIQUE,
    weight          REAL NOT NULL,
    parameters_json TEXT NOT NULL,
    is_active       INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- ============================================================================
-- MODULE L: GEMINI AI ASSISTANT
-- ============================================================================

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
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    conversation_id INTEGER REFERENCES ai_conversations(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    tool            TEXT NOT NULL,
    args_json       TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('PENDING', 'CONFIRMED', 'CANCELLED', 'EXPIRED')),
    expires_at      TEXT NOT NULL,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    confirmed_at    TEXT,
    executed_at     TEXT
);

CREATE TABLE IF NOT EXISTS ai_action_logs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    pending_action_id   INTEGER NOT NULL REFERENCES ai_pending_actions(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    action              TEXT NOT NULL,
    result_status       TEXT NOT NULL CHECK (result_status IN ('SUCCESS', 'DENIED', 'EXPIRED', 'FAILED')),
    result_json         TEXT NOT NULL,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- ============================================================================
-- MODULE M: NOTIFICATIONS
-- ============================================================================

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

-- ============================================================================
-- MODULE N: FEEDBACK AND COMPLAINTS
-- ============================================================================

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

-- ============================================================================
-- MODULE O: ADMIN CONFIGURATION AND AUDIT
-- ============================================================================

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

-- ============================================================================
-- MODULE P: SIMULATION AND ANALYTICS
-- ============================================================================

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

-- ============================================================================
-- INDEXES (SECTION 12)
-- ============================================================================

CREATE INDEX IF NOT EXISTS idx_orders_user_status ON orders(user_id, status);
CREATE INDEX IF NOT EXISTS idx_orders_user_created ON orders(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_orders_slot_status ON orders(pickup_slot_id, status);
CREATE INDEX IF NOT EXISTS idx_menu_items_avail_cat_name ON menu_items(is_available, category_id, name);
CREATE INDEX IF NOT EXISTS idx_slot_res_slot_status ON slot_reservations(slot_id, status);
CREATE INDEX IF NOT EXISTS idx_slot_res_expires_status ON slot_reservations(expires_at, status);
CREATE INDEX IF NOT EXISTS idx_rescue_offers_status_expires ON rescue_offers(status, expires_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_rescue_offer_active_item
    ON rescue_offers(order_item_id) WHERE status IN ('OPEN', 'CLAIMED');
CREATE INDEX IF NOT EXISTS idx_order_items_order_id ON order_items(order_id);
CREATE INDEX IF NOT EXISTS idx_order_status_history_order_created ON order_status_history(order_id, created_at);
CREATE INDEX IF NOT EXISTS idx_payments_order_id ON payments(order_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_payments_order_succeeded
    ON payments(order_id) WHERE status IN ('SUCCEEDED', 'REFUNDED', 'PARTIALLY_REFUNDED');
CREATE INDEX IF NOT EXISTS idx_bita_logs_user_decided ON bita_decision_logs(user_id, decided_at);
CREATE INDEX IF NOT EXISTS idx_bita_logs_slot_decided ON bita_decision_logs(selected_slot_id, decided_at DESC);
CREATE INDEX IF NOT EXISTS idx_timetable_user_dow ON timetable_entries(user_id, day_of_week, is_active, starts_at_local);
CREATE INDEX IF NOT EXISTS idx_break_periods_date_role ON break_periods(service_date, target_role, starts_at);
CREATE INDEX IF NOT EXISTS idx_prep_batches_slot_station ON preparation_batches(slot_id, station_id, status);
CREATE INDEX IF NOT EXISTS idx_ai_conv_user_updated ON ai_conversations(user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_workload_res_slot_station ON workload_reservations(slot_id, station_id, status);
CREATE INDEX IF NOT EXISTS idx_notifications_user_read_created ON notifications(user_id, is_read, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_inventory_movements_item_ts ON inventory_movements(menu_item_id, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_logs_actor_ts ON audit_logs(actor_id, created_at);
CREATE INDEX IF NOT EXISTS idx_audit_logs_entity_ts ON audit_logs(entity, entity_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_logs_created ON audit_logs(created_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_no_show_user_created ON no_show_records(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_complaints_status_admin ON complaints(status, assigned_admin_id);
CREATE INDEX IF NOT EXISTS idx_inv_res_expires_status ON inventory_reservations(expires_at, status);
CREATE INDEX IF NOT EXISTS idx_ai_pending_user_status ON ai_pending_actions(user_id, status, expires_at);
CREATE INDEX IF NOT EXISTS idx_ai_pending_conv_status ON ai_pending_actions(conversation_id, status, expires_at);
CREATE UNIQUE INDEX IF NOT EXISTS uq_ai_action_success
    ON ai_action_logs(pending_action_id) WHERE result_status = 'SUCCESS';

-- ============================================================================
-- DATABASE TRIGGERS (INTEGRITY & IMMUTABILITY ENFORCEMENT)
-- ============================================================================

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

-- 3b. Keep role_audit_history strictly append-only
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

-- 5. Prevent overlapping active timetable entries per user & day_of_week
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

-- ============================================================================
-- ANALYTICS VIEWS (MODULE P) — NEVER EXPOSE AUTH SECRETS OR MIX SIMULATED DATA
-- ============================================================================

CREATE VIEW IF NOT EXISTS v_daily_orders AS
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

CREATE VIEW IF NOT EXISTS v_revenue_summaries AS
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

-- ============================================================================
-- SCHEMA VERSION 8 ADDITIONS: MVP ALIGNMENT TABLES, INDEXES & TRIGGERS
-- ============================================================================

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
