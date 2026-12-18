# SmartCanteen Backend Architecture

## 1. High-Level Request Flow

```text
React Frontend (Vite :5173)
      |
      v
FastAPI Router (/api/v1/*)
      |
      v
Authentication / RBAC (JWT + Active User + Role Check)
      |
      v
Business Service Layer (Orders, Slots, BITA, Capacity, Payments, Kitchen, Rescue, AI)
      |
      v
Database Transaction Helpers (BEGIN IMMEDIATE, Conditional SQL, Idempotency)
      |
      v
SQLite WAL Database (../database/smartcanteen.db)
```

## 2. Database ER Diagram (22 Tables)

```mermaid
erDiagram
    users ||--o{ orders : places
    users ||--o{ slot_reservations : holds
    users ||--o{ bita_decision_logs : evaluated_for
    users ||--o{ payments : pays
    users ||--o{ rescue_claims : claims
    users ||--o{ ai_pending_actions : initiates
    users ||--o{ notifications : receives
    users ||--o{ config_audit_logs : updates

    kitchen_stations ||--o{ menu_items : prepares
    kitchen_stations ||--o{ workload_reservations : tracks

    menu_items ||--|| inventory : has
    menu_items ||--o{ inventory_audit_logs : logs
    menu_items ||--o{ order_items : ordered_as
    menu_items ||--o{ rescue_offers : rescued_as

    pickup_slots ||--o{ orders : assigned_to
    pickup_slots ||--o{ slot_reservations : reserves
    pickup_slots ||--o{ workload_reservations : allocates
    pickup_slots ||--o{ pickup_tokens : issues

    orders ||--|{ order_items : contains
    orders ||--o{ order_status_history : records
    orders ||--o| slot_reservations : holds
    orders ||--o| payments : settled_by
    orders ||--o| pickup_tokens : generates
    orders ||--o| rescue_offers : triggers_on_no_show
    orders ||--o{ bita_decision_logs : logs

    slot_reservations ||--o{ workload_reservations : reserves
    rescue_offers ||--o| rescue_claims : claimed_by
```

## 3. Core Workflows

### Order Lifecycle
`PLACED` -> `SLOT_HELD` -> `CONFIRMED` -> `PREPARING` -> `READY` -> `COLLECTED`  
Branch states: `CANCELLED` (from `PLACED`, `SLOT_HELD`, or `CONFIRMED`), `EXPIRED` (from `SLOT_HELD`), `NO_SHOW_FLAGGED` (from `READY` after `grace_min`).

### 5-Stage BITA Engine (`bita_service.py`)
1. **Inputs**: User walking/break profile or documented `system_config` defaults (`is_estimated = true`).
2. **Temporal Feasibility**: `remaining_slack = break_end - ref_time - walk_to - expected_wait - walk_back - safety_buffer`. Infeasible breaks (`INSUFFICIENT_BREAK_SLACK`) log the decision and raise `TIMETABLE_INFEASIBLE` (422) with alternatives.
3. **Capacity Gate & Reliability Policy**: Enforces `RELIABILITY_RESTRICTION` (403) when `reliability_score < reliability_threshold` (full prepay + max 2 items), plus occupancy, `ceil` offline floor, shared prep load, station load, and per-lane counter load.
4. **Bounded Priority**: Uses a simplified priority formula (`50 + urgency(0..30 if feasible) + reliability(-10..10) + aging(0..5)`) and per-booking evaluation rather than the blueprint's pooled `U_MAX`/aging algorithm. Impossible pickups never receive urgency boosts.
5. **Audit & Kitchen Integration**: Persists structured reasoning in `bita_decision_logs` and orders intra-slot kitchen cards by `priority_score DESC`.

### Smart Buffer Time-Slot Allocation (`slot_service.py` + `capacity_service.py`)
- Slot capacity per generated slot uses `counters * floor(slot_minutes / handover_min)` (with fractional `handover_min` such as `0.5` or `0.75`).
- Enforces `offline_floor = ceil(capacity * offline_pct / 100)`.
- Daily idempotent slot generation (`generate_today_slots` / `python -m app.generate_slots`) builds equal non-final slots for `STUDENT`, `STAFF`, and `OFFLINE` lanes, adding an `is_exceptional_final` slot only when `remainder >= min_final_slot_min` and raising `INVALID_SLOT_CONFIG` (422) on invalid windows.
- Validates shared kitchen prep load and per-station prep load across **all lanes** (`STUDENT`, `STAFF`, `OFFLINE`) over overlapping `[starts_at, ends_at)` windows.
- Validates counter service seconds per lane slot.
- Ranks up to 3 feasible alternatives by BITA feasibility, utilization balance, and time proximity.

### Inventory & Atomic Payment (`inventory_service.py`, `payment_service.py`, `token_service.py`)
- `PLACED` orders snapshot item prices without holding inventory.
- `book-slot` atomically increments `pickup_slots.booked` and `inventory.reserved` inside `BEGIN IMMEDIATE`.
- `MOCK` payment converts `reserved` into `on_hand` deduction and generates one unique `pickup_tokens` row with SHA-256 `qr_hash`.
- QR verification is exposed at `POST /api/v1/kitchen/tokens/verify` (`verify_pickup_token`).
- Cancelling a `CONFIRMED` order restores `inventory.on_hand` and releases slot/workload allocations.

### No-Show, Food Rescue & Background Scheduler (`scheduler_service.py`, `no_show_service.py`, `rescue_service.py`)
- Single-worker APScheduler tick every **30 seconds** executes:
  1. `expire_held_reservations`
  2. `process_no_shows` (creates `rescue_offers` only when `safe_until > now`)
  3. `expire_rescue_offers`
  4. `expire_pending_ai_actions`
  5. `send_pickup_reminders` (idempotent per `[Order #<id>]`)

### Gemini AI Assistant (`backend/app/gemini/`)
- Allow-listed tools: `search_menu`, `check_item_availability`, `get_order_status`, `get_available_slots`, `request_order_cancellation`.
- `user_id` is excluded from all tool schemas and injected strictly from JWT.
- Cancellations create `ai_pending_actions` requiring explicit `/assistant/actions/{id}/confirm`.
- Gracefully degrades to clearly tagged fallback mode when `GEMINI_API_KEY` is unset; rate-limited at 20 requests/minute/user.

## 4. Implementation Status

| Capability | Status | Notes |
|---|---|---|
| Auth/JWT/RBAC, Menu, Inventory, Orders, Slot Booking, Kitchen (`POST /api/v1/kitchen/tokens/verify`), No-Show/Rescue, Notifications, Gemini Tools, Admin Analytics | `IMPLEMENTED` | Verified against SQLite WAL & pytest suite |
| Payments (`provider=MOCK`), Notifications (in-app only) | `MOCKED` | No live payment gateway or external notification provider |
| Cart, Timetable & Calendar Exceptions, Campus Planner, Refunds, Group Orders, Offline Sync, Privacy/Deletion, Rescheduling, ETA/EWMA, Per-Item Station Scheduling, Pooled Batch BITA, Simulator Endpoint, Register/Refresh Endpoints | `PLANNED` | Not built |

> **Verification Note**: Gemini was never tested live against Google's remote API (`GEMINI_API_KEY` unset; tested via fallback and mocked client), and all payments are `MOCK`. BITA uses the simplified per-booking formula (`50 + urgency + reliability + aging`), not the blueprint's pooled `U_MAX`/aging algorithm.
