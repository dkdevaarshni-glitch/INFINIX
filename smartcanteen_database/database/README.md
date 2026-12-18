# SmartCanteen Database Handover Package (Schema Version 8)

Clean, normalized SQLite 3 (WAL) database layer aligned with `SmartCanteen_Architecture.pdf` MVP requirements.

**Honest Status:**
- **Database layer & contract simulations:** Ready for FastAPI integration (`50` tables, `12` views, `12` triggers, `37` explicit indexes, `110` public helpers, `14` private helpers, `19` DB error codes).
- **FastAPI backend / React frontend / live Gemini calls:** **Not yet built in this repository** — live HTTP end-to-end tests remain pending backend implementation.

## Key Documents
- **Backend Integration Contract:** [`database/integration/DATABASE_CONTRACT_V3.md`](database/integration/DATABASE_CONTRACT_V3.md)
- **HTTP Error Mapping:** [`database/integration/error_mapping.md`](database/integration/error_mapping.md)
- **Function Signatures:** [`database/docs/database_function_registry.md`](database/docs/database_function_registry.md)
- **Statuses & Config Defaults:** [`database/docs/database_status_registry.md`](database/docs/database_status_registry.md)
- **Error Catalog:** [`database/docs/database_error_registry.md`](database/docs/database_error_registry.md)
- **ER Diagram & Data Dictionary:** [`database/docs/er_diagram.md`](database/docs/er_diagram.md) / [`database/docs/data_dictionary.md`](database/docs/data_dictionary.md)
- **Setup Guide & Handover:** [`database/docs/FINAL_DATABASE_SETUP_GUIDE.md`](database/docs/FINAL_DATABASE_SETUP_GUIDE.md) / [`database/docs/FINAL_BACKEND_HANDOVER.md`](database/docs/FINAL_BACKEND_HANDOVER.md)

## Architecture Table Alignment (`SmartCanteen_Architecture.pdf`)
- **Added in Migration `008`:** `carts`, `cart_items`, `calendar_exceptions`, `reliability_events` (append-only triggers), `offline_operations`, plus `uq_payments_callback_ref`, `uq_refunds_order_reason`, `timetable_entries.block_type`/`walk_minutes`, `order_status_history.source`, and D1–D8 `system_config` keys.
- **Already covered under existing names (not duplicated):**
  - `menu_item_station_requirements` -> `menu_item_resource_requirements`
  - `resource_windows` -> `pickup_slots`, `slot_workload`, `slot_station_workload`, `window_station_workload`, `workload_reservations`
  - `service_queues`, `queue_entries`, `pickup_counters` -> `pickup_slots.lane`, `orders.lane`, `tokens.lane`, `system_config`
  - Kitchen station mapping: `TAWA` (Griddle), `FRYER` (Fryer), `BEVERAGE` (Beverage), `COLD_FOOD` (Cold/Prep)
- **Deferred (`PLANNED` post-MVP):** Per-ingredient recipes (`ingredients`, `menu_item_ingredients` — keeping per-menu-item stock in `inventory`), `group_orders`, `group_members`, `token_groups`, `rescheduling_proposals`, `privacy_consents`, `deletion_requests`, `prediction_records`, `student_profiles`, `staff_profiles`.

## Quickstart (from project root)
No pre-generated `.db` files or caches are included — generate the database cleanly via `seed.py`:

```bash
pip install -r database/integration/requirements.txt

# 1. Build fresh Schema v8 database & seed demo data
python database/seed.py --reset

# 2. Confirm seed idempotency (counts must stay identical)
python database/seed.py

# 3. Run full DB test suite (includes v7->v8 upgrade & v8 MVP tests)
python -m pytest database/tests -v

# 4. Run contract validation & Phase 7 DB contract simulations
python -m pytest database/integration/contract_validation_test.py database/integration/phase7_integration_test.py -v

# 5. Run thread + 8-OS-process SQLite concurrency verification
python database/concurrency_test.py

# 6. Run fair shared-scenario BASELINE vs SMART simulation (all rows tagged SIMULATED)
python database/simulator.py --students 500 --seed 42
```

## Demo Credentials (Development Only — password: `demo123`)
| Email | Role | Initial Reliability |
|---|---|---|
| `student01@demo.local` | `STUDENT` | `100` |
| `student07@demo.local` | `STUDENT` | `45` (restricted below threshold `60`) |
| `staff01@demo.local` | `STAFF` | `100` |
| `kitchen01@demo.local` | `KITCHEN` | `100` |
| `admin01@demo.local` | `ADMIN` | `100` |

*Notes:* 14 menu items (3 cook-to-order; `Veg Puff` has `on_hand=2` for oversell demos), 85 slots across today & tomorrow (`10:30 IST` = `05:00Z`), 2 open rescue offers, 1 demo `calendar_exceptions` row (`HALF_DAY`). Deploy FastAPI with `uvicorn main:app --workers 1` so in-process threads share `_WRITE_LOCKS`.
