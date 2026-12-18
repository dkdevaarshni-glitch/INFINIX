# SmartCanteen Authoritative Status, Enum & Convention Registry (Schema Version 8)

This is the single authoritative enum, status, transition, and data-convention specification derived directly from `database/schema.sql`, `database/smartcanteen.db`, and `database/db_helpers.py` (`EXPECTED_SCHEMA_VERSION = 8`). Do **not** invent additional enum strings in the FastAPI backend without a database migration.

---

## 1. Core Data & Format Conventions

| Convention | Authoritative Rule | Implementation Evidence |
|---|---|---|
| **Identifiers** | Strict `snake_case` across tables, columns, views, triggers, indexes, and helper keys. | `database/schema.sql` |
| **Primary Keys** | Surrogate `INTEGER PRIMARY KEY AUTOINCREMENT` on entity/event tables; 1:1 `menu_item_id INTEGER PRIMARY KEY` on `inventory`; text key `key TEXT PRIMARY KEY` on `system_config`. | `database/schema.sql` |
| **Foreign Keys** | `PRAGMA foreign_keys = ON` enforced on every connection in `get_conn()`. Delete behavior uses `RESTRICT` for financial/audit/order history (including `ai_pending_actions.conversation_id`) and `CASCADE` only for owned detail/child rows (`ai_messages`, `inventory`, `menu_item_resource_requirements`, `timetable_entries`, `user_reliability`, `user_sessions`, `password_reset_tokens`). | `get_conn()` + `schema.sql` |
| **Money** | Integer paise (`INTEGER`, e.g., `₹35.00` = `3500`). Never store floats for monetary amounts. | `menu_items.price_paise`, `orders.total_paise`, `order_items.unit_price_paise`, `payments.amount_paise`, `refunds.amount_paise`, `rescue_offers.price_paise` |
| **UTC Timestamps** | Canonical UTC ISO-8601 `YYYY-MM-DDTHH:MM:SSZ` (`utc_now_iso()`). Stored everywhere as `TEXT`. | `utc_now_iso()`, triggers & `CHECK` comparisons |
| **Service Dates** | Separate 10-char campus-local `YYYY-MM-DD` strings (`CHECK (length(service_date) = 10)`). | `pickup_slots.service_date`, `tokens.service_date`, `break_periods.service_date`, `window_station_workload.service_date` |
| **Campus Timezone** | Configured in `system_config['campus_utc_offset_min']` (default `'330'` = IST `UTC+05:30`). Used by `v_daily_orders` and `v_revenue_summaries`. | `seed.py`, `007_phase5c_completeness_fixes.sql` |
| **Idempotency** | Client-supplied unique `idempotency_key` (`TEXT NOT NULL UNIQUE` or unique per table) required on retryable writes (`create_order`, `reserve_pickup_slot`, `record_payment_failure`, `confirm_payment`). Deterministic internal keys used for cancellation refunds (`cancel-refund-{order_id}`) and rescue recovery (`rescue-recovery-{offer_id}`). | `db_helpers.py` |
| **Database Path Env** | Default `database/smartcanteen.db`; overridable via `SMARTCANTEEN_DB_PATH` or `DB_PATH` (`SMARTCANTEEN_DB_PATH` takes precedence). | `resolve_db_path()` |

---

## 2. Authoritative Enums & Statuses

### Authentication & Queues
- **User Roles (`users.role`, `role_audit_history.old_role`, `role_audit_history.new_role`)**:
  - `STUDENT`
  - `STAFF`
  - `KITCHEN`
  - `ADMIN`
- **Service / Order Lanes (`orders.lane`, `pickup_slots.lane`, `tokens.lane`)**:
  - `STUDENT`
  - `STAFF`
  - `OFFLINE`
- **Role-to-Lane Policy (`ROLE_ALLOWED_LANES` & `POS_OPERATOR_ROLES`)**:
  - `STUDENT` -> `{"STUDENT"}`
  - `STAFF` -> `{"STAFF"}`
  - `KITCHEN` -> `{"OFFLINE"}`
  - `ADMIN` -> `{"OFFLINE"}`
  - **POS Walk-in Exception**: `create_order(..., lane="OFFLINE", pos_actor_id=<int>)` allows `user_id` to belong to an active `STUDENT` or `STAFF` customer for attribution **only** when `pos_actor_id` resolves to an active `KITCHEN` or `ADMIN` operator (`POS_OPERATOR_ROLES = {"KITCHEN", "ADMIN"}`). Passing `pos_actor_id` for `STUDENT` or `STAFF` lanes raises `FORBIDDEN`.

### Ordering, Pickup, Inventory & Kitchen
- **Order Statuses (`orders.status`, `order_status_history.from_status/to_status`)**:
  - Forward / Active: `PLACED`, `SLOT_HELD`, `CONFIRMED`, `PREPARING`, `READY`
  - Terminal / Exception: `COLLECTED`, `CANCELLED`, `NO_SHOW_FLAGGED`, `WASTED`
- **Order Permitted State Transitions (`ORDER_STATUS_TRANSITIONS` + DB trigger `trg_orders_status_transition`)**:
  - `PLACED` -> `{"SLOT_HELD", "CANCELLED"}`
  - `SLOT_HELD` -> `{"CONFIRMED", "CANCELLED"}`
  - `CONFIRMED` -> `{"PREPARING", "CANCELLED"}`
  - `PREPARING` -> `{"READY", "CANCELLED"}`
  - `READY` -> `{"COLLECTED", "NO_SHOW_FLAGGED", "WASTED"}`
  - `NO_SHOW_FLAGGED` -> `{"COLLECTED", "WASTED"}`
  - `COLLECTED` -> `set()` (terminal)
  - `CANCELLED` -> `set()` (terminal)
  - `WASTED` -> `set()` (terminal)
  - *Note on `update_order_status()`*: Used for kitchen progression (`CONFIRMED -> PREPARING`, `PREPARING -> READY`, or `CONFIRMED -> READY` if step-checked—wait: `CONFIRMED -> PREPARING` then `PREPARING -> READY`; `READY` requires `PREPARING` via `ORDER_STATUS_TRANSITIONS`). Use `cancel_order()`, `collect_order()`, `process_no_show()`, and `mark_order_wasted()` for those transitions.
- **Slot Statuses (`pickup_slots.status`)**: `OPEN`, `CLOSED`
- **Slot Reservation Statuses (`slot_reservations.status`)**: `HELD`, `CONFIRMED`, `RELEASED`, `EXPIRED`, `COLLECTED` (Active capacity holders: `HELD`, `CONFIRMED`)
- **Inventory Reservation Statuses (`inventory_reservations.status`)**: `RESERVED`, `CONSUMED`, `RELEASED`, `EXPIRED`
- **Inventory Movement Types (`inventory_movements.movement_type`)**: `RESTOCK`, `RESERVE`, `RELEASE`, `CONSUME`, `EXPIRE_RELEASE`, `WASTE`, `ADJUSTMENT`, `RESCUE_RETURN`
- **Kitchen Stations (`kitchen_stations.station_name`, `menu_item_resource_requirements.station_name`)**: `TAWA`, `FRYER`, `BEVERAGE`, `COLD_FOOD`
- **Workload Reservation Statuses (`workload_reservations.status`)**: `RESERVED`, `CONFIRMED`, `CONSUMED`, `RELEASED`, `EXPIRED`
- **Station Assignment Statuses (`station_assignments.status`)**: `PENDING`, `IN_PROGRESS`, `COMPLETED`, `CANCELLED`
- **Preparation Batch Statuses (`preparation_batches.status`)**: `PLANNED`, `PREPARING`, `READY`, `COMPLETED`, `CANCELLED`

### Payments, Refunds & Tokens
- **Payment Providers (`payments.provider`)**: `MOCK` (strictly constrained)
- **Payment Statuses (`payments.status`)**: `PENDING`, `SUCCEEDED`, `FAILED`, `REFUNDED`, `PARTIALLY_REFUNDED`
- **Refund Statuses (`refunds.status`)**: `PENDING`, `PROCESSED`, `FAILED` (enforced against overpayment by `trg_refunds_amount_cap`)
- **Token Statuses (`tokens.status`)**: `ACTIVE`, `COLLECTED`, `CANCELLED`, `EXPIRED`

### No-Show, Food Rescue & BITA / Planner
- **No-Show Record Statuses (`no_show_records.status`)**: `FLAGGED`, `RESCUED`, `WASTED`, `EXCUSED`
- **Rescue Offer Statuses (`rescue_offers.status`)**: `OPEN`, `CLAIMED`, `EXPIRED`, `WITHDRAWN` (partial unique index `uq_rescue_offer_active_item` permits at most one `OPEN` or `CLAIMED` offer per `order_item_id`)
- **Break Target Roles (`break_periods.target_role`)**: `STUDENT`, `STAFF`, `ALL`
- **Timetable Days (`timetable_entries.day_of_week`)**: `0` (Monday) .. `6` (Sunday), local times `"HH:MM"` (`ends_at_local > starts_at_local`, no overlaps when `is_active = 1` per triggers)

### AI, Engagement & Simulation
- **AI Message Sender Types (`ai_messages.sender_type`)**: `USER`, `ASSISTANT`, `SYSTEM`
- **AI Pending Action Statuses (`ai_pending_actions.status`)**: `PENDING`, `CONFIRMED`, `CANCELLED`, `EXPIRED`
- **AI Action Log Results (`ai_action_logs.result_status`)**: `SUCCESS`, `DENIED`, `EXPIRED`, `FAILED` (`uq_ai_action_success` prevents more than one `'SUCCESS'` row per `pending_action_id`)
- **Notification Types (`notifications.notification_type`)**: `ORDER_CONFIRMED`, `PICKUP_REMINDER`, `ORDER_READY`, `ORDER_CANCELLED`, `REFUND_UPDATE`, `RESCUE_OFFER`, `NO_SHOW_ALERT`, `AI_SERVICE_UPDATE`, `SYSTEM`
- **Complaint Categories (`complaints.category`)**: `FOOD_QUALITY`, `DELAY`, `WRONG_ITEM`, `PAYMENT`, `SLOT_ISSUE`, `STAFF_BEHAVIOR`, `OTHER`
- **Complaint Statuses (`complaints.status`)**: `OPEN`, `IN_REVIEW`, `RESOLVED`, `DISMISSED`
  - **Transitions (`COMPLAINT_STATUS_TRANSITIONS`)**:
    - `OPEN` -> `{"IN_REVIEW", "RESOLVED", "DISMISSED"}`
    - `IN_REVIEW` -> `{"RESOLVED", "DISMISSED"}`
    - `RESOLVED` -> `set()` (terminal)
    - `DISMISSED` -> `set()` (terminal)
- **Simulation Systems & Labels**:
  - `simulation_runs.status`: `RUNNING`, `COMPLETED`, `FAILED`
  - `simulation_records.system`: `BASELINE`, `SMART`
  - `simulation_records.label`: `SIMULATED` (strictly isolated from operational `v_*` views)

---

## 3. System Configuration Keys (`system_config`)

Validated by SQLite `BEFORE INSERT`/`BEFORE UPDATE` triggers (`trg_system_config_validate_insert`, `trg_system_config_validate_update`) and `upsert_system_config()`:

| Key | Default Value (`seed.py` / Migration `007`) | Validation Constraint |
|---|---|---|
| `slot_minutes` | `'5'` | Integer between `1` and `120` |
| `counters_student` | `'3'` | Positive integer (`> 0`) |
| `counters_staff` | `'1'` | Positive integer (`> 0`) |
| `counters_offline` | `'1'` | Positive integer (`> 0`) |
| `handover_min_student` | `'0.5'` | `REAL > 0` |
| `handover_min_staff` | `'0.75'` | `REAL > 0` |
| `handover_min_offline` | `'0.5'` | `REAL > 0` |
| `offline_pct` | `'0.2'` | `REAL` in `[0.0, 1.0]` |
| `grace_min` | `'10'` | Positive integer (`> 0`) |
| `prep_capacity_min` | `'30'` | Positive integer (`> 0`) |
| `counter_capacity_sec` | `'900'` | Positive integer (`> 0`) |
| `campus_utc_offset_min` | `'330'` | Integer offset from UTC in minutes (`330` = IST `+05:30`) |
| `offline_release_lead_min` | `'15'` | D5 policy default (minutes before window start) |
| `min_final_slot_min` | `'3'` | D7 policy default |
| `cook_buffer_min` | `'3'` | D7 policy default |
| `kitchen_util_target_pct` | `'85'` | Target utilization % |
| `batch_cutoff_min` | `'45'` | D2 BITA batch cutoff |
| `hold_extension_max` | `'1'` | Max grace hold extensions |
| `bita.base` / `u_max` / `a_per_min` / `a_max` / `slack_ref` | `'50'` / `'30'` / `'0.5'` / `'20'` / `'15'` | BITA scoring parameters |
| `reliability.start_score` / `no_show_delta` / `collected_delta` / `restriction_threshold` | `'100'` / `'-15'` / `'5'` / `'60'` | D3 reliability policy |
| `refund.pct` / `refund.max_per_user_per_week` | `'0.5'` / `'1'` | D4 conditional refund policy |

> **Security Rule**: Keys containing `secret`, `password`, `api_key`, `jwt`, or `token` are unconditionally rejected (`FORBIDDEN`) by `upsert_system_config()`.

## 4. Schema Version 8 Enums

- **Cart Statuses (`carts.status`)**: `ACTIVE`, `CHECKED_OUT`, `ABANDONED` (max 1 `ACTIVE` per `user_id` via `uq_carts_one_active_per_user`)
- **Calendar Exception Types (`calendar_exceptions.exception_type`)**: `HOLIDAY`, `EXAM`, `HALF_DAY`, `EVENT`, `SPECIAL`, `CLOSURE`
- **Reliability Event Types (`reliability_events.event_type`)**: `NO_SHOW`, `COLLECTED`, `ADMIN_ADJUST` (append-only triggers)
- **Offline Operation Statuses (`offline_operations.status`)**: `LOCAL`, `APPLIED`, `DUPLICATE`, `CONFLICT`, `REJECTED`
- **Timetable Block Types (`timetable_entries.block_type`)**: `CLASS`, `BREAK`
- **Order Status History Sources (`order_status_history.source`)**: `ONLINE`, `OFFLINE_SYNC`
