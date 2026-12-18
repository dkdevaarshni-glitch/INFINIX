-- SmartCanteen Relational Database Schema for TiDB Cloud Serverless (MySQL 8.0 compatible)
-- Migrated from SQLite Schema Version 8 (Migrations 001 through 008).
--
-- Notes on TiDB Cloud Serverless v8.5.3 compatibility:
--   1. Engine: InnoDB with utf8mb4_unicode_ci; users.email uses utf8mb4_general_ci (case-insensitive, replacing SQLite COLLATE NOCASE).
--   2. Monetary values remain integer paise (BIGINT, 1 INR = 100 paise).
--   3. Timestamps remain UTC ISO-8601 strings (YYYY-MM-DDTHH:MM:SSZ in VARCHAR(32)); service_date remains local YYYY-MM-DD (VARCHAR(10)).
--   4. Partial unique indexes (4 filtered WHERE indexes in SQLite) are enforced at storage level via VIRTUAL generated columns + UNIQUE KEY:
--        - payments.active_paid_order_id (uq_payments_order_succeeded)
--        - rescue_offers.active_order_item_id (uq_rescue_offer_active_item)
--        - ai_action_logs.success_pending_action_id (uq_ai_action_success)
--        - carts.active_user_id (uq_carts_one_active_per_user)
--      And uq_payments_callback_ref maps directly to UNIQUE KEY (callback_ref), which permits multiple NULLs in TiDB/MySQL.
--   5. TiDB Serverless v8.5.3 does not support CREATE TRIGGER, and tidb_enable_check_constraint is OFF globally.
--      All CHECK constraints are retained in DDL for documentation/portability and strictly enforced in database/tidb/db_helpers_tidb.py
--      alongside all 12 SQLite trigger invariants (status transitions, refund caps, append-only audits/reliability, config validation, timetable overlap).

-- ============================================================================
-- SCHEMA VERSIONING
-- ============================================================================

CREATE TABLE IF NOT EXISTS schema_migrations (
    version     INT NOT NULL PRIMARY KEY,
    name        VARCHAR(255) NOT NULL,
    checksum    VARCHAR(64) NOT NULL,
    applied_at  VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_schema_migrations_name (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE A: AUTHENTICATION AND USER MANAGEMENT
-- ============================================================================

CREATE TABLE IF NOT EXISTS users (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    email           VARCHAR(255) NOT NULL COLLATE utf8mb4_general_ci,
    password_hash   VARCHAR(255) NOT NULL,
    name            VARCHAR(255) NOT NULL,
    role            VARCHAR(16) NOT NULL,
    is_active       TINYINT NOT NULL DEFAULT 1,
    email_verified  TINYINT NOT NULL DEFAULT 0,
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    updated_at      VARCHAR(32) NOT NULL DEFAULT '',
    last_login_at   VARCHAR(32) NULL,
    UNIQUE KEY uq_users_email (email),
    CONSTRAINT chk_users_email CHECK (CHAR_LENGTH(TRIM(email)) >= 5 AND LOCATE('@', email) > 1),
    CONSTRAINT chk_users_pw_len CHECK (CHAR_LENGTH(password_hash) >= 20),
    CONSTRAINT chk_users_name CHECK (CHAR_LENGTH(TRIM(name)) > 0),
    CONSTRAINT chk_users_role CHECK (role IN ('STUDENT', 'STAFF', 'KITCHEN', 'ADMIN')),
    CONSTRAINT chk_users_active CHECK (is_active IN (0, 1)),
    CONSTRAINT chk_users_verified CHECK (email_verified IN (0, 1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS user_reliability (
    id          BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id     BIGINT NOT NULL,
    score       INT NOT NULL DEFAULT 100,
    updated_at  VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_user_reliability_user_id (user_id),
    CONSTRAINT fk_user_rel_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_user_rel_score CHECK (score >= 0 AND score <= 100)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS user_sessions (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    token_jti_hash  VARCHAR(128) NOT NULL,
    expires_at      VARCHAR(32) NOT NULL,
    revoked_at      VARCHAR(32) NULL,
    user_agent      VARCHAR(512) NULL,
    ip_address      VARCHAR(64) NULL,
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_user_sessions_jti (token_jti_hash),
    KEY idx_user_sessions_user_id (user_id),
    CONSTRAINT fk_user_sessions_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS password_reset_tokens (
    id          BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id     BIGINT NOT NULL,
    token_hash  VARCHAR(128) NOT NULL,
    expires_at  VARCHAR(32) NOT NULL,
    used_at     VARCHAR(32) NULL,
    created_at  VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_prt_token_hash (token_hash),
    KEY idx_prt_user_id (user_id),
    CONSTRAINT fk_prt_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS role_audit_history (
    id          BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id     BIGINT NOT NULL,
    old_role    VARCHAR(16) NOT NULL,
    new_role    VARCHAR(16) NOT NULL,
    changed_by  BIGINT NULL,
    reason      TEXT NULL,
    created_at  VARCHAR(32) NOT NULL DEFAULT '',
    KEY idx_role_audit_user (user_id),
    KEY idx_role_audit_changed_by (changed_by),
    CONSTRAINT fk_rah_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_rah_changed_by FOREIGN KEY (changed_by) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_rah_old_role CHECK (old_role IN ('STUDENT', 'STAFF', 'KITCHEN', 'ADMIN')),
    CONSTRAINT chk_rah_new_role CHECK (new_role IN ('STUDENT', 'STAFF', 'KITCHEN', 'ADMIN'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE E (BASE STATIONS) & MODULE B: MENU MANAGEMENT
-- ============================================================================

CREATE TABLE IF NOT EXISTS kitchen_stations (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    station_name    VARCHAR(32) NOT NULL,
    capacity_sec    INT NOT NULL,
    is_available    TINYINT NOT NULL DEFAULT 1,
    UNIQUE KEY uq_kitchen_stations_name (station_name),
    CONSTRAINT chk_ks_name CHECK (station_name IN ('TAWA', 'FRYER', 'BEVERAGE', 'COLD_FOOD')),
    CONSTRAINT chk_ks_cap CHECK (capacity_sec > 0),
    CONSTRAINT chk_ks_avail CHECK (is_available IN (0, 1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS menu_categories (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    name            VARCHAR(128) NOT NULL,
    description     TEXT NULL,
    is_active       TINYINT NOT NULL DEFAULT 1,
    display_order   INT NOT NULL DEFAULT 0,
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_menu_categories_name (name),
    CONSTRAINT chk_mc_name CHECK (CHAR_LENGTH(TRIM(name)) > 0),
    CONSTRAINT chk_mc_active CHECK (is_active IN (0, 1)),
    CONSTRAINT chk_mc_order CHECK (display_order >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS menu_items (
    id                  BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    category_id         BIGINT NOT NULL,
    name                VARCHAR(255) NOT NULL,
    description         TEXT NULL,
    price_paise         BIGINT NOT NULL,
    image_url           VARCHAR(1024) NULL,
    prep_elapsed_sec    INT NOT NULL,
    cook_to_order       TINYINT NOT NULL DEFAULT 0,
    max_hold_minutes    INT NOT NULL,
    is_available        TINYINT NOT NULL DEFAULT 1,
    created_at          VARCHAR(32) NOT NULL DEFAULT '',
    updated_at          VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_menu_items_name (name),
    KEY idx_menu_items_avail_cat_name (is_available, category_id, name),
    CONSTRAINT fk_mi_category FOREIGN KEY (category_id) REFERENCES menu_categories(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_mi_name CHECK (CHAR_LENGTH(TRIM(name)) > 0),
    CONSTRAINT chk_mi_price CHECK (price_paise > 0),
    CONSTRAINT chk_mi_prep CHECK (prep_elapsed_sec >= 0),
    CONSTRAINT chk_mi_cto CHECK (cook_to_order IN (0, 1)),
    CONSTRAINT chk_mi_hold CHECK (max_hold_minutes > 0),
    CONSTRAINT chk_mi_avail CHECK (is_available IN (0, 1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS menu_item_resource_requirements (
    id                              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    menu_item_id                    BIGINT NOT NULL,
    station_name                    VARCHAR(32) NOT NULL,
    workload_sec_per_unit           INT NOT NULL,
    counter_workload_sec_per_order  INT NOT NULL DEFAULT 0,
    UNIQUE KEY uq_mirr_item_station (menu_item_id, station_name),
    KEY idx_mirr_station_name (station_name),
    CONSTRAINT fk_mirr_item FOREIGN KEY (menu_item_id) REFERENCES menu_items(id) ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT fk_mirr_station FOREIGN KEY (station_name) REFERENCES kitchen_stations(station_name) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_mirr_w_unit CHECK (workload_sec_per_unit >= 0),
    CONSTRAINT chk_mirr_c_order CHECK (counter_workload_sec_per_order >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE C: INVENTORY MANAGEMENT
-- ============================================================================

CREATE TABLE IF NOT EXISTS inventory (
    menu_item_id    BIGINT NOT NULL PRIMARY KEY,
    on_hand         INT NOT NULL DEFAULT 0,
    reserved        INT NOT NULL DEFAULT 0,
    updated_at      VARCHAR(32) NOT NULL DEFAULT '',
    CONSTRAINT fk_inv_item FOREIGN KEY (menu_item_id) REFERENCES menu_items(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_inv_on_hand CHECK (on_hand >= 0),
    CONSTRAINT chk_inv_reserved CHECK (reserved >= 0 AND reserved <= on_hand)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS inventory_movements (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    menu_item_id    BIGINT NOT NULL,
    movement_type   VARCHAR(32) NOT NULL,
    quantity        INT NOT NULL,
    reference_type  VARCHAR(64) NOT NULL,
    reference_id    BIGINT NULL,
    reason          TEXT NULL,
    actor_id        BIGINT NULL,
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    KEY idx_inventory_movements_item_ts (menu_item_id, created_at),
    KEY idx_inventory_movements_actor (actor_id),
    CONSTRAINT fk_im_item FOREIGN KEY (menu_item_id) REFERENCES menu_items(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_im_actor FOREIGN KEY (actor_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_im_type CHECK (
        movement_type IN ('RESTOCK', 'RESERVE', 'RELEASE', 'CONSUME', 'EXPIRE_RELEASE', 'WASTE', 'ADJUSTMENT', 'RESCUE_RETURN')
    ),
    CONSTRAINT chk_im_qty CHECK (quantity <> 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE D: PICKUP-SLOT MANAGEMENT
-- ============================================================================

CREATE TABLE IF NOT EXISTS pickup_slots (
    id                      BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    service_date            VARCHAR(10) NOT NULL,
    lane                    VARCHAR(16) NOT NULL,
    starts_at               VARCHAR(32) NOT NULL,
    ends_at                 VARCHAR(32) NOT NULL,
    duration_min            INT NOT NULL,
    capacity                INT NOT NULL,
    booked                  INT NOT NULL DEFAULT 0,
    is_exceptional_final    TINYINT NOT NULL DEFAULT 0,
    status                  VARCHAR(16) NOT NULL DEFAULT 'OPEN',
    created_at              VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_pickup_slots_date_lane_start (service_date, lane, starts_at),
    CONSTRAINT chk_ps_date CHECK (CHAR_LENGTH(service_date) = 10),
    CONSTRAINT chk_ps_lane CHECK (lane IN ('STUDENT', 'STAFF', 'OFFLINE')),
    CONSTRAINT chk_ps_ends CHECK (ends_at > starts_at),
    CONSTRAINT chk_ps_dur CHECK (duration_min > 0),
    CONSTRAINT chk_ps_cap CHECK (capacity >= 0),
    CONSTRAINT chk_ps_booked CHECK (booked >= 0 AND booked <= capacity),
    CONSTRAINT chk_ps_exc CHECK (is_exceptional_final IN (0, 1)),
    CONSTRAINT chk_ps_status CHECK (status IN ('OPEN', 'CLOSED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE F: ORDERS AND ORDER HISTORY
-- ============================================================================

CREATE TABLE IF NOT EXISTS orders (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    lane            VARCHAR(16) NOT NULL,
    status          VARCHAR(32) NOT NULL,
    total_paise     BIGINT NOT NULL,
    pickup_slot_id  BIGINT NULL,
    idempotency_key VARCHAR(255) NOT NULL,
    booked_at       VARCHAR(32) NULL,
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    updated_at      VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_orders_idempotency_key (idempotency_key),
    KEY idx_orders_user_status (user_id, status),
    KEY idx_orders_user_created (user_id, created_at DESC),
    KEY idx_orders_slot_status (pickup_slot_id, status),
    CONSTRAINT fk_orders_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_orders_slot FOREIGN KEY (pickup_slot_id) REFERENCES pickup_slots(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_orders_lane CHECK (lane IN ('STUDENT', 'STAFF', 'OFFLINE')),
    CONSTRAINT chk_orders_status CHECK (
        status IN ('PLACED', 'SLOT_HELD', 'CONFIRMED', 'PREPARING', 'READY', 'COLLECTED', 'CANCELLED', 'NO_SHOW_FLAGGED', 'WASTED')
    ),
    CONSTRAINT chk_orders_total CHECK (total_paise >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS order_items (
    id                          BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    order_id                    BIGINT NOT NULL,
    menu_item_id                BIGINT NOT NULL,
    item_name_snapshot          VARCHAR(255) NOT NULL,
    qty                         INT NOT NULL,
    unit_price_paise            BIGINT NOT NULL,
    preparation_snapshot_json   LONGTEXT NOT NULL,
    created_at                  VARCHAR(32) NOT NULL DEFAULT '',
    KEY idx_order_items_order_id (order_id),
    KEY idx_order_items_menu_item (menu_item_id),
    CONSTRAINT fk_oi_order FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_oi_item FOREIGN KEY (menu_item_id) REFERENCES menu_items(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_oi_qty CHECK (qty > 0),
    CONSTRAINT chk_oi_price CHECK (unit_price_paise > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS order_status_history (
    id          BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    order_id    BIGINT NOT NULL,
    from_status VARCHAR(32) NULL,
    to_status   VARCHAR(32) NOT NULL,
    actor_id    BIGINT NULL,
    reason      TEXT NULL,
    source      VARCHAR(32) NOT NULL DEFAULT 'ONLINE',
    created_at  VARCHAR(32) NOT NULL DEFAULT '',
    KEY idx_order_status_history_order_created (order_id, created_at),
    KEY idx_osh_actor (actor_id),
    CONSTRAINT fk_osh_order FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_osh_actor FOREIGN KEY (actor_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_osh_from CHECK (
        from_status IS NULL OR from_status IN (
            'PLACED', 'SLOT_HELD', 'CONFIRMED', 'PREPARING', 'READY', 'COLLECTED', 'CANCELLED', 'NO_SHOW_FLAGGED', 'WASTED'
        )
    ),
    CONSTRAINT chk_osh_to CHECK (
        to_status IN (
            'PLACED', 'SLOT_HELD', 'CONFIRMED', 'PREPARING', 'READY', 'COLLECTED', 'CANCELLED', 'NO_SHOW_FLAGGED', 'WASTED'
        )
    ),
    CONSTRAINT chk_osh_source CHECK (source IN ('ONLINE', 'OFFLINE_SYNC'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS inventory_reservations (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    order_id        BIGINT NOT NULL,
    menu_item_id    BIGINT NOT NULL,
    quantity        INT NOT NULL,
    status          VARCHAR(16) NOT NULL,
    expires_at      VARCHAR(32) NOT NULL,
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    updated_at      VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_inv_res_order_item (order_id, menu_item_id),
    KEY idx_inv_res_expires_status (expires_at, status),
    KEY idx_inv_res_menu_item (menu_item_id),
    CONSTRAINT fk_ir_order FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_ir_item FOREIGN KEY (menu_item_id) REFERENCES menu_items(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_ir_qty CHECK (quantity > 0),
    CONSTRAINT chk_ir_status CHECK (status IN ('RESERVED', 'CONSUMED', 'RELEASED', 'EXPIRED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS slot_reservations (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    order_id        BIGINT NOT NULL,
    slot_id         BIGINT NOT NULL,
    status          VARCHAR(16) NOT NULL,
    expires_at      VARCHAR(32) NOT NULL,
    idempotency_key VARCHAR(255) NOT NULL,
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    updated_at      VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_slot_res_order_id (order_id),
    UNIQUE KEY uq_slot_res_idempotency_key (idempotency_key),
    KEY idx_slot_res_slot_status (slot_id, status),
    KEY idx_slot_res_expires_status (expires_at, status),
    CONSTRAINT fk_sr_order FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_sr_slot FOREIGN KEY (slot_id) REFERENCES pickup_slots(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_sr_status CHECK (status IN ('HELD', 'CONFIRMED', 'RELEASED', 'EXPIRED', 'COLLECTED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE E (REMAINING): KITCHEN WORKLOAD AND CAPACITY MANAGEMENT
-- ============================================================================

CREATE TABLE IF NOT EXISTS slot_workload (
    id                      BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    slot_id                 BIGINT NOT NULL,
    prep_workload_sec       INT NOT NULL DEFAULT 0,
    counter_workload_sec    INT NOT NULL DEFAULT 0,
    updated_at              VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_slot_workload_slot_id (slot_id),
    CONSTRAINT fk_sw_slot FOREIGN KEY (slot_id) REFERENCES pickup_slots(id) ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT chk_sw_prep CHECK (prep_workload_sec >= 0),
    CONSTRAINT chk_sw_counter CHECK (counter_workload_sec >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS slot_station_workload (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    slot_id         BIGINT NOT NULL,
    station_id      BIGINT NOT NULL,
    workload_sec    INT NOT NULL DEFAULT 0,
    capacity_sec    INT NOT NULL,
    updated_at      VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_ssw_slot_station (slot_id, station_id),
    KEY idx_ssw_station (station_id),
    CONSTRAINT fk_ssw_slot FOREIGN KEY (slot_id) REFERENCES pickup_slots(id) ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT fk_ssw_station FOREIGN KEY (station_id) REFERENCES kitchen_stations(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_ssw_workload CHECK (workload_sec >= 0 AND workload_sec <= capacity_sec),
    CONSTRAINT chk_ssw_cap CHECK (capacity_sec > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS window_station_workload (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    service_date    VARCHAR(10) NOT NULL,
    starts_at       VARCHAR(32) NOT NULL,
    ends_at         VARCHAR(32) NOT NULL,
    station_id      BIGINT NOT NULL,
    workload_sec    INT NOT NULL DEFAULT 0,
    capacity_sec    INT NOT NULL,
    updated_at      VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_wsw_date_start_station (service_date, starts_at, station_id),
    KEY idx_wsw_station (station_id),
    CONSTRAINT fk_wsw_station FOREIGN KEY (station_id) REFERENCES kitchen_stations(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_wsw_date CHECK (CHAR_LENGTH(service_date) = 10),
    CONSTRAINT chk_wsw_ends CHECK (ends_at > starts_at),
    CONSTRAINT chk_wsw_workload CHECK (workload_sec >= 0 AND workload_sec <= capacity_sec),
    CONSTRAINT chk_wsw_cap CHECK (capacity_sec > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS station_assignments (
    id                      BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    order_item_id           BIGINT NOT NULL,
    station_id              BIGINT NOT NULL,
    assigned_workload_sec   INT NOT NULL,
    status                  VARCHAR(16) NOT NULL,
    created_at              VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_sa_item_station (order_item_id, station_id),
    KEY idx_sa_station (station_id),
    CONSTRAINT fk_sa_order_item FOREIGN KEY (order_item_id) REFERENCES order_items(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_sa_station FOREIGN KEY (station_id) REFERENCES kitchen_stations(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_sa_workload CHECK (assigned_workload_sec >= 0),
    CONSTRAINT chk_sa_status CHECK (status IN ('PENDING', 'IN_PROGRESS', 'COMPLETED', 'CANCELLED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS preparation_batches (
    id                  BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    station_id          BIGINT NOT NULL,
    slot_id             BIGINT NOT NULL,
    status              VARCHAR(16) NOT NULL,
    planned_start_at    VARCHAR(32) NOT NULL,
    planned_end_at      VARCHAR(32) NOT NULL,
    created_at          VARCHAR(32) NOT NULL DEFAULT '',
    KEY idx_prep_batches_slot_station (slot_id, station_id, status),
    KEY idx_prep_batches_station (station_id),
    CONSTRAINT fk_pb_station FOREIGN KEY (station_id) REFERENCES kitchen_stations(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_pb_slot FOREIGN KEY (slot_id) REFERENCES pickup_slots(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_pb_status CHECK (status IN ('PLANNED', 'PREPARING', 'READY', 'COMPLETED', 'CANCELLED')),
    CONSTRAINT chk_pb_end CHECK (planned_end_at >= planned_start_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS workload_reservations (
    id                      BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    order_id                BIGINT NOT NULL,
    slot_id                 BIGINT NOT NULL,
    station_id              BIGINT NOT NULL,
    workload_sec            INT NOT NULL,
    counter_workload_sec    INT NOT NULL DEFAULT 0,
    status                  VARCHAR(16) NOT NULL,
    created_at              VARCHAR(32) NOT NULL DEFAULT '',
    released_at             VARCHAR(32) NULL,
    UNIQUE KEY uq_wr_order_slot_station (order_id, slot_id, station_id),
    KEY idx_workload_res_slot_station (slot_id, station_id, status),
    KEY idx_wr_station (station_id),
    CONSTRAINT fk_wr_order FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_wr_slot FOREIGN KEY (slot_id) REFERENCES pickup_slots(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_wr_station FOREIGN KEY (station_id) REFERENCES kitchen_stations(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_wr_workload CHECK (workload_sec >= 0),
    CONSTRAINT chk_wr_counter CHECK (counter_workload_sec >= 0),
    CONSTRAINT chk_wr_status CHECK (status IN ('RESERVED', 'CONFIRMED', 'CONSUMED', 'RELEASED', 'EXPIRED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE G: PAYMENTS AND REFUNDS
-- ============================================================================

CREATE TABLE IF NOT EXISTS payments (
    id                      BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    order_id                BIGINT NOT NULL,
    amount_paise            BIGINT NOT NULL,
    provider                VARCHAR(16) NOT NULL DEFAULT 'MOCK',
    status                  VARCHAR(32) NOT NULL,
    idempotency_key         VARCHAR(255) NOT NULL,
    callback_ref            VARCHAR(255) NULL,
    created_at              VARCHAR(32) NOT NULL DEFAULT '',
    updated_at              VARCHAR(32) NOT NULL DEFAULT '',
    active_paid_order_id    BIGINT GENERATED ALWAYS AS (
        CASE WHEN status IN ('SUCCEEDED', 'REFUNDED', 'PARTIALLY_REFUNDED') THEN order_id ELSE NULL END
    ) VIRTUAL,
    UNIQUE KEY uq_payments_idempotency_key (idempotency_key),
    UNIQUE KEY uq_payments_callback_ref (callback_ref),
    UNIQUE KEY uq_payments_order_succeeded (active_paid_order_id),
    KEY idx_payments_order_id (order_id),
    CONSTRAINT fk_payments_order FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_payments_amt CHECK (amount_paise > 0),
    CONSTRAINT chk_payments_provider CHECK (provider = 'MOCK'),
    CONSTRAINT chk_payments_status CHECK (status IN ('PENDING', 'SUCCEEDED', 'FAILED', 'REFUNDED', 'PARTIALLY_REFUNDED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS refunds (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    payment_id      BIGINT NOT NULL,
    order_id        BIGINT NOT NULL,
    amount_paise    BIGINT NOT NULL,
    reason          VARCHAR(255) NOT NULL,
    status          VARCHAR(16) NOT NULL,
    idempotency_key VARCHAR(255) NOT NULL,
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    processed_at    VARCHAR(32) NULL,
    UNIQUE KEY uq_refunds_idempotency_key (idempotency_key),
    UNIQUE KEY uq_refunds_order_reason (order_id, reason),
    KEY idx_refunds_payment (payment_id),
    CONSTRAINT fk_refunds_payment FOREIGN KEY (payment_id) REFERENCES payments(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_refunds_order FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_refunds_amt CHECK (amount_paise > 0),
    CONSTRAINT chk_refunds_status CHECK (status IN ('PENDING', 'PROCESSED', 'FAILED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE H: TOKEN AND QR MANAGEMENT
-- ============================================================================

CREATE TABLE IF NOT EXISTS tokens (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    order_id        BIGINT NOT NULL,
    token_no        INT NOT NULL,
    service_date    VARCHAR(10) NOT NULL,
    lane            VARCHAR(16) NOT NULL,
    qr_secret_hash  VARCHAR(128) NOT NULL,
    status          VARCHAR(16) NOT NULL,
    collected_by    BIGINT NULL,
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    collected_at    VARCHAR(32) NULL,
    UNIQUE KEY uq_tokens_order_id (order_id),
    UNIQUE KEY uq_tokens_qr_hash (qr_secret_hash),
    UNIQUE KEY uq_tokens_date_lane_no (service_date, lane, token_no),
    KEY idx_tokens_collected_by (collected_by),
    CONSTRAINT fk_tokens_order FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_tokens_collector FOREIGN KEY (collected_by) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_tokens_no CHECK (token_no > 0),
    CONSTRAINT chk_tokens_date CHECK (CHAR_LENGTH(service_date) = 10),
    CONSTRAINT chk_tokens_lane CHECK (lane IN ('STUDENT', 'STAFF', 'OFFLINE')),
    CONSTRAINT chk_tokens_status CHECK (status IN ('ACTIVE', 'COLLECTED', 'CANCELLED', 'EXPIRED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE I: NO-SHOW MANAGEMENT
-- ============================================================================

CREATE TABLE IF NOT EXISTS no_show_records (
    id                  BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    order_id            BIGINT NOT NULL,
    user_id             BIGINT NOT NULL,
    scheduled_pickup_at VARCHAR(32) NOT NULL,
    grace_deadline_at   VARCHAR(32) NOT NULL,
    detected_at         VARCHAR(32) NOT NULL,
    status              VARCHAR(16) NOT NULL,
    reliability_impact  INT NOT NULL DEFAULT 0,
    resolution          TEXT NULL,
    created_at          VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_no_show_order_id (order_id),
    KEY idx_no_show_user_created (user_id, created_at DESC),
    CONSTRAINT fk_ns_order FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_ns_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_ns_grace CHECK (grace_deadline_at >= scheduled_pickup_at),
    CONSTRAINT chk_ns_detected CHECK (detected_at >= grace_deadline_at),
    CONSTRAINT chk_ns_status CHECK (status IN ('FLAGGED', 'RESCUED', 'WASTED', 'EXCUSED')),
    CONSTRAINT chk_ns_impact CHECK (reliability_impact <= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE J: FOOD RESCUE SYSTEM
-- ============================================================================

CREATE TABLE IF NOT EXISTS rescue_offers (
    id                      BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    order_item_id           BIGINT NOT NULL,
    item_name               VARCHAR(255) NOT NULL,
    qty                     INT NOT NULL,
    price_paise             BIGINT NOT NULL,
    safe_until              VARCHAR(32) NOT NULL,
    expires_at              VARCHAR(32) NOT NULL,
    status                  VARCHAR(16) NOT NULL,
    claimed_by              BIGINT NULL,
    created_at              VARCHAR(32) NOT NULL DEFAULT '',
    active_order_item_id    BIGINT GENERATED ALWAYS AS (
        CASE WHEN status IN ('OPEN', 'CLAIMED') THEN order_item_id ELSE NULL END
    ) VIRTUAL,
    UNIQUE KEY uq_rescue_offer_active_item (active_order_item_id),
    KEY idx_rescue_offers_status_expires (status, expires_at),
    KEY idx_rescue_offers_order_item (order_item_id),
    KEY idx_rescue_offers_claimed_by (claimed_by),
    CONSTRAINT fk_ro_order_item FOREIGN KEY (order_item_id) REFERENCES order_items(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_ro_claimed_by FOREIGN KEY (claimed_by) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_ro_qty CHECK (qty > 0),
    CONSTRAINT chk_ro_price CHECK (price_paise >= 0),
    CONSTRAINT chk_ro_exp CHECK (expires_at <= safe_until),
    CONSTRAINT chk_ro_status CHECK (status IN ('OPEN', 'CLAIMED', 'EXPIRED', 'WITHDRAWN'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS rescue_claims (
    id          BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    offer_id    BIGINT NOT NULL,
    user_id     BIGINT NOT NULL,
    claimed_at  VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_rescue_claims_offer_id (offer_id),
    KEY idx_rescue_claims_user (user_id),
    CONSTRAINT fk_rc_offer FOREIGN KEY (offer_id) REFERENCES rescue_offers(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_rc_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE K: BITA INTELLIGENT SCHEDULING
-- ============================================================================

CREATE TABLE IF NOT EXISTS bita_decision_logs (
    id                          BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id                     BIGINT NOT NULL,
    order_id                    BIGINT NOT NULL,
    slack_min                   DOUBLE NOT NULL,
    base_priority               DOUBLE NOT NULL,
    urgency_boost               DOUBLE NOT NULL,
    reliability_adjustment      DOUBLE NOT NULL DEFAULT 0.0,
    reliability_score_snapshot  INT NULL,
    aging_adjustment            DOUBLE NOT NULL,
    final_priority              DOUBLE NOT NULL,
    feasible                    TINYINT NOT NULL,
    selected_slot_id            BIGINT NULL,
    candidate_slots_json        LONGTEXT NULL,
    reasoning                   TEXT NOT NULL,
    decided_at                  VARCHAR(32) NOT NULL DEFAULT '',
    KEY idx_bita_logs_user_decided (user_id, decided_at),
    KEY idx_bita_logs_slot_decided (selected_slot_id, decided_at DESC),
    KEY idx_bita_logs_order (order_id),
    CONSTRAINT fk_bita_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_bita_order FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_bita_slot FOREIGN KEY (selected_slot_id) REFERENCES pickup_slots(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_bita_rel_snap CHECK (
        reliability_score_snapshot IS NULL OR (reliability_score_snapshot >= 0 AND reliability_score_snapshot <= 100)
    ),
    CONSTRAINT chk_bita_feasible CHECK (feasible IN (0, 1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS break_periods (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    name            VARCHAR(255) NOT NULL,
    service_date    VARCHAR(10) NOT NULL,
    starts_at       VARCHAR(32) NOT NULL,
    ends_at         VARCHAR(32) NOT NULL,
    target_role     VARCHAR(16) NOT NULL,
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    KEY idx_break_periods_date_role (service_date, target_role, starts_at),
    CONSTRAINT chk_bp_date CHECK (CHAR_LENGTH(service_date) = 10),
    CONSTRAINT chk_bp_ends CHECK (ends_at > starts_at),
    CONSTRAINT chk_bp_role CHECK (target_role IN ('STUDENT', 'STAFF', 'ALL'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS timetable_entries (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    day_of_week     TINYINT NOT NULL,
    course_code     VARCHAR(64) NOT NULL,
    starts_at_local VARCHAR(16) NOT NULL,
    ends_at_local   VARCHAR(16) NOT NULL,
    building        VARCHAR(128) NULL,
    is_active       TINYINT NOT NULL DEFAULT 1,
    block_type      VARCHAR(16) NOT NULL DEFAULT 'CLASS',
    walk_minutes    INT NOT NULL DEFAULT 5,
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    updated_at      VARCHAR(32) NULL,
    KEY idx_timetable_user_dow (user_id, day_of_week, is_active, starts_at_local),
    CONSTRAINT fk_tt_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT chk_tt_dow CHECK (day_of_week BETWEEN 0 AND 6),
    CONSTRAINT chk_tt_ends CHECK (ends_at_local > starts_at_local),
    CONSTRAINT chk_tt_active CHECK (is_active IN (0, 1)),
    CONSTRAINT chk_tt_block CHECK (block_type IN ('CLASS', 'BREAK')),
    CONSTRAINT chk_tt_walk CHECK (walk_minutes >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS scheduling_rules (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    rule_name       VARCHAR(128) NOT NULL,
    weight          DOUBLE NOT NULL,
    parameters_json LONGTEXT NOT NULL,
    is_active       TINYINT NOT NULL DEFAULT 1,
    updated_at      VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_scheduling_rules_name (rule_name),
    CONSTRAINT chk_sr_active CHECK (is_active IN (0, 1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE L: GEMINI AI ASSISTANT
-- ============================================================================

CREATE TABLE IF NOT EXISTS ai_conversations (
    id                  BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id             BIGINT NOT NULL,
    session_reference   VARCHAR(255) NOT NULL,
    created_at          VARCHAR(32) NOT NULL DEFAULT '',
    updated_at          VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_ai_conv_session_ref (session_reference),
    KEY idx_ai_conv_user_updated (user_id, updated_at DESC),
    CONSTRAINT fk_ai_conv_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS ai_messages (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    conversation_id BIGINT NOT NULL,
    sender_type     VARCHAR(16) NOT NULL,
    message         LONGTEXT NOT NULL,
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    KEY idx_ai_messages_conv (conversation_id),
    CONSTRAINT fk_ai_msg_conv FOREIGN KEY (conversation_id) REFERENCES ai_conversations(id) ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT chk_ai_msg_sender CHECK (sender_type IN ('USER', 'ASSISTANT', 'SYSTEM'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS ai_pending_actions (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    conversation_id BIGINT NULL,
    tool            VARCHAR(128) NOT NULL,
    args_json       LONGTEXT NOT NULL,
    status          VARCHAR(16) NOT NULL,
    expires_at      VARCHAR(32) NOT NULL,
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    confirmed_at    VARCHAR(32) NULL,
    executed_at     VARCHAR(32) NULL,
    KEY idx_ai_pending_user_status (user_id, status, expires_at),
    KEY idx_ai_pending_conv_status (conversation_id, status, expires_at),
    CONSTRAINT fk_apa_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_apa_conv FOREIGN KEY (conversation_id) REFERENCES ai_conversations(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_apa_status CHECK (status IN ('PENDING', 'CONFIRMED', 'CANCELLED', 'EXPIRED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS ai_action_logs (
    id                          BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    pending_action_id           BIGINT NOT NULL,
    action                      VARCHAR(128) NOT NULL,
    result_status               VARCHAR(16) NOT NULL,
    result_json                 LONGTEXT NOT NULL,
    created_at                  VARCHAR(32) NOT NULL DEFAULT '',
    success_pending_action_id   BIGINT GENERATED ALWAYS AS (
        CASE WHEN result_status = 'SUCCESS' THEN pending_action_id ELSE NULL END
    ) VIRTUAL,
    UNIQUE KEY uq_ai_action_success (success_pending_action_id),
    KEY idx_ai_action_logs_pa (pending_action_id),
    CONSTRAINT fk_aal_pa FOREIGN KEY (pending_action_id) REFERENCES ai_pending_actions(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_aal_status CHECK (result_status IN ('SUCCESS', 'DENIED', 'EXPIRED', 'FAILED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE M: NOTIFICATIONS
-- ============================================================================

CREATE TABLE IF NOT EXISTS notifications (
    id                  BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id             BIGINT NOT NULL,
    notification_type   VARCHAR(32) NOT NULL,
    title               VARCHAR(255) NOT NULL,
    message             TEXT NOT NULL,
    reference_type      VARCHAR(64) NULL,
    reference_id        BIGINT NULL,
    is_read             TINYINT NOT NULL DEFAULT 0,
    created_at          VARCHAR(32) NOT NULL DEFAULT '',
    read_at             VARCHAR(32) NULL,
    KEY idx_notifications_user_read_created (user_id, is_read, created_at DESC),
    CONSTRAINT fk_notif_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT chk_notif_type CHECK (
        notification_type IN (
            'ORDER_CONFIRMED', 'PICKUP_REMINDER', 'ORDER_READY', 'ORDER_CANCELLED',
            'REFUND_UPDATE', 'RESCUE_OFFER', 'NO_SHOW_ALERT', 'AI_SERVICE_UPDATE', 'SYSTEM'
        )
    ),
    CONSTRAINT chk_notif_read CHECK (is_read IN (0, 1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE N: FEEDBACK AND COMPLAINTS
-- ============================================================================

CREATE TABLE IF NOT EXISTS feedback (
    id          BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id     BIGINT NOT NULL,
    order_id    BIGINT NOT NULL,
    rating      TINYINT NOT NULL,
    comments    TEXT NULL,
    created_at  VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_feedback_order_id (order_id),
    KEY idx_feedback_user (user_id),
    CONSTRAINT fk_fb_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_fb_order FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_fb_rating CHECK (rating BETWEEN 1 AND 5)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS complaints (
    id                  BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id             BIGINT NOT NULL,
    order_id            BIGINT NULL,
    category            VARCHAR(32) NOT NULL,
    description         TEXT NOT NULL,
    status              VARCHAR(16) NOT NULL DEFAULT 'OPEN',
    resolution          TEXT NULL,
    assigned_admin_id   BIGINT NULL,
    created_at          VARCHAR(32) NOT NULL DEFAULT '',
    updated_at          VARCHAR(32) NOT NULL DEFAULT '',
    KEY idx_complaints_status_admin (status, assigned_admin_id),
    KEY idx_complaints_user (user_id),
    KEY idx_complaints_order (order_id),
    KEY idx_complaints_admin (assigned_admin_id),
    CONSTRAINT fk_comp_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_comp_order FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_comp_admin FOREIGN KEY (assigned_admin_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_comp_cat CHECK (
        category IN ('FOOD_QUALITY', 'DELAY', 'WRONG_ITEM', 'PAYMENT', 'SLOT_ISSUE', 'STAFF_BEHAVIOR', 'OTHER')
    ),
    CONSTRAINT chk_comp_status CHECK (status IN ('OPEN', 'IN_REVIEW', 'RESOLVED', 'DISMISSED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE O: ADMIN CONFIGURATION AND AUDIT
-- ============================================================================

CREATE TABLE IF NOT EXISTS system_config (
    `key`       VARCHAR(128) NOT NULL PRIMARY KEY,
    `value`     VARCHAR(512) NOT NULL,
    updated_by  BIGINT NULL,
    updated_at  VARCHAR(32) NOT NULL DEFAULT '',
    KEY idx_system_config_updated_by (updated_by),
    CONSTRAINT fk_sc_updated_by FOREIGN KEY (updated_by) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_sc_key CHECK (CHAR_LENGTH(TRIM(`key`)) > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS audit_logs (
    id          BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    actor_id    BIGINT NULL,
    action      VARCHAR(128) NOT NULL,
    entity      VARCHAR(128) NOT NULL,
    entity_id   VARCHAR(128) NULL,
    before_json LONGTEXT NULL,
    after_json  LONGTEXT NULL,
    created_at  VARCHAR(32) NOT NULL DEFAULT '',
    KEY idx_audit_logs_actor_ts (actor_id, created_at),
    KEY idx_audit_logs_entity_ts (entity, entity_id, created_at DESC),
    KEY idx_audit_logs_created (created_at DESC, id DESC),
    CONSTRAINT fk_audit_actor FOREIGN KEY (actor_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- MODULE P: SIMULATION AND ANALYTICS
-- ============================================================================

CREATE TABLE IF NOT EXISTS simulation_runs (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    seed            INT NOT NULL,
    student_count   INT NOT NULL,
    parameters_json LONGTEXT NOT NULL,
    started_at      VARCHAR(32) NOT NULL DEFAULT '',
    completed_at    VARCHAR(32) NULL,
    status          VARCHAR(16) NOT NULL,
    CONSTRAINT chk_sim_run_count CHECK (student_count > 0),
    CONSTRAINT chk_sim_run_status CHECK (status IN ('RUNNING', 'COMPLETED', 'FAILED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS simulation_records (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    run_id          BIGINT NULL,
    `system`        VARCHAR(16) NOT NULL,
    metrics_json    LONGTEXT NOT NULL,
    label           VARCHAR(32) NOT NULL DEFAULT 'SIMULATED',
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    KEY idx_sim_rec_run (run_id),
    CONSTRAINT fk_sr_run FOREIGN KEY (run_id) REFERENCES simulation_runs(id) ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT chk_sim_rec_system CHECK (`system` IN ('BASELINE', 'SMART')),
    CONSTRAINT chk_sim_rec_label CHECK (label = 'SIMULATED')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- SCHEMA VERSION 8 ADDITIONS: MVP ALIGNMENT TABLES
-- ============================================================================

CREATE TABLE IF NOT EXISTS carts (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id         BIGINT NOT NULL,
    status          VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    updated_at      VARCHAR(32) NOT NULL DEFAULT '',
    active_user_id  BIGINT GENERATED ALWAYS AS (
        CASE WHEN status = 'ACTIVE' THEN user_id ELSE NULL END
    ) VIRTUAL,
    UNIQUE KEY uq_carts_one_active_per_user (active_user_id),
    KEY idx_carts_user (user_id),
    CONSTRAINT fk_carts_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT chk_carts_status CHECK (status IN ('ACTIVE', 'CHECKED_OUT', 'ABANDONED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS cart_items (
    id              BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    cart_id         BIGINT NOT NULL,
    menu_item_id    BIGINT NOT NULL,
    qty             INT NOT NULL,
    created_at      VARCHAR(32) NOT NULL DEFAULT '',
    updated_at      VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_cart_items_cart_menu (cart_id, menu_item_id),
    KEY idx_cart_items_cart_id (cart_id),
    KEY idx_cart_items_menu_item (menu_item_id),
    CONSTRAINT fk_ci_cart FOREIGN KEY (cart_id) REFERENCES carts(id) ON DELETE CASCADE ON UPDATE CASCADE,
    CONSTRAINT fk_ci_item FOREIGN KEY (menu_item_id) REFERENCES menu_items(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_ci_qty CHECK (qty > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS calendar_exceptions (
    id                  BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    exception_type      VARCHAR(32) NOT NULL,
    title               VARCHAR(255) NOT NULL,
    date_from           VARCHAR(10) NOT NULL,
    date_to             VARCHAR(10) NOT NULL,
    priority            INT NOT NULL DEFAULT 100,
    closed              TINYINT NOT NULL DEFAULT 0,
    break_pattern_json  LONGTEXT NULL,
    capacity_multiplier DOUBLE NOT NULL DEFAULT 1.0,
    version             INT NOT NULL DEFAULT 1,
    is_active           TINYINT NOT NULL DEFAULT 1,
    created_by          BIGINT NULL,
    created_at          VARCHAR(32) NOT NULL DEFAULT '',
    updated_at          VARCHAR(32) NOT NULL DEFAULT '',
    KEY idx_cal_exc_range_active (date_from, date_to, is_active, priority DESC, version DESC),
    KEY idx_cal_exc_created_by (created_by),
    CONSTRAINT fk_ce_created_by FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_ce_type CHECK (exception_type IN ('HOLIDAY', 'EXAM', 'HALF_DAY', 'EVENT', 'SPECIAL', 'CLOSURE')),
    CONSTRAINT chk_ce_title CHECK (CHAR_LENGTH(TRIM(title)) > 0),
    CONSTRAINT chk_ce_from CHECK (CHAR_LENGTH(date_from) = 10),
    CONSTRAINT chk_ce_to CHECK (CHAR_LENGTH(date_to) = 10 AND date_to >= date_from),
    CONSTRAINT chk_ce_closed CHECK (closed IN (0, 1)),
    CONSTRAINT chk_ce_mult CHECK (capacity_multiplier >= 0.0),
    CONSTRAINT chk_ce_ver CHECK (version >= 1),
    CONSTRAINT chk_ce_active CHECK (is_active IN (0, 1))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS reliability_events (
    id          BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
    user_id     BIGINT NOT NULL,
    order_id    BIGINT NULL,
    event_type  VARCHAR(32) NOT NULL,
    delta       INT NOT NULL,
    score_after INT NOT NULL,
    reason      TEXT NOT NULL,
    actor_id    BIGINT NULL,
    created_at  VARCHAR(32) NOT NULL DEFAULT '',
    KEY idx_reliability_events_user_ts (user_id, created_at DESC),
    KEY idx_re_order (order_id),
    KEY idx_re_actor (actor_id),
    CONSTRAINT fk_re_user FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_re_order FOREIGN KEY (order_id) REFERENCES orders(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT fk_re_actor FOREIGN KEY (actor_id) REFERENCES users(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT chk_re_type CHECK (event_type IN ('NO_SHOW', 'COLLECTED', 'ADMIN_ADJUST')),
    CONSTRAINT chk_re_score CHECK (score_after >= 0 AND score_after <= 100),
    CONSTRAINT chk_re_reason CHECK (CHAR_LENGTH(TRIM(reason)) > 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS offline_operations (
    op_id               VARCHAR(128) NOT NULL PRIMARY KEY,
    device_id           VARCHAR(128) NOT NULL,
    seq                 INT NOT NULL,
    op_type             VARCHAR(64) NOT NULL,
    payload_json        LONGTEXT NOT NULL,
    recorded_at_local   VARCHAR(32) NOT NULL,
    received_at         VARCHAR(32) NULL,
    status              VARCHAR(16) NOT NULL DEFAULT 'LOCAL',
    conflict_reason     TEXT NULL,
    created_at          VARCHAR(32) NOT NULL DEFAULT '',
    UNIQUE KEY uq_offline_ops_device_seq (device_id, seq),
    KEY idx_offline_ops_device_status (device_id, status),
    CONSTRAINT chk_oo_op_id CHECK (CHAR_LENGTH(TRIM(op_id)) > 0),
    CONSTRAINT chk_oo_device CHECK (CHAR_LENGTH(TRIM(device_id)) > 0),
    CONSTRAINT chk_oo_seq CHECK (seq >= 0),
    CONSTRAINT chk_oo_type CHECK (CHAR_LENGTH(TRIM(op_type)) > 0),
    CONSTRAINT chk_oo_status CHECK (status IN ('LOCAL', 'APPLIED', 'DUPLICATE', 'CONFLICT', 'REJECTED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ============================================================================
-- ANALYTICS VIEWS (12 VIEWS — CAMPUS LOCAL SERVICE_DATE ALIGNED)
-- ============================================================================

CREATE OR REPLACE VIEW v_daily_orders AS
SELECT
    COALESCE(
        ps.service_date,
        DATE_FORMAT(
            DATE_ADD(
                STR_TO_DATE(o.created_at, '%Y-%m-%dT%H:%i:%sZ'),
                INTERVAL COALESCE((SELECT CAST(`value` AS SIGNED) FROM system_config WHERE `key` = 'campus_utc_offset_min'), 330) MINUTE
            ),
            '%Y-%m-%d'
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
        DATE_FORMAT(
            DATE_ADD(
                STR_TO_DATE(o.created_at, '%Y-%m-%dT%H:%i:%sZ'),
                INTERVAL COALESCE((SELECT CAST(`value` AS SIGNED) FROM system_config WHERE `key` = 'campus_utc_offset_min'), 330) MINUTE
            ),
            '%Y-%m-%d'
        )
    ),
    o.lane;

CREATE OR REPLACE VIEW v_revenue_summaries AS
SELECT
    COALESCE(
        ps.service_date,
        DATE_FORMAT(
            DATE_ADD(
                STR_TO_DATE(p.created_at, '%Y-%m-%dT%H:%i:%sZ'),
                INTERVAL COALESCE((SELECT CAST(`value` AS SIGNED) FROM system_config WHERE `key` = 'campus_utc_offset_min'), 330) MINUTE
            ),
            '%Y-%m-%d'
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
        DATE_FORMAT(
            DATE_ADD(
                STR_TO_DATE(p.created_at, '%Y-%m-%dT%H:%i:%sZ'),
                INTERVAL COALESCE((SELECT CAST(`value` AS SIGNED) FROM system_config WHERE `key` = 'campus_utc_offset_min'), 330) MINUTE
            ),
            '%Y-%m-%d'
        )
    );

CREATE OR REPLACE VIEW v_order_status_summaries AS
SELECT
    status,
    lane,
    COUNT(*) AS order_count,
    SUM(total_paise) AS total_paise
FROM orders
GROUP BY status, lane;

CREATE OR REPLACE VIEW v_lane_utilization AS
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

CREATE OR REPLACE VIEW v_slot_occupancy AS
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
GROUP BY
    ps.id,
    ps.service_date,
    ps.lane,
    ps.starts_at,
    ps.ends_at,
    ps.capacity,
    ps.booked,
    ps.status;

CREATE OR REPLACE VIEW v_kitchen_workload AS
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

CREATE OR REPLACE VIEW v_shared_kitchen_workload AS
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

CREATE OR REPLACE VIEW v_inventory_availability AS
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

CREATE OR REPLACE VIEW v_food_rescue_performance AS
SELECT
    status,
    COUNT(*) AS offer_count,
    SUM(qty) AS total_units,
    SUM(price_paise * qty) AS total_value_paise
FROM rescue_offers
GROUP BY status;

CREATE OR REPLACE VIEW v_no_show_statistics AS
SELECT
    status,
    COUNT(*) AS record_count,
    SUM(reliability_impact) AS total_reliability_impact
FROM no_show_records
GROUP BY status;

CREATE OR REPLACE VIEW v_student_reliability AS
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

CREATE OR REPLACE VIEW v_simulation_comparisons AS
SELECT
    sr.id AS run_id,
    sr.seed,
    sr.student_count,
    sr.status AS run_status,
    rec.`system`,
    rec.label,
    CAST(JSON_UNQUOTE(JSON_EXTRACT(rec.metrics_json, '$.avg_wait_min')) AS DOUBLE) AS avg_wait_min,
    CAST(JSON_UNQUOTE(JSON_EXTRACT(rec.metrics_json, '$.avg_queue_len')) AS DOUBLE) AS avg_queue_len,
    CAST(JSON_UNQUOTE(JSON_EXTRACT(rec.metrics_json, '$.orders_per_min')) AS DOUBLE) AS orders_per_min,
    CAST(JSON_UNQUOTE(JSON_EXTRACT(rec.metrics_json, '$.food_waste_pct')) AS DOUBLE) AS food_waste_pct,
    CAST(JSON_UNQUOTE(JSON_EXTRACT(rec.metrics_json, '$.utilization_pct')) AS DOUBLE) AS utilization_pct,
    rec.created_at
FROM simulation_runs sr
JOIN simulation_records rec ON rec.run_id = sr.id
WHERE rec.label = 'SIMULATED';
