# SmartCanteen Final Database Architecture (Schema Version 8)

**Database Engine**: SQLite 3 (WAL Journal Mode, Foreign Keys Enforced)  
**Canonical DDL**: [`database/schema.sql`](../schema.sql)  
**Migrations**: [`database/migrations/`](../migrations/) (`001` through `008`, tracked in `schema_migrations` with SHA-256 checksums)  
**Database Size & Footprint**: **50** tables, **12** analytics views, **12** enforcement/immutability triggers, **37** explicit indexes (`PRAGMA user_version = 7`).  
**Companion Structural Specs**: [`er_diagram.md`](er_diagram.md) and [`data_dictionary.md`](data_dictionary.md).

---

## 1. Architectural Modules & Responsibilities (Modules A–P)

| Module | Tables | Primary Responsibilities |
|---|---|---|
| **0. Versioning** | `schema_migrations` | Checksummed sequential migration ledger (`1..7`) matched against `PRAGMA user_version`. |
| **A. Auth & Users** | `users`, `user_reliability`, `user_sessions`, `password_reset_tokens`, `role_audit_history` | User roles (`STUDENT`, `STAFF`, `KITCHEN`, `ADMIN`), bcrypt credentials, `[0..100]` reliability tracking, hashed session JTIs/reset tokens, and trigger-enforced append-only role audit history. |
| **B. Menu** | `menu_categories`, `menu_items`, `menu_item_resource_requirements` | Menu categories, integer-paise prices, prep elapsed seconds, cook-to-order flags, `max_hold_minutes` food-safety limits, and per-station kitchen/counter workload profiles. |
| **C. Inventory** | `inventory`, `inventory_movements`, `inventory_reservations` | Atomic stock tracking (`0 <= reserved <= on_hand`), expiration-bounded reservation holds, and full append-only movement ledger. |
| **D. Pickup Slots** | `pickup_slots`, `slot_reservations` | Discrete 5-minute lane slots (`STUDENT`, `STAFF`, `OFFLINE`), buffer slot marking (`is_exceptional_final`), atomic `booked <= capacity` counter + 1-to-1 `slot_reservations` reconciliation. |
| **E. Shared Kitchen Workload** | `kitchen_stations`, `slot_workload`, `slot_station_workload`, `window_station_workload`, `station_assignments`, `preparation_batches`, `workload_reservations` | Coordinates parallel kitchen stations (`TAWA`, `FRYER`, `BEVERAGE`, `COLD_FOOD`) across **all 3 queues** in shared `window_station_workload` plus per-lane counter capacity in `slot_workload`. |
| **F. Orders & History** | `orders`, `order_items`, `order_status_history` | State-machine-enforced lifecycle (`PLACED -> SLOT_HELD -> CONFIRMED -> PREPARING -> READY -> COLLECTED`, plus `CANCELLED`, `NO_SHOW_FLAGGED`, `WASTED`), immutable item/price/prep JSON snapshots, and transition logs. |
| **G. Payments & Refunds** | `payments`, `refunds` | Strict `provider = 'MOCK'`, idempotent payment confirmation, partial unique active payment constraint (`uq_payments_order_succeeded`), and trigger-capped refunds (`trg_refunds_amount_cap`). |
| **H. Tokens & QR** | `tokens` | Per-lane sequential numbering per `service_date` (`UNIQUE(service_date, lane, token_no)`), SHA-256 `qr_secret_hash`, single-use collection state. |
| **I. No-Show** | `no_show_records` | Grace-period-enforced (`grace_min`) flagging, bounded reliability penalty, link to food rescue & waste. |
| **J. Food Rescue** | `rescue_offers`, `rescue_claims` | Server-derived `safe_until` (`expires_at <= safe_until`), duplicate active offer guard (`uq_rescue_offer_active_item`), atomic single-winner claims (`UNIQUE(offer_id)`), and resale recovery refunds. |
| **K. BITA & Planner** | `bita_decision_logs`, `break_periods`, `timetable_entries`, `scheduling_rules` | Persists backend-computed BITA inputs/scores/explanations, campus break windows, scheduling rule weights, and overlap-free student class schedules (`trg_timetable_no_overlap_*`). |
| **L. Gemini AI Data** | `ai_conversations`, `ai_messages`, `ai_pending_actions`, `ai_action_logs` | User-owned chat history, `conversation_id`-linked staged tool confirmations (`ON DELETE RESTRICT`), expiry, and replay prevention (`uq_ai_action_success`). |
| **M. Notifications** | `notifications` | Event alerts for confirmation, readiness, cancellation, refunds, rescue, no-show, and AI service updates. |
| **N. Feedback & Complaints** | `feedback`, `complaints` | 1-per-order ratings (`1..5`) and categorized support tickets with admin assignment and controlled resolution transitions. |
| **O. Admin Config & Audit** | `system_config`, `audit_logs` | Validated operational parameters (`campus_utc_offset_min`, `grace_min`, counter capacities) and append-only `audit_logs` (`trg_audit_logs_no_*`). |
| **P. Analytics & Simulation** | `simulation_runs`, `simulation_records`, `v_*` views (12) | 11 operational views aligned to campus-local `service_date` (`COALESCE(ps.service_date, campus_local_date(...))`) and isolated `v_simulation_comparisons` (`label = 'SIMULATED'`). |

---

## 2. Integrity & Constraint Design

- **10 Database Triggers**:
  - `trg_orders_status_transition` (blocks illegal backward/invalid `orders.status` changes)
  - `trg_refunds_amount_cap` (blocks refunds exceeding original payment `amount_paise`)
  - `trg_audit_logs_no_update`, `trg_audit_logs_no_delete` (append-only `audit_logs`)
  - `trg_role_audit_no_update`, `trg_role_audit_no_delete` (append-only `role_audit_history`)
  - `trg_system_config_validate_insert`, `trg_system_config_validate_update` (bounds on operational keys)
  - `trg_timetable_no_overlap_insert`, `trg_timetable_no_overlap_update` (non-overlapping active timetable slots)
- **Authoritative Drift Reconciliation**: `reconcile_slot_occupancy()`, `reconcile_inventory()`, and `reconcile_workload()` verify cached counters (`pickup_slots.booked`, `inventory.reserved`, `window_station_workload.workload_sec`, `slot_station_workload.workload_sec`, `slot_workload.*`) against authoritative reservation ledgers.

---

## 3. Transaction & Concurrency Architecture

1. **Connection Configuration (`get_conn`)**: Every connection sets `isolation_level=None`, `row_factory=sqlite3.Row`, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000`, `PRAGMA synchronous = NORMAL` (optimal for WAL), `PRAGMA temp_store = MEMORY`, and `PRAGMA cache_size = -16000`.
2. **Write Serialization (`begin_immediate`)**:
   - Acquires a fair process-local `threading.RLock` (`_WRITE_LOCKS[db_key]`).
   - Top-level calls execute `BEGIN IMMEDIATE` with bounded exponential backoff + jitter (`max_retries=8`, `base_backoff_sec=0.012`) for transient `SQLITE_BUSY`.
   - Same-connection nested writes (e.g., `confirm_and_execute_ai_action` invoking `cancel_order`) seamlessly wrap inside SQLite `SAVEPOINT` / `RELEASE SAVEPOINT` / `ROLLBACK TO SAVEPOINT`.
   - Opening a second independent connection on the same thread while an outer write transaction is active fails immediately with `SmartCanteenDBError("VALIDATION_ERROR")` to prevent self-deadlock.
3. **Pre-Lock Idempotency Fast-Path**: `create_order()`, `reserve_pickup_slot()`, and `confirm_payment()` inspect `idempotency_key` before acquiring the write lock so duplicate client retries resolve in `< 1 ms` without serializing writers.
4. **Single-Worker Process Model**: `_WRITE_LOCKS` coordinates threads inside a single OS process; FastAPI must run with `--workers 1` (`uvicorn main:app --workers 1`).
