# SmartCanteen Database-Backend Integration Contract V3 (Schema Version 8 — Database Verified, Backend Pending)

**Status**: **READY FOR FASTAPI INTEGRATION** *(database layer & contract simulations verified; live FastAPI routes not yet built)*  
**Schema Version**: `8` (`PRAGMA user_version = 8`, Migrations `001`–`008`)  
**Schema Footprint**: `50` tables, `12` views, `12` triggers, `37` explicit indexes (`SQLite 3 + WAL`)  
**Supersedes**: legacy V2 contract snapshots (removed in v8 cleanup)

> **Single Authoritative Contract**: This document—together with its companion active registries ([database_function_registry.md](../docs/database_function_registry.md), [database_status_registry.md](../docs/database_status_registry.md), [database_error_registry.md](../docs/database_error_registry.md))—is the single source of truth for the FastAPI backend developer. Never guess table names, column names, status values, error codes, or return shapes.

---

## 1. Common Active Conventions

1. **Money Format**: Stored everywhere as integer **paise** (`INTEGER`, ₹1.00 = `100`). Authoritative item prices are read strictly from `menu_items.price_paise` inside `create_order()` and snapshotted onto `order_items.unit_price_paise`. Never trust client-supplied prices.
2. **Timestamps vs. Service Dates**:
   - All timestamps (`created_at`, `updated_at`, `expires_at`, `starts_at`, `ends_at`, `collected_at`, `decided_at`, `grace_deadline_at`, `safe_until`) are UTC ISO-8601 strings in `YYYY-MM-DDTHH:MM:SSZ` format (`utc_now_iso()`).
   - Service dates (`service_date` in `pickup_slots`, `tokens`, `break_periods`, `window_station_workload`, and analytics views) are separate 10-character campus-local strings (`YYYY-MM-DD`).
   - Campus timezone offset is stored in `system_config['campus_utc_offset_min']` (`'330'` = IST `UTC+05:30`). Both `v_daily_orders` and `v_revenue_summaries` compute unslotted local `service_date` using this offset.
3. **Database Path & Initialization**:
   - Resolved via `resolve_db_path(db_path)`: explicit argument -> `SMARTCANTEEN_DB_PATH` env var -> `DB_PATH` env var -> `database/smartcanteen.db`.
   - Call `init_db(reset=False)` + `validate_schema_version(conn, expected_version=8)` once on FastAPI startup.
4. **Connection-Per-Request Rule**:
   - Call `get_conn()` or `with managed_conn() as conn:` **once per FastAPI request / worker thread**.
   - Every connection enforces: `isolation_level=None`, `row_factory=sqlite3.Row`, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000`, `PRAGMA synchronous = NORMAL`, `PRAGMA temp_store = MEMORY`, `PRAGMA cache_size = -16000`, and `check_same_thread=True`.
   - Never share one `sqlite3.Connection` across threads or concurrent tasks.
5. **Idempotency Keys**:
   - Retryable operations (`create_order`, `reserve_pickup_slot`, `record_payment_failure`, `confirm_payment`) require a non-empty unique `idempotency_key` (`str`). Replaying with the same key and owner returns `{"idempotent_replay": True, ...}`; reusing another user's or order's key raises `IDEMPOTENCY_CONFLICT`.
   - Refunds use deterministic internal idempotency keys (`cancel-refund-{order_id}` and `rescue-recovery-{offer_id}`).
6. **Errors & FastAPI Exception Handler**:
   - Every helper raises `SmartCanteenDBError(code, message, details)`.
   - Call `exc.to_api_error(request_id)` and map `exc.code` to HTTP statuses per [error_mapping.md](error_mapping.md) and [database_error_registry.md](../docs/database_error_registry.md).

---

## 2. Authoritative Status & Enum Summary

Full constraints live in [database_status_registry.md](../docs/database_status_registry.md):
- **User Roles**: `STUDENT`, `STAFF`, `KITCHEN`, `ADMIN`
- **Service Lanes**: `STUDENT`, `STAFF`, `OFFLINE`
- **Order Statuses**: `PLACED` -> `SLOT_HELD` -> `CONFIRMED` -> `PREPARING` -> `READY` -> `COLLECTED` (plus `CANCELLED`, `NO_SHOW_FLAGGED`, `WASTED`)
- **Slot Statuses / Reservation Statuses**: `OPEN`, `CLOSED` / `HELD`, `CONFIRMED`, `RELEASED`, `EXPIRED`, `COLLECTED`
- **Payment Provider / Statuses**: `MOCK` / `PENDING`, `SUCCEEDED`, `FAILED`, `REFUNDED`, `PARTIALLY_REFUNDED`
- **Refund Statuses**: `PENDING`, `PROCESSED`, `FAILED`
- **Token Statuses**: `ACTIVE`, `COLLECTED`, `CANCELLED`, `EXPIRED`
- **No-Show / Rescue Statuses**: `FLAGGED`, `RESCUED`, `WASTED`, `EXCUSED` / `OPEN`, `CLAIMED`, `EXPIRED`, `WITHDRAWN`
- **AI Conversation / Pending Action Statuses**: `USER`, `ASSISTANT`, `SYSTEM` / `PENDING`, `CONFIRMED`, `CANCELLED`, `EXPIRED`
- **Complaint Statuses**: `OPEN` -> `IN_REVIEW` -> `RESOLVED` / `DISMISSED`

---

## 3. Module-Wise Backend Integration Contracts (All 23 Modules)

### 3.1 Authentication & User Management
- **Helpers**: `get_user_by_email(conn, email, include_password_hash=False)`, `get_user_by_id(conn, user_id)`, `create_user(conn, email, password, name, role='STUDENT', allow_privileged=False, actor_id=None)`, `verify_password(password, password_hash)`, `hash_password(password)`, `update_last_login(conn, user_id, now_utc=None)`, `change_user_role(conn, user_id, new_role, changed_by, reason=None)`, `get_role_audit_history(conn, user_id=None, limit=100)`.
- **Sequence (Login)**: `get_user_by_email(conn, email, include_password_hash=True)` -> check `user is not None` & `verify_password(...)` -> check `user["is_active"] == 1` -> `update_last_login(conn, user["id"])` -> create session + issue JWT (in FastAPI).
- **Sequence (Signup)**: Call `create_user(...)` (never pass `allow_privileged=True` on public signup routes; public self-registration is restricted to `STUDENT`/`STAFF`).
- **Return Shapes**:
  - `get_user_by_id` / `create_user`: `{"id": int, "email": str, "name": str, "role": str, "is_active": int, "email_verified": int, "created_at": str, "updated_at": str, "last_login_at": str | None, "reliability_score": int}`
  - `get_user_by_email`: `{"id": int, "email": str, "name": str, "role": str, "is_active": int, "email_verified": int, "created_at": str, "last_login_at": str | None, "reliability_score": int}` (does **not** select `updated_at`; includes `"password_hash": str` only when `include_password_hash=True`).
- **Transaction & Failures**: Reads are lock-free; `create_user`, `update_last_login`, and `change_user_role` use `BEGIN IMMEDIATE`. Raises `VALIDATION_ERROR`, `FORBIDDEN`.
- **Tables**: `users`, `user_reliability`, `role_audit_history`, `audit_logs`.

### 3.2 User Sessions & Password Resets
- **Helpers**: `create_user_session`, `get_user_session`, `revoke_user_session`, `revoke_all_user_sessions`, `cleanup_expired_sessions`, `create_password_reset_token`, `validate_password_reset_token`, `consume_password_reset_token`, `cleanup_expired_password_reset_tokens`.
- **Sequence (Session)**: Backend mints JWT with unique `jti`, hashes `jti` with SHA-256 (`hash_qr_secret` or `hashlib.sha256`), calls `create_user_session(conn, user_id, token_jti_hash, expires_at, user_agent, ip_address)`. On protected requests (if stateful revocation enabled), call `get_user_session(conn, token_jti_hash)` and check `session and session["is_valid"]`. On logout: `revoke_user_session(conn, token_jti_hash, user_id=current_user.id)`.
- **Sequence (Password Reset)**: Generate raw reset token -> hash to `token_hash` -> `create_password_reset_token(conn, user_id, token_hash, expires_at)` -> validate via `validate_password_reset_token` -> hash new password via `hash_password(new_pw)` -> call `consume_password_reset_token(conn, token_hash, new_password_hash=new_hash)` (atomically consumes token, updates password, and revokes all active `user_sessions`).
- **Failures**: `VALIDATION_ERROR`, `UNAUTHORIZED`, `FORBIDDEN`, `IDEMPOTENCY_CONFLICT`, `INVALID_ORDER_STATUS` (already used reset token), `RESERVATION_EXPIRED`.
- **Tables**: `user_sessions`, `password_reset_tokens`, `users`, `audit_logs`.

### 3.3 Student Ordering (`STUDENT` Lane)
- **Helpers**: `create_order(conn, user_id, lane="STUDENT", items=[{"menu_item_id": int, "qty": int}], idempotency_key=..., hold_ttl_sec=300)`, `get_order(conn, order_id, user_id)`, `get_user_orders(conn, user_id, limit=50)`, `cancel_order(conn, order_id, actor_id, reason=...)`.
- **Sequence**: `create_order` -> `get_available_slots` -> `reserve_pickup_slot` -> `confirm_payment` (or `record_payment_failure` / `cancel_order`).
- **Inputs/Outputs**: `create_order` returns `{"order_id": int, "status": "PLACED", "total_paise": int, "lane": "STUDENT", "idempotent_replay": bool}`.
- **Txn & Failures**: Pre-lock idempotency check + `BEGIN IMMEDIATE` atomic stock reservation. Rejects `STAFF`/`OFFLINE` users attempting `STUDENT` lane with `FORBIDDEN`. Raises `OUT_OF_STOCK`, `UNAUTHORIZED`, `VALIDATION_ERROR`, `IDEMPOTENCY_CONFLICT`.
- **Tables**: `orders`, `order_items`, `order_status_history`, `inventory`, `inventory_reservations`, `inventory_movements`, `audit_logs`.

### 3.4 Staff Ordering (`STAFF` Lane)
- **Helpers**: Same ordering lifecycle helpers with `lane="STAFF"`.
- **Role Guard**: `user_id` must have `role == 'STAFF'` and `is_active == 1`. Attempting `STUDENT` or `OFFLINE` without POS attribution raises `FORBIDDEN`.

### 3.5 Offline / POS Ordering (`OFFLINE` Lane)
- **Helpers**: `create_order(conn, user_id, lane="OFFLINE", items=..., idempotency_key=..., pos_actor_id=...)` followed by `reserve_pickup_slot` (`OFFLINE` slot) and `confirm_payment`.
- **Two Valid Patterns**:
  1. Direct POS operator order: authenticated `KITCHEN`/`ADMIN` passes `user_id = operator.id`, `pos_actor_id = None`, `lane = "OFFLINE"`.
  2. Walk-in attribution: authenticated `KITCHEN`/`ADMIN` passes `user_id = walkin_customer.id` (`STUDENT` or `STAFF`) and `pos_actor_id = operator.id` (`role in {'KITCHEN', 'ADMIN'}`). `pos_actor_id` on `STUDENT`/`STAFF` lanes or by non-POS users raises `FORBIDDEN`.
- **Critical**: Offline orders share `window_station_workload` capacity with online `STUDENT` and `STAFF` orders, and never double-count.

### 3.6 Menu & Inventory Management
- **Read Helpers**: `get_menu_categories(conn, only_active=True)`, `get_menu_items(conn, only_available=True)`, `get_menu_item_details(conn, menu_item_id)`, `get_inventory(conn, menu_item_id=None)`.
- **Write Helpers (`ADMIN`/`KITCHEN`)**: `adjust_inventory(conn, menu_item_id, delta_qty, actor_id, reason, movement_type='ADJUSTMENT')`, `create_menu_item(...)`, `update_menu_item(...)`, `set_menu_item_availability(conn, menu_item_id, is_available, actor_id)`.
- **Invariants**: `0 <= reserved <= on_hand` enforced atomically; price updates do not mutate historical `order_items.unit_price_paise` snapshots; `adjust_inventory` cannot reduce `on_hand` below currently `reserved` units (`OUT_OF_STOCK`).
- **Tables**: `menu_categories`, `menu_items`, `menu_item_resource_requirements`, `inventory`, `inventory_movements`, `inventory_reservations`, `v_inventory_availability`.

### 3.7 Smart Pickup Slots
- **Read Helper**: `get_available_slots(conn, service_date, lane, include_exceptional=False, now_utc=None)`. Returns `OPEN`, non-full (`booked < capacity`), unexpired (`ends_at > now_utc`) slots ordered by `starts_at`, with computed `"remaining": int`.
- **Reservation Helper**: `reserve_pickup_slot(conn, order_id, user_id, slot_id, idempotency_key, hold_ttl_sec=300)`. Atomically verifies order `PLACED` + stock hold unexpired -> sets slot `booked += 1`, creates `HELD` slot reservation, updates `window_station_workload`, `slot_station_workload`, `slot_workload`, `workload_reservations`, and advances order `PLACED -> SLOT_HELD`.
- **Admin Helpers**: `create_pickup_slot`, `update_pickup_slot`, `set_pickup_slot_status` (`ADMIN`-only).
- **Maintenance**: Background worker calls `cleanup_expired_reservations(conn)` periodically to expire stale holds (`HELD` slots, stock holds, workloads, unconfirmed rescue/AI holds) cleanly in one `BEGIN IMMEDIATE` transaction.
- **Tables**: `pickup_slots`, `slot_reservations`, `orders`, `order_status_history`, `v_slot_occupancy`, `v_lane_utilization`.

### 3.8 Exceptional Buffer Slots
- **Helper**: `get_available_slots(conn, service_date, lane, include_exceptional=True, now_utc=None)`.
- **Contract Rule**: Regular UI/slot queries **must** omit `include_exceptional` (defaults `False`, returning `is_exceptional_final = 0` only). Backend may pass `include_exceptional=True` only when BITA/buffer escalation explicitly triggers.
- **Invariants**: Booking an exceptional slot still executes `reserve_pickup_slot()`, enforcing `SLOT_FULL`, expiry, and shared `window_station_workload` limits identically to regular slots.

### 3.9 Shared Kitchen Workload
- **Helpers**: `reserve_pickup_slot` (reserves shared station & lane counter loads), `cancel_order` / `cleanup_expired_reservations` (releases loads), `get_kitchen_workload(conn, service_date)`, `reconcile_workload(conn)`.
- **Capacity Formula (Verified)**:
  - Station load (shared across all 3 lanes in a time window): `window_station_workload[service_date, starts_at, station_id].workload_sec + sum(qty * workload_sec_per_unit) <= kitchen_stations[station_id].capacity_sec`. Parallel stations are checked independently (not summed serially).
  - Counter load (per slot/lane): `slot_workload[slot_id].counter_workload_sec + sum(counter_workload_sec_per_order) <= min(counters_<lane> * duration_min * 60, counter_capacity_sec)`.
- **Failures**: `WORKLOAD_LIMIT_EXCEEDED` (`409`).
- **Views/Tables**: `kitchen_stations`, `menu_item_resource_requirements`, `window_station_workload`, `slot_station_workload`, `slot_workload`, `workload_reservations`, `v_shared_kitchen_workload`, `v_kitchen_workload`.

### 3.10 BITA Data Support
- **Helpers**: `save_bita_decision(conn, user_id, order_id, slack_min, base_priority, urgency_boost, reliability_adjustment, aging_adjustment, final_priority, feasible, selected_slot_id, reasoning, candidate_slots=None, decided_at=None)`, `get_user_bita_decisions(conn, user_id, limit=50)`, `get_slot_bita_decisions(conn, slot_id)`, `get_bita_admin_report(conn, service_date=None, limit=100)`.
- **Responsibility Split**: Backend evaluates BITA arithmetic using user timetable/breaks/rules/reliability (`get_user_timetable_for_date`, `get_break_periods`, `get_scheduling_rules`, `get_user_by_id`) and calls `save_bita_decision()` to persist evidentiary snapshots (`reliability_score_snapshot`, `candidate_slots_json`, `reasoning`).
- **Tables**: `bita_decision_logs`, `user_reliability`, `pickup_slots`.

### 3.11 Campus-Time Planner
- **Helpers**: `create_timetable_entry`, `update_timetable_entry`, `deactivate_timetable_entry` (`hard_delete=False` default), `get_user_timetable_for_date(conn, user_id, service_date, include_inactive=False)`, `get_break_periods(conn, service_date, target_role=None)`, `get_scheduling_rules(conn, only_active=True)`.
- **Validation**: `starts_at_local` & `ends_at_local` must be `"HH:MM"` (`ends > starts`); overlapping active classes for the same `(user_id, day_of_week)` are rejected by DB triggers (`trg_timetable_no_overlap_insert`, `trg_timetable_no_overlap_update`) -> `VALIDATION_ERROR`.
- **Tables**: `timetable_entries`, `break_periods`, `scheduling_rules`.

### 3.12 Kitchen Stations & Preparation Batches
- **Helpers**: `get_preparation_queue(conn, service_date=None)`, `get_orders_approaching_deadline(conn, horizon_minutes=15, now_utc=None)`, `create_station_assignments_for_order(conn, order_id, actor_id)`, `create_preparation_batch(conn, station_name, slot_id, planned_start_at, planned_end_at, actor_id)`, `update_preparation_batch_status(conn, batch_id, status, actor_id)`, `get_preparation_batches(conn, service_date=None, station_name=None)`, `update_order_status(conn, order_id, to_status, actor_id, reason=...)`.
- **Sequence**: Paid order (`CONFIRMED`) -> `create_station_assignments_for_order` -> optional `create_preparation_batch` -> `update_order_status(..., "PREPARING", ...)` -> `update_order_status(..., "READY", ...)`.
- **Tables**: `kitchen_stations`, `station_assignments`, `preparation_batches`, `orders`, `order_items`.

### 3.13 Payments & Refunds
- **Helpers**: `confirm_payment(conn, order_id, user_id, idempotency_key, callback_ref=None)`, `record_payment_failure(conn, order_id, user_id, idempotency_key, callback_ref=None)`, `cancel_order(conn, order_id, actor_id, reason=...)`, `record_rescue_recovery_refund(conn, offer_id, actor_id, recovery_refund_paise, reason=...)`.
- **Notes**:
  - Gateway is strictly `'MOCK'`.
  - `confirm_payment` requires `orders.status == 'SLOT_HELD'` and an active, unexpired `HELD` slot reservation. It atomically records `SUCCEEDED`, confirms slot & workload reservations, advances order `SLOT_HELD -> CONFIRMED`, mints lane token + SHA-256 QR hash, and inserts an `ORDER_CONFIRMED` notification.
  - **Refund Processing**: There is no standalone `process_refund` helper; refunds are processed atomically via `cancel_order()` (full refund `cancel-refund-{order_id}` on paid orders) or `record_rescue_recovery_refund()` (resale recovery refund `rescue-recovery-{offer_id}`). Trigger `trg_refunds_amount_cap` blocks any overpayment beyond the original payment.
- **Tables**: `payments`, `refunds`, `orders`, `slot_reservations`, `workload_reservations`, `tokens`, `notifications`.

### 3.14 QR Token Generation & Verification
- **Minting**: Done exclusively inside `confirm_payment()`. Returns `"qr_secret"` **once** on the non-replay call (`idempotent_replay=False`); only `hash_qr_secret(qr_secret)` is saved in `tokens.qr_secret_hash`. Tokens are numbered sequentially starting at `1` per `(service_date, lane)`.
- **Verification & Collection**: `verify_qr_token(conn, order_id, qr_secret)` (read-only scanner pre-check) -> `collect_order(conn, order_id, qr_secret, staff_actor_id)`.
- **State & Role Rules**: Collector must be active `KITCHEN`, `STAFF`, or `ADMIN`; order must be `READY` (or `NO_SHOW_FLAGGED` allowed by transition graph); collection is single-use, permanently consumes reserved stock (`CONSUME`), marks slot/workload reservations `CONSUMED`, completes station assignments, and sets order -> `COLLECTED`.
- **Failures**: `INVALID_QR_TOKEN` (`400`), `FORBIDDEN` (`403`), `INVALID_ORDER_STATUS` (`409`).
- **Tables**: `tokens`, `orders`, `inventory*`, `slot_reservations`, `workload_reservations`, `station_assignments`.

### 3.15 No-Show & Reliability
- **Helpers**: `process_no_show(conn, order_id, actor_id, reliability_penalty=-10, now_utc=None)`, `mark_order_wasted(conn, order_id, actor_id, reason=...)`.
- **Contract**: Only active `KITCHEN`/`STAFF`/`ADMIN` may call `process_no_show` once `orders.status == 'READY'` AND `now >= slot.ends_at + system_config['grace_min'] minutes` (calling early raises `VALIDATION_ERROR`). Updates `user_reliability.score` clamped to `[0, 100]` and marks order `NO_SHOW_FLAGGED`, expiring the token and inserting `NO_SHOW_ALERT`.
- **Tables**: `no_show_records`, `user_reliability`, `orders`, `tokens`, `notifications`, `audit_logs`.

### 3.16 Food Rescue
- **Helpers**: `create_rescue_offer(conn, order_item_id, price_paise, actor_id, expires_in_min=None)`, `list_open_rescue_offers(conn)`, `claim_rescue_offer(conn, offer_id, user_id)`, `withdraw_rescue_offer(conn, offer_id, actor_id, reason=...)`, `record_rescue_recovery_refund(conn, offer_id, actor_id, recovery_refund_paise, reason=...)`.
- **Invariants**:
  - Offer requires `order.status == 'NO_SHOW_FLAGGED'` (`KITCHEN`/`ADMIN`).
  - `safe_until` is computed server-side from `ready_at + menu_items.max_hold_minutes` (`expires_at <= safe_until`). Client safety overrides are impossible.
  - Partial unique index `uq_rescue_offer_active_item` guarantees at most one `OPEN` or `CLAIMED` offer per `order_item_id` (returns `IDEMPOTENCY_CONFLICT`).
  - `claim_rescue_offer` uses conditional `UPDATE ... WHERE status = 'OPEN'` for single-winner concurrency safety (`OFFER_TAKEN` / `OFFER_EXPIRED`).
- **Tables**: `rescue_offers`, `rescue_claims`, `no_show_records`, `refunds`, `notifications`, `audit_logs`.

### 3.17 Gemini AI Conversations
- **Helpers**: `create_ai_conversation(conn, user_id, session_reference=None)`, `list_user_ai_conversations(conn, user_id, limit=50)`, `append_ai_message(conn, conversation_id, user_id, sender_type, message)`, `get_ai_conversation(conn, conversation_id, user_id)`.
- **Security**: Every conversation read/append validates `ai_conversations.user_id == user_id` (`FORBIDDEN` otherwise). Gemini API keys are **never** stored in SQLite.
- **Tables**: `ai_conversations`, `ai_messages`.

### 3.18 AI Pending Actions & Human Confirmation
- **Helpers**: `create_ai_pending_action(conn, user_id, tool, args_dict, ttl_sec=300, now_utc=None, conversation_id=None)`, `get_conversation_pending_actions(conn, conversation_id, user_id)`, `cancel_ai_pending_action(conn, pending_action_id, user_id)`, `confirm_and_execute_ai_action(conn, pending_action_id, user_id, executor_fn)`.
- **Sequence**: Gemini proposes tool -> backend calls `create_ai_pending_action(..., conversation_id=conv_id)` (`status='PENDING'`) -> user clicks Confirm -> backend calls `confirm_and_execute_ai_action(..., executor_fn)`.
- **Nested Write Rule**: Inside `executor_fn(conn, user_id, tool, args)`, pass the provided **`conn`** directly to downstream helpers (`cancel_order(conn, ...)`). `begin_immediate(conn)` uses `RLock` + SQLite `SAVEPOINT` to keep all mutations atomic; opening a second independent write connection inside `executor_fn` raises `VALIDATION_ERROR`.
- **Replay & Integrity**: `uq_ai_action_success` prevents double execution (`IDEMPOTENCY_CONFLICT`); deleting `ai_conversations` linked to `ai_pending_actions` is blocked (`ON DELETE RESTRICT`).
- **Tables**: `ai_pending_actions`, `ai_action_logs`, `ai_conversations`, `audit_logs`.

### 3.19 Notifications
- **Helpers**: Created automatically by transaction helpers (`confirm_payment`, `cancel_order`, `update_order_status`, `process_no_show`, `claim_rescue_offer`, `record_rescue_recovery_refund`), queried via `get_user_notifications(conn, user_id, unread_only=False, limit=50)` and acknowledged via `mark_notification_read(conn, notification_id, user_id)`.
- **Tables**: `notifications`.

### 3.20 Feedback & Complaints
- **Helpers**: `submit_feedback(conn, user_id, order_id, rating, comments=None)` (`rating` `1..5`, 1 feedback per `order_id`), `create_complaint(conn, user_id, category, description, order_id=None)`, `get_complaints(conn, user_id=None, status=None, assigned_admin_id=None, limit=100)`, `update_complaint_status(conn, complaint_id, new_status, admin_actor_id, assigned_admin_id=None, resolution=None)`.
- **Authorization**: Backend must enforce caller identity so students filter `get_complaints(conn, user_id=current_user.id)` while only `ADMIN` reads all complaints or invokes `update_complaint_status()`.
- **Tables**: `feedback`, `complaints`, `audit_logs`.

### 3.21 Admin Analytics
- **Helpers**: `get_admin_analytics(conn, start_date=None, end_date=None)`.
- **Return Shape**: Dictionary containing 8 keys (`daily_orders`, `revenue_summaries`, `order_status_summaries`, `lane_utilization`, `shared_kitchen_workload`, `food_rescue_performance`, `no_show_statistics`, `simulation_comparisons`), plus direct read support for `v_slot_occupancy`, `v_kitchen_workload`, `v_inventory_availability`, and `v_student_reliability`.
- **View Column Highlights**:
  - `v_daily_orders`: `service_date, lane, total_orders, collected_orders, cancelled_orders, no_show_or_wasted_orders`
  - `v_revenue_summaries`: `service_date, successful_payments, gross_paise, refunded_paise, net_paise` (never exposes `password_hash`, `qr_secret_hash`, `token_hash`, or session JTIs).
- **Date Filtering**: Passing `start_date`/`end_date` (`YYYY-MM-DD`) filters `v_daily_orders`, `v_revenue_summaries`, `v_lane_utilization`, and `v_shared_kitchen_workload` identically by campus-local `service_date`.

### 3.22 Audit Logging & System Config
- **Helpers**: `get_audit_history(conn, entity=None, entity_id=None, limit=100)`, `get_role_audit_history(conn, user_id=None, limit=100)`, `get_system_config(conn, key=None)`, `upsert_system_config(conn, key, value, updated_by)`.
- **Immutability**: DB triggers `trg_audit_logs_no_update`/`no_delete` and `trg_role_audit_no_update`/`no_delete` forbid mutating historical audit rows. Backend must enforce `ADMIN` authorization on audit & config endpoints.
- **Tables**: `audit_logs`, `role_audit_history`, `system_config`.

### 3.23 Simulation
- **Helper**: `database.simulator.run_simulation(students=500, seed=42, db_path=None)`.
- **Separation**: Every record in `simulation_records` enforces `label = 'SIMULATED'` and feeds `v_simulation_comparisons` only—never combined with operational revenue, order, or inventory views.
- **Tables/Views**: `simulation_runs`, `simulation_records`, `v_simulation_comparisons`.

---

## 4. Security, Transaction & Deployment Contract

1. **Role-to-Lane & POS Policy**: `create_order` enforces `ROLE_ALLOWED_LANES` (`STUDENT->STUDENT`, `STAFF->STAFF`, `KITCHEN/ADMIN->OFFLINE`) with explicit `pos_actor_id` validation for `OFFLINE` walk-ins.
2. **Secret Handling**: Never store JWT signing keys, Gemini API keys, raw passwords, raw QR secrets, raw session JTIs, or raw reset tokens in SQLite (`upsert_system_config` blocks secret-like keys).
3. **Database Authorization Boundaries**: Read-only helpers (`get_available_slots`, `get_menu_items`, `get_complaints` when `user_id=None`, `get_admin_analytics`, `get_audit_history`) rely on FastAPI JWT middleware to restrict admin/staff routes and supply `current_user.id`. All write helpers (`adjust_inventory`, `collect_order`, `process_no_show`, `change_user_role`, `upsert_system_config`, `create_menu_item`, `create_pickup_slot`, etc.) additionally re-verify `users.role` and `users.is_active == 1` inside `BEGIN IMMEDIATE`.
4. **Parameterized SQL & Transactions**: Every SQL query in `db_helpers.py` binds parameters safely (`?`). Write transactions acquire `_WRITE_LOCKS[db_key]` (`threading.RLock`) and execute `BEGIN IMMEDIATE` (or `SAVEPOINT` if already inside a transaction on the same connection).
5. **WAL, `busy_timeout` & Process-Local Lock Limitation (CRITICAL DEPLOYMENT NOTE)**:
   - SQLite WAL mode supports multiple concurrent readers and **one writer at a time**.
   - `begin_immediate()` uses a **process-local** `threading.RLock` paired with `PRAGMA busy_timeout = 5000` and up to `8` `SQLITE_BUSY` retries.
   - **Process-Local Limitation**: `threading.RLock` coordinates threads within **one** Python process only; it does **not** coordinate across multiple independent OS processes.
   - **Deployment Recommendation**: Deploy FastAPI as a **single Uvicorn worker process** (`uvicorn main:app --workers 1`) so request threads share `_WRITE_LOCKS` and avoid `SQLITE_BUSY` sleep polling. Multi-process SQLite safety is verified by `concurrency_test.py` Test E (8 OS processes), and `--workers 1` gives predictable tail latency.

---

## 5. Companion Registries & Executable Verification Artifacts

- Function Signatures (all 110 public + 14 private): [database_function_registry.md](../docs/database_function_registry.md)
- Statuses & Enums: [database_status_registry.md](../docs/database_status_registry.md)
- Error Codes: [database_error_registry.md](../docs/database_error_registry.md)
- Runnable Examples (14 scenarios): [backend_usage_examples.py](backend_usage_examples.py)
- Contract Validation Suite: [contract_validation_test.py](contract_validation_test.py)

---

## 6. Schema Version 8 MVP Additions & Architecture Mapping

- **Added in Migration `008`**:
  - `carts` / `cart_items`: `get_or_create_cart`, `upsert_cart_item`, `remove_cart_item`, `clear_cart`
  - `calendar_exceptions`: `create_calendar_exception`, `get_effective_calendar`
  - `reliability_events` (append-only triggers): `check_reliability_policy`, `get_reliability_events`, `adjust_user_reliability` (`collect_order` rewards `+5` capped at 100; `process_no_show` defaults to `-15` from `system_config`)
  - `offline_operations`: `record_offline_operation`, `get_offline_operations`
  - Uniqueness guards: `uq_payments_callback_ref` (idempotent replay in `confirm_payment`; conflict in `record_payment_failure`) and `uq_refunds_order_reason`
  - Columns: `timetable_entries.block_type`/`walk_minutes` (Decision D8), `order_status_history.source` (`ONLINE` / `OFFLINE_SYNC`, supported by `update_order_status` and `collect_order`)
- **Existing Aliases (do not duplicate)**: `menu_item_resource_requirements` = `menu_item_station_requirements`; `slot_workload` / `slot_station_workload` / `window_station_workload` / `workload_reservations` = `resource_windows`; `pickup_slots.lane` + `orders.lane` + `tokens.lane` + `system_config` = `service_queues` / `queue_entries` / `pickup_counters`.
- **Station Name Mapping**: DB keeps `TAWA`, `FRYER`, `BEVERAGE`, `COLD_FOOD` (`TAWA` = Griddle, `COLD_FOOD` = Cold/Prep).
- **Deferred (`PLANNED` post-MVP)**: Per-ingredient stock (`ingredients`, `menu_item_ingredients` — keeping per-menu-item stock in `inventory`), `group_orders`, `group_members`, `token_groups`, `rescheduling_proposals`, `privacy_consents`, `deletion_requests`, `prediction_records`, `student_profiles`, `staff_profiles`.
