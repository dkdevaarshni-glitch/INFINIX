# SmartCanteen Data Dictionary

All 50 tables implemented in `database/schema.sql` (Schema Version 8; per-menu-item stock retained) and `database/migrations/` are documented below.
Conventions:
- Monetary columns ending in `_paise` store `INTEGER` paise (`1 INR = 100 paise`).
- Timestamps (`*_at`) use UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`).
- `service_date` stores local campus date (`YYYY-MM-DD`).

---

## 0. Schema Versioning

### `schema_migrations`
- **Purpose**: Tracks applied SQL migration scripts and checksums.
- **Columns**:
  - `version` (`INTEGER`, PK, NOT NULL)
  - `name` (`TEXT`, UNIQUE, NOT NULL)
  - `checksum` (`TEXT`, NOT NULL) — SHA-256 hex digest of migration file
  - `applied_at` (`TEXT`, NOT NULL, DEFAULT UTC now)

---

## Module A: Authentication & User Management

### `users`
- **Purpose**: Core user accounts and roles.
- **Columns**:
  - `id` (`INTEGER`, PK AUTOINCREMENT)
  - `email` (`TEXT`, UNIQUE `COLLATE NOCASE`, NOT NULL, `CHECK (length(trim(email)) >= 5 AND instr(email, '@') > 1)`)
  - `password_hash` (`TEXT`, NOT NULL, `CHECK (length(password_hash) >= 20)`) — bcrypt hash
  - `name` (`TEXT`, NOT NULL, `CHECK (length(trim(name)) > 0)`)
  - `role` (`TEXT`, NOT NULL, `CHECK (role IN ('STUDENT', 'STAFF', 'KITCHEN', 'ADMIN'))`)
  - `is_active` (`INTEGER`, NOT NULL, DEFAULT `1`, `CHECK (is_active IN (0, 1))`)
  - `email_verified` (`INTEGER`, NOT NULL, DEFAULT `0`, `CHECK (email_verified IN (0, 1))`)
  - `created_at` (`TEXT`, NOT NULL, DEFAULT UTC now)
  - `updated_at` (`TEXT`, NOT NULL, DEFAULT UTC now)
  - `last_login_at` (`TEXT`, NULL)
- **Relationships**: Parent of `user_reliability`, `user_sessions`, `password_reset_tokens`, `orders`, `notifications`, `feedback`, `complaints`, `ai_conversations`, `ai_pending_actions`, `rescue_claims`, `timetable_entries`, `no_show_records`, `bita_decision_logs`.

### `user_reliability`
- **Purpose**: Tracks per-user reliability score `[0, 100]` used by BITA and no-show policies.
- **Columns**:
  - `id` (`INTEGER`, PK AUTOINCREMENT)
  - `user_id` (`INTEGER`, UNIQUE, NOT NULL, FK -> `users(id)` `ON DELETE RESTRICT ON UPDATE CASCADE`)
  - `score` (`INTEGER`, NOT NULL, DEFAULT `100`, `CHECK (score >= 0 AND score <= 100)`)
  - `updated_at` (`TEXT`, NOT NULL, DEFAULT UTC now)

### `user_sessions`
- **Purpose**: Stores hashed refresh-token JTIs for JWT session revocation without storing secrets.
- **Columns**: `id` (PK), `user_id` (FK -> `users(id)` `ON DELETE CASCADE`), `token_jti_hash` (UNIQUE, NOT NULL), `expires_at` (NOT NULL), `revoked_at` (NULL), `user_agent` (NULL), `ip_address` (NULL), `created_at` (NOT NULL).

### `password_reset_tokens`
- **Purpose**: Single-use hashed password reset tokens.
- **Columns**: `id` (PK), `user_id` (FK -> `users(id)` `ON DELETE CASCADE`), `token_hash` (UNIQUE, NOT NULL), `expires_at` (NOT NULL), `used_at` (NULL), `created_at` (NOT NULL).

### `role_audit_history`
- **Purpose**: Immutable record of user role changes.
- **Columns**: `id` (PK), `user_id` (FK -> `users(id)` `RESTRICT`), `old_role` (NOT NULL, role CHECK), `new_role` (NOT NULL, role CHECK), `changed_by` (FK -> `users(id)` `RESTRICT`, NULL), `reason` (NULL), `created_at` (NOT NULL).
- **Triggers**: `trg_role_audit_no_update`, `trg_role_audit_no_delete` enforce append-only immutability.

---

## Module B: Menu Management

### `menu_categories`
- **Purpose**: Logical menu groupings and display ordering.
- **Columns**: `id` (PK), `name` (UNIQUE, NOT NULL), `description` (NULL), `is_active` (DEFAULT `1`, `0/1`), `display_order` (DEFAULT `0`, `>= 0`), `created_at` (NOT NULL).

### `menu_items`
- **Purpose**: Canteen food/beverage catalog with pricing, prep time, and food-safety hold limits.
- **Columns**:
  - `id` (`INTEGER`, PK AUTOINCREMENT)
  - `category_id` (`INTEGER`, NOT NULL, FK -> `menu_categories(id)` `RESTRICT`)
  - `name` (`TEXT`, UNIQUE, NOT NULL)
  - `description` (`TEXT`, NULL)
  - `price_paise` (`INTEGER`, NOT NULL, `CHECK (price_paise > 0)`)
  - `image_url` (`TEXT`, NULL)
  - `prep_elapsed_sec` (`INTEGER`, NOT NULL, `CHECK (prep_elapsed_sec >= 0)`)
  - `cook_to_order` (`INTEGER`, NOT NULL, DEFAULT `0`, `CHECK (cook_to_order IN (0, 1))`)
  - `max_hold_minutes` (`INTEGER`, NOT NULL, `CHECK (max_hold_minutes > 0)`)
  - `is_available` (`INTEGER`, NOT NULL, DEFAULT `1`, `CHECK (is_available IN (0, 1))`)
  - `created_at`, `updated_at` (`TEXT`, NOT NULL)

### `menu_item_resource_requirements`
- **Purpose**: Station-level kitchen and counter workload requirements per menu item.
- **Columns**: `id` (PK), `menu_item_id` (FK -> `menu_items(id)` `CASCADE`), `station_name` (FK -> `kitchen_stations(station_name)` `RESTRICT`), `workload_sec_per_unit` (`>= 0`), `counter_workload_sec_per_order` (DEFAULT `0`, `>= 0`).
- **Constraints**: `UNIQUE (menu_item_id, station_name)`.

---

## Module C: Inventory Management

### `inventory`
- **Purpose**: Authoritative current stock (`on_hand`) and held stock (`reserved`) per item.
- **Columns**:
  - `menu_item_id` (`INTEGER`, PK, FK -> `menu_items(id)` `RESTRICT`)
  - `on_hand` (`INTEGER`, NOT NULL, DEFAULT `0`, `CHECK (on_hand >= 0)`)
  - `reserved` (`INTEGER`, NOT NULL, DEFAULT `0`, `CHECK (reserved >= 0 AND reserved <= on_hand)`)
  - `updated_at` (`TEXT`, NOT NULL)

### `inventory_movements`
- **Purpose**: Append-only stock ledger recording restocks, holds, releases, consumptions, and waste.
- **Columns**: `id` (PK), `menu_item_id` (FK -> `menu_items(id)`), `movement_type` (`RESTOCK`, `RESERVE`, `RELEASE`, `CONSUME`, `EXPIRE_RELEASE`, `WASTE`, `ADJUSTMENT`, `RESCUE_RETURN`), `quantity` (`CHECK (quantity != 0)` — positive magnitude), `reference_type`, `reference_id`, `reason`, `actor_id` (FK -> `users(id)`), `created_at`.
- **Indexes**: `idx_inventory_movements_item_ts(menu_item_id, created_at)`.

### `inventory_reservations`
- **Purpose**: Per-order item stock reservations with expiration.
- **Columns**: `id` (PK), `order_id` (FK -> `orders(id)` `RESTRICT`), `menu_item_id` (FK -> `menu_items(id)` `RESTRICT`), `quantity` (`> 0`), `status` (`RESERVED`, `CONSUMED`, `RELEASED`, `EXPIRED`), `expires_at`, `created_at`, `updated_at`.
- **Constraints & Indexes**: `UNIQUE (order_id, menu_item_id)`, `idx_inv_res_expires_status(expires_at, status)`.

---

## Module D: Pickup-Slot Management

### `pickup_slots`
- **Purpose**: Discrete pickup time windows per service date and lane.
- **Columns**: `id` (PK), `service_date` (`length = 10`), `lane` (`STUDENT`, `STAFF`, `OFFLINE`), `starts_at`, `ends_at` (`ends_at > starts_at`), `duration_min` (`> 0`), `capacity` (`>= 0`), `booked` (`>= 0 AND <= capacity`), `is_exceptional_final` (`0/1`), `status` (`OPEN`, `CLOSED`), `created_at`.
- **Constraints & Indexes**: `UNIQUE (service_date, lane, starts_at)`, `UNIQUE (service_date, lane, starts_at)` (autoindex; redundant `idx_pickup_slots_date_lane` dropped in Migration 004).

### `slot_reservations`
- **Purpose**: Authoritative slot occupancy records linked 1-to-1 with an order.
- **Columns**: `id` (PK), `order_id` (UNIQUE FK -> `orders(id)`), `slot_id` (FK -> `pickup_slots(id)`), `status` (`HELD`, `CONFIRMED`, `RELEASED`, `EXPIRED`, `COLLECTED`), `expires_at`, `idempotency_key` (UNIQUE), `created_at`, `updated_at`.
- **Indexes**: `idx_slot_res_slot_status(slot_id, status)`, `idx_slot_res_expires_status(expires_at, status)`.

---

## Module E: Kitchen Workload & Capacity Management

### `kitchen_stations`
- **Purpose**: Physical kitchen stations (`TAWA`, `FRYER`, `BEVERAGE`, `COLD_FOOD`) and per-slot capacity.
- **Columns**: `id` (PK), `station_name` (UNIQUE), `capacity_sec` (`> 0`), `is_available` (`0/1`).

### `slot_workload`
- **Purpose**: Aggregate prep and counter handover workload per slot.
- **Columns**: `id` (PK), `slot_id` (UNIQUE FK -> `pickup_slots(id)` `CASCADE`), `prep_workload_sec` (`>= 0`), `counter_workload_sec` (`>= 0`), `updated_at`.

### `slot_station_workload`
- **Purpose**: Per-station parallel workload tracking for each pickup slot.
- **Columns**: `id` (PK), `slot_id` (FK `CASCADE`), `station_id` (FK `RESTRICT`), `workload_sec` (`0 <= workload_sec <= capacity_sec`), `capacity_sec` (`> 0`), `updated_at`.
- **Constraints**: `UNIQUE (slot_id, station_id)`.

### `window_station_workload`
- **Purpose**: Shared physical time-window kitchen station workload across all three lanes (`STUDENT`, `STAFF`, `OFFLINE`). Prevents combined lane bookings from exceeding physical station capacity.
- **Columns**: `id` (PK), `service_date` (`length = 10`), `starts_at`, `ends_at` (`> starts_at`), `station_id` (FK -> `kitchen_stations(id)` `RESTRICT`), `workload_sec` (`0 <= workload_sec <= capacity_sec`), `capacity_sec` (`> 0`), `updated_at`.
- **Constraints**: `UNIQUE (service_date, starts_at, station_id)`.

### `station_assignments`
- **Purpose**: Kitchen execution assignment per order item and station.
- **Columns**: `id` (PK), `order_item_id` (FK -> `order_items(id)`), `station_id` (FK -> `kitchen_stations(id)`), `assigned_workload_sec` (`>= 0`), `status` (`PENDING`, `IN_PROGRESS`, `COMPLETED`, `CANCELLED`), `created_at`.
- **Constraints**: `UNIQUE (order_item_id, station_id)`.

### `preparation_batches`
- **Purpose**: Planned/active batch cooking windows per station and slot.
- **Columns**: `id` (PK), `station_id` (FK), `slot_id` (FK), `status` (`PLANNED`, `PREPARING`, `READY`, `COMPLETED`, `CANCELLED`), `planned_start_at`, `planned_end_at` (`>= planned_start_at`), `created_at`.

### `workload_reservations`
- **Purpose**: Per-order, per-station workload holds enabling exact rollback on cancellation/expiry.
- **Columns**: `id` (PK), `order_id` (FK), `slot_id` (FK), `station_id` (FK), `workload_sec` (`>= 0`), `counter_workload_sec` (`>= 0`), `status` (`RESERVED`, `CONFIRMED`, `CONSUMED`, `RELEASED`, `EXPIRED`), `created_at`, `released_at`.
- **Constraints & Indexes**: `UNIQUE (order_id, slot_id, station_id)`, `idx_workload_res_slot_station(slot_id, station_id, status)`.

---

## Module F: Orders & Order History

### `orders`
- **Purpose**: Customer orders across STUDENT, STAFF, and OFFLINE lanes.
- **Columns**: `id` (PK), `user_id` (FK), `lane` (`STUDENT`, `STAFF`, `OFFLINE`), `status` (`PLACED`, `SLOT_HELD`, `CONFIRMED`, `PREPARING`, `READY`, `COLLECTED`, `CANCELLED`, `NO_SHOW_FLAGGED`, `WASTED`), `total_paise` (`>= 0`), `pickup_slot_id` (FK NULL), `idempotency_key` (UNIQUE), `booked_at` (NULL), `created_at`, `updated_at`.
- **Indexes**: `idx_orders_user_status(user_id, status)`, `idx_orders_user_created(user_id, created_at DESC)`, `idx_orders_slot_status(pickup_slot_id, status)` (replaced `idx_orders_pickup_slot` in Migration 004).
- **Triggers**: `trg_orders_status_transition` enforces valid forward/terminal state transitions.

### `order_items`
- **Purpose**: Line items with immutable price, name, and preparation snapshots.
- **Columns**: `id` (PK), `order_id` (FK), `menu_item_id` (FK), `item_name_snapshot`, `qty` (`> 0`), `unit_price_paise` (`> 0`), `preparation_snapshot_json`, `created_at`.
- **Indexes**: `idx_order_items_order_id(order_id)`.

### `order_status_history`
- **Purpose**: Complete audit trail of every order state change.
- **Columns**: `id` (PK), `order_id` (FK), `from_status` (NULL allowed for initial state), `to_status`, `actor_id` (FK NULL), `reason`, `source` (`ONLINE` / `OFFLINE_SYNC`, default `ONLINE`), `created_at`.
- **Indexes**: `idx_order_status_history_order_created(order_id, created_at)`.

---

## Module G: Payments & Refunds

### `payments`
- **Purpose**: Mock payment transactions per order.
- **Columns**: `id` (PK), `order_id` (FK), `amount_paise` (`> 0`), `provider` (DEFAULT `'MOCK'`, `CHECK (provider = 'MOCK')`), `status` (`PENDING`, `SUCCEEDED`, `FAILED`, `REFUNDED`, `PARTIALLY_REFUNDED`), `idempotency_key` (UNIQUE), `callback_ref`, `created_at`, `updated_at`.
- **Indexes**: `idx_payments_order_id(order_id)`, partial unique `uq_payments_order_succeeded(order_id) WHERE status IN ('SUCCEEDED', 'REFUNDED', 'PARTIALLY_REFUNDED')`, partial unique `uq_payments_callback_ref(callback_ref) WHERE callback_ref IS NOT NULL`.

### `refunds`
- **Purpose**: Refund records linked to payments and orders.
- **Columns**: `id` (PK), `payment_id` (FK), `order_id` (FK), `amount_paise` (`> 0`), `reason`, `status` (`PENDING`, `PROCESSED`, `FAILED`), `idempotency_key` (UNIQUE), `created_at`, `processed_at`.
- **Indexes & Triggers**: `uq_refunds_order_reason(order_id, reason)`; `trg_refunds_amount_cap` prevents cumulative refunds from exceeding `payments.amount_paise`.

---

## Module H: Token & QR Management

### `tokens`
- **Purpose**: Lane-separated pickup tokens and hashed QR verification credentials.
- **Columns**: `id` (PK), `order_id` (UNIQUE FK), `token_no` (`> 0`), `service_date`, `lane`, `qr_secret_hash` (UNIQUE), `status` (`ACTIVE`, `COLLECTED`, `CANCELLED`, `EXPIRED`), `collected_by` (FK NULL), `created_at`, `collected_at`.
- **Constraints**: `UNIQUE (service_date, lane, token_no)`.

---

## Module I: No-Show Management

### `no_show_records`
- **Purpose**: Grace-period-enforced no-show tracking and reliability penalties.
- **Columns**: `id` (PK), `order_id` (UNIQUE FK), `user_id` (FK), `scheduled_pickup_at`, `grace_deadline_at` (`>= scheduled_pickup_at`), `detected_at` (`>= grace_deadline_at`), `status` (`FLAGGED`, `RESCUED`, `WASTED`, `EXCUSED`), `reliability_impact` (`<= 0`), `resolution`, `created_at`.

---

## Module J: Food Rescue System

### `rescue_offers`
- **Purpose**: Discounted recovery offers bounded by expiry and food-safety deadlines.
- **Columns**: `id` (PK), `order_item_id` (FK), `item_name`, `qty` (`> 0`), `price_paise` (`>= 0`), `safe_until`, `expires_at` (`<= safe_until`), `status` (`OPEN`, `CLAIMED`, `EXPIRED`, `WITHDRAWN`), `claimed_by` (FK NULL), `created_at`.
- **Indexes**: `idx_rescue_offers_status_expires(status, expires_at)`, partial unique `uq_rescue_offer_active_item(order_item_id) WHERE status IN ('OPEN', 'CLAIMED')`.

### `rescue_claims`
- **Purpose**: Atomic single-winner claim ledger.
- **Columns**: `id` (PK), `offer_id` (UNIQUE FK -> `rescue_offers(id)`), `user_id` (FK -> `users(id)`), `claimed_at`.

---

## Module K: BITA Intelligent Scheduling

### `bita_decision_logs`
- **Purpose**: Persists computed BITA priority inputs, reliability adjustment & snapshot, feasibility, selected slot, candidate slots JSON, and explanation.
- **Columns**: `id` (PK), `user_id` (FK), `order_id` (FK), `slack_min` (`REAL`), `base_priority` (`REAL`), `urgency_boost` (`REAL`), `reliability_adjustment` (`REAL`, DEFAULT `0.0`), `reliability_score_snapshot` (`INTEGER`, `0..100` NULL), `aging_adjustment` (`REAL`), `final_priority` (`REAL`), `feasible` (`0/1`), `selected_slot_id` (FK NULL), `candidate_slots_json` (`TEXT` NULL), `reasoning`, `decided_at`.
- **Indexes**: `idx_bita_logs_user_decided(user_id, decided_at)`, `idx_bita_logs_slot_decided(selected_slot_id, decided_at DESC)`.

### `break_periods`
- **Purpose**: Campus break windows used for BITA slack calculations.
- **Columns**: `id` (PK), `name`, `service_date`, `starts_at`, `ends_at` (`> starts_at`), `target_role` (`STUDENT`, `STAFF`, `ALL`), `created_at`.
- **Indexes**: `idx_break_periods_date_role(service_date, target_role, starts_at)`.

### `timetable_entries`
- **Purpose**: User class schedules for break-aware pickup slack estimation.
- **Columns**: `id` (PK), `user_id` (FK `CASCADE`), `day_of_week` (`0..6`), `course_code`, `starts_at_local`, `ends_at_local` (`> starts_at_local`), `building`, `is_active` (`0/1`, DEFAULT `1`), `block_type` (`CLASS` / `BREAK`, DEFAULT `CLASS`), `walk_minutes` (`>= 0`, DEFAULT `5`), `created_at`, `updated_at` (NULL).
- **Indexes & Triggers**: `idx_timetable_user_dow(user_id, day_of_week, is_active, starts_at_local)`; `trg_timetable_no_overlap_insert`, `trg_timetable_no_overlap_update`.

### `scheduling_rules`
- **Purpose**: Dynamic BITA rule weights and JSON parameters.
- **Columns**: `id` (PK), `rule_name` (UNIQUE), `weight` (`REAL`), `parameters_json`, `is_active` (`0/1`), `updated_at`.

---

## Module L: Gemini AI Assistant

### `ai_conversations`
- **Purpose**: User AI chat sessions.
- **Columns**: `id` (PK), `user_id` (FK), `session_reference` (UNIQUE), `created_at`, `updated_at`.

### `ai_messages`
- **Purpose**: Chat turn transcript (`USER`, `ASSISTANT`, `SYSTEM`).
- **Columns**: `id` (PK), `conversation_id` (FK `CASCADE`), `sender_type`, `message`, `created_at`.

### `ai_pending_actions`
- **Purpose**: Staged AI tool calls requiring explicit user confirmation before execution.
- **Columns**: `id` (PK), `user_id` (FK), `conversation_id` (INTEGER NULL, FK -> `ai_conversations(id)` `ON DELETE RESTRICT ON UPDATE CASCADE`), `tool`, `args_json`, `status` (`PENDING`, `CONFIRMED`, `CANCELLED`, `EXPIRED`), `expires_at`, `created_at`, `confirmed_at`, `executed_at`.
- **Indexes**: `idx_ai_pending_user_status(user_id, status, expires_at)`, `idx_ai_pending_conv_status(conversation_id, status, created_at DESC)`.

### `ai_action_logs`
- **Purpose**: Execution audit log preventing replay of confirmed AI actions.
- **Columns**: `id` (PK), `pending_action_id` (FK), `action`, `result_status` (`SUCCESS`, `DENIED`, `EXPIRED`, `FAILED`), `result_json`, `created_at`.
- **Indexes**: `uq_ai_action_success(pending_action_id) WHERE result_status = 'SUCCESS'`.

---

## Module M: Notifications

### `notifications`
- **Purpose**: User-facing alerts across order, payment, rescue, no-show, and AI workflows.
- **Columns**: `id` (PK), `user_id` (FK `CASCADE`), `notification_type`, `title`, `message`, `reference_type`, `reference_id`, `is_read` (`0/1`), `created_at`, `read_at`.
- **Indexes**: `idx_notifications_user_read_created(user_id, is_read, created_at DESC)`.

---

## Module N: Feedback & Complaints

### `feedback`
- **Purpose**: Post-order 1–5 rating and comments.
- **Columns**: `id` (PK), `user_id` (FK), `order_id` (UNIQUE FK), `rating` (`1..5`), `comments`, `created_at`.

### `complaints`
- **Purpose**: Categorized support tickets assignable to an admin.
- **Columns**: `id` (PK), `user_id` (FK), `order_id` (FK NULL), `category`, `description`, `status` (`OPEN`, `IN_REVIEW`, `RESOLVED`, `DISMISSED`), `resolution`, `assigned_admin_id` (FK NULL), `created_at`, `updated_at`.

---

## Module O: Admin Configuration & Audit

### `system_config`
- **Purpose**: Runtime operational parameters (`slot_minutes`, counter counts, handover times, `offline_pct`, `grace_min`, `prep_capacity_min`, `counter_capacity_sec`, `campus_utc_offset_min`).
- **Columns**: `key` (PK), `value`, `updated_by` (FK -> `users(id)` NULL), `updated_at`.
- **Triggers**: `trg_system_config_validate_insert`, `trg_system_config_validate_update`.

### `audit_logs`
- **Purpose**: Strictly append-only security and operational audit trail.
- **Columns**: `id` (PK), `actor_id` (FK NULL), `action`, `entity`, `entity_id`, `before_json`, `after_json`, `created_at`.
- **Indexes & Triggers**: `idx_audit_logs_actor_ts(actor_id, created_at)`, `idx_audit_logs_entity_ts(entity, entity_id, created_at DESC)`; `trg_audit_logs_no_update`, `trg_audit_logs_no_delete`.

---

## Module P: Simulation & Analytics

### `simulation_runs`
- **Purpose**: Metadata for seeded simulation batches.
- **Columns**: `id` (PK), `seed`, `student_count` (`> 0`), `parameters_json`, `started_at`, `completed_at`, `status` (`RUNNING`, `COMPLETED`, `FAILED`).

### `simulation_records`
- **Purpose**: Stores `BASELINE` and `SMART` metrics strictly tagged `label = 'SIMULATED'`.
- **Columns**: `id` (PK), `run_id` (FK `CASCADE`), `system` (`BASELINE`, `SMART`), `metrics_json`, `label` (`CHECK (label = 'SIMULATED')`), `created_at`.

### Views (12)
`v_daily_orders` (grouped by campus-local `service_date`), `v_revenue_summaries` (grouped by campus-local `service_date`, excludes `FAILED`), `v_order_status_summaries`, `v_lane_utilization`, `v_slot_occupancy`, `v_kitchen_workload`, `v_shared_kitchen_workload`, `v_inventory_availability`, `v_food_rescue_performance`, `v_no_show_statistics`, `v_student_reliability`, `v_simulation_comparisons` (strictly `label = 'SIMULATED'`).

---

## Schema Version 8 MVP Alignment Tables

### `carts`
- **Purpose**: Active shopping cart per user (`1` `ACTIVE` cart via partial unique index `uq_carts_one_active_per_user`).
- **Columns**: `id` (PK), `user_id` (FK -> `users(id)` `CASCADE`), `status` (`ACTIVE`, `CHECKED_OUT`, `ABANDONED`), `created_at`, `updated_at`.

### `cart_items`
- **Purpose**: Line items inside a cart (`UNIQUE(cart_id, menu_item_id)`).
- **Columns**: `id` (PK), `cart_id` (FK -> `carts(id)` `CASCADE`), `menu_item_id` (FK -> `menu_items(id)` `RESTRICT`), `qty` (`> 0`), `created_at`, `updated_at`.

### `calendar_exceptions`
- **Purpose**: Versioned holiday/exam/half-day/event/closure overrides evaluated by `priority DESC, version DESC, id DESC`.
- **Columns**: `id` (PK), `exception_type`, `title`, `date_from`, `date_to` (`>= date_from`), `priority` (DEFAULT `100`), `closed` (`0/1`), `break_pattern_json` (NULL), `capacity_multiplier` (`>= 0.0`, DEFAULT `1.0`), `version` (`>= 1`), `is_active` (`0/1`), `created_by` (FK -> `users(id)` NULL), `created_at`, `updated_at`.

### `reliability_events`
- **Purpose**: Strictly append-only ledger tracking every change to `user_reliability.score`.
- **Columns**: `id` (PK), `user_id` (FK -> `users(id)` `RESTRICT`), `order_id` (FK -> `orders(id)` NULL), `event_type` (`NO_SHOW`, `COLLECTED`, `ADMIN_ADJUST`), `delta`, `score_after` (`0..100`), `reason`, `actor_id` (FK NULL), `created_at`.
- **Triggers**: `trg_reliability_events_no_update`, `trg_reliability_events_no_delete`.

### `offline_operations`
- **Purpose**: Idempotency ledger for offline PWA kitchen sync batches (`PRIMARY KEY(op_id)`, `UNIQUE(device_id, seq)`).
- **Columns**: `op_id` (PK `TEXT`), `device_id`, `seq` (`>= 0`), `op_type`, `payload_json`, `recorded_at_local`, `received_at` (NULL), `status` (`LOCAL`, `APPLIED`, `DUPLICATE`, `CONFLICT`, `REJECTED`), `conflict_reason` (NULL), `created_at`.
