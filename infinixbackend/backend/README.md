# SmartCanteen Backend

Complete FastAPI backend for **SmartCanteen — Campus Canteen Pre-Ordering with Smart Pickup Slots**.

---

## 1. Backend Architecture

The backend follows a strict layered architecture (`backend/docs/architecture.md`):
- **Middleware & Error Handling**: Request ID propagation (`X-Request-ID`) and unified JSON error envelopes (`error.code`, `error.message`, `error.details`, `error.request_id`).
- **Security**: `bcrypt` password verification, signed HS256 JWTs (`user_id`, `role`, `exp`), active-user verification, and role-based dependencies (`STUDENT`, `STAFF`, `KITCHEN`, `ADMIN`).
- **Service Layer**: Encapsulates all business logic (menu availability, idempotent ordering, BITA allocation, workload capacity checks, atomic slot booking, mock payments, token/QR issuance, kitchen progression, no-show detection, food rescue, Gemini AI assistant, and audited admin configuration).
- **Persistence**: SQLite WAL mode with `BEGIN IMMEDIATE` write transactions and conditional SQL updates.

---

## 2. Directory Structure

```text
backend/
├── app/
│   ├── main.py
│   ├── config.py
│   ├── db.py
│   ├── dependencies.py
│   ├── exceptions.py
│   ├── middleware.py
│   ├── security/          # jwt.py, password.py, rbac.py
│   ├── routers/           # auth, menu, orders, slots, payments, kitchen, rescue, assistant, admin
│   ├── services/          # domain services & 30s background scheduler
│   ├── gemini/            # client.py, tools.py, assistant_service.py
│   ├── schemas/           # Pydantic request/response contracts
│   └── utils/             # datetime_utils.py, idempotency.py, response.py
├── docs/
│   └── architecture.md
├── tests/                 # pytest unit, integration, and multi-threaded concurrency tests
├── requirements.txt
└── .env.example
```

---

## 3. Installation Steps

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

---

## 4. Environment Variables

Copy `.env.example` to `.env` and configure values:

```env
SECRET_KEY=replace-with-a-strong-random-secret-key
DB_PATH=../database/smartcanteen.db
GEMINI_API_KEY=
GEMINI_MODEL=gemini-2.5-flash
CORS_ORIGINS=http://localhost:5173
ACCESS_TOKEN_EXPIRE_MINUTES=60
ENVIRONMENT=development
SCHEDULER_ENABLED=true
```

- `SECRET_KEY` is validated on startup (minimum 16 characters).
- If `GEMINI_API_KEY` is omitted, the backend starts normally and the AI assistant runs in clearly labelled fallback mode.
- Never commit `.env`.

---

## 5. Database Integration

- Uses SQLite in **WAL mode** (`PRAGMA journal_mode = WAL; PRAGMA foreign_keys = ON; PRAGMA busy_timeout = 5000;`).
- Reuses `/database/db_helpers.py` and `/database/schema.sql` (`../database/smartcanteen.db`).
- Because `/database` was initially empty in this workspace, compatible `/database/schema.sql`, `/database/db_helpers.py`, and `/database/seed.py` files were provided with documented schema assumptions.
- To initialize/re-seed the development database:

```powershell
.\backend\.venv\Scripts\python.exe database\seed.py
```

---

## 6. How to Start the Server

Run from the `backend/` directory using a single Uvicorn worker (required for SQLite WAL + in-process APScheduler):

```powershell
cd backend
.\.venv\Scripts\uvicorn.exe app.main:app --reload
```

- API Base URL: `http://localhost:8000/api/v1`
- OpenAPI Docs: `http://localhost:8000/docs`
- Health Check: `http://localhost:8000/health`

---

## 7. API Endpoint Table

| Method | Endpoint | Allowed Roles |
|---|---|---|
| GET | `/health` | Public |
| POST | `/api/v1/auth/login` | Public |
| GET | `/api/v1/menu` | `STUDENT`, `STAFF`, `KITCHEN`, `ADMIN` |
| POST | `/api/v1/orders` | `STUDENT`, `STAFF` |
| GET | `/api/v1/orders` | `STUDENT`, `STAFF` |
| GET | `/api/v1/orders/{id}` | `STUDENT`, `STAFF` (own), `KITCHEN`, `ADMIN` |
| GET | `/api/v1/slots` | `STUDENT`, `STAFF`, `KITCHEN`, `ADMIN` |
| POST | `/api/v1/orders/{id}/book-slot` | `STUDENT`, `STAFF` (own) |
| POST | `/api/v1/orders/{id}/cancel` | `STUDENT`, `STAFF` (own) |
| POST | `/api/v1/payments` | `STUDENT`, `STAFF` (own) |
| GET | `/api/v1/kitchen/board` | `KITCHEN`, `ADMIN` |
| POST | `/api/v1/kitchen/orders/{id}/status` | `KITCHEN`, `ADMIN` |
| POST | `/api/v1/kitchen/tokens/verify` | `KITCHEN`, `ADMIN` |
| GET | `/api/v1/rescue/offers` | `STUDENT`, `STAFF` |
| POST | `/api/v1/rescue/offers/{id}/claim` | `STUDENT`, `STAFF` |
| GET | `/api/v1/notifications` | `STUDENT`, `STAFF`, `KITCHEN`, `ADMIN` |
| POST | `/api/v1/assistant/chat` | `STUDENT`, `STAFF` |
| POST | `/api/v1/assistant/actions/{id}/confirm` | `STUDENT`, `STAFF` (own) |
| POST | `/api/v1/assistant/actions/{id}/cancel` | `STUDENT`, `STAFF` (own) |
| GET | `/api/v1/admin/analytics/summary` | `ADMIN` |
| GET | `/api/v1/admin/analytics/operational` | `ADMIN` |
| GET | `/api/v1/admin/config` | `ADMIN` |
| PATCH | `/api/v1/admin/config` | `ADMIN` |

---

## 8. Authentication Instructions

1. Authenticate via `POST /api/v1/auth/login` with demo credentials (password `demo123`):
   - `student01@demo.local` (`STUDENT`)
   - `staff01@demo.local` (`STAFF`)
   - `kitchen01@demo.local` (`KITCHEN`)
   - `admin01@demo.local` (`ADMIN`)
2. Send `Authorization: Bearer <access_token>` on all protected endpoints.
3. Mutating endpoints (`POST /orders`, `POST /orders/{id}/book-slot`, `POST /payments`, `POST /rescue/offers/{id}/claim`) require `Idempotency-Key: <uuid>`.

---

## 9. Error Format

All error responses follow:

```json
{
  "error": {
    "code": "SLOT_FULL",
    "message": "The selected pickup slot is full.",
    "details": {},
    "request_id": "r_1a2b3c4d5e6f"
  }
}
```

---

## 10. Background Jobs

A single-process APScheduler job runs every **30 seconds** (`max_instances=1`, `coalesce=True`):
1. **Expire HELD Reservations**: Marks expired `HELD` reservations `EXPIRED`, decrements `pickup_slots.booked`, releases `inventory.reserved`, releases `workload_reservations`, and marks the order `EXPIRED`.
2. **No-Show Detection**: Flags `READY` orders past `grace_min` as `NO_SHOW_FLAGGED`, applies `no_show_reliability_penalty`, and creates a `rescue_offers` entry only if the food remains within `min(item.safe_hold_minutes, max_hold_minutes)`.
3. **Rescue Offer Expiration**: Marks open rescue offers `EXPIRED` when `expires_at` or `safe_until` has passed.
4. **AI Pending Action Expiration**: Marks expired `PENDING` assistant confirmations `EXPIRED`.
5. **Pickup Reminders**: Emits deduplicated `PICKUP_REMINDER` notifications for `CONFIRMED`/`READY` orders approaching their pickup slot window.

---

## 11. Gemini Configuration

- Set `GEMINI_API_KEY` and optionally `GEMINI_MODEL` (default `gemini-2.5-flash`) in `backend/.env`.
- Approved tools: `search_menu`, `check_item_availability`, `get_order_status`, `get_available_slots`, `request_order_cancellation`.
- Rate-limited to **20 requests/minute** per authenticated user.
- Tool cap: **4 tool calls per turn**.
- Cancellations always require explicit confirmation via `/api/v1/assistant/actions/{id}/confirm`.

---

## 12. Test Commands

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest -v
```

---

## 13. Frontend Integration Instructions

Configure Vite environment variables:

```env
VITE_USE_MOCK=false
VITE_API_BASE_URL=http://localhost:8000/api/v1
```

All money fields are integer `paise`, all timestamps are UTC ISO-8601 (`Z`), mock payments report `"provider": "MOCK"`, and analytics report `"label": "SIMULATED"`.

### Contract Examples

1. **Login Request (`POST /api/v1/auth/login`)**:
```json
{
  "email": "student01@demo.local",
  "password": "demo123"
}
```

2. **JWT Header**:
```http
Authorization: Bearer <access_token>
```

3. **Menu Response (`GET /api/v1/menu`)**:
```json
[
  {
    "id": 1,
    "name": "Masala Dosa",
    "category": "Dosa",
    "price_paise": 4500,
    "stock_available": 25,
    "is_available": true,
    "cook_to_order": false
  }
]
```

4. **Order Creation Response (`POST /api/v1/orders`, requires `Idempotency-Key`)**:
```json
{
  "id": 1,
  "status": "PLACED",
  "total_paise": 9000,
  "items": [
    {
      "id": 1,
      "item_id": 1,
      "name": "Masala Dosa",
      "unit_price_paise": 4500,
      "qty": 2,
      "line_total_paise": 9000
    }
  ]
}
```

5. **Slot Listing Response (`GET /api/v1/slots?lane=STUDENT`)**:
```json
[
  {
    "id": 1,
    "starts_at": "2026-12-18T06:00:00Z",
    "ends_at": "2026-12-18T06:05:00Z",
    "capacity": 30,
    "booked": 0,
    "remaining": 24,
    "is_exceptional_final": false
  }
]
```

6. **Slot Booking Response (`POST /api/v1/orders/{id}/book-slot`, requires `Idempotency-Key`)**:
```json
{
  "reservation_id": 1,
  "status": "HELD",
  "expires_at": "2026-12-18T05:55:00Z",
  "slot": {
    "id": 1,
    "starts_at": "2026-12-18T06:00:00Z",
    "ends_at": "2026-12-18T06:05:00Z",
    "capacity": 30,
    "booked": 1,
    "remaining": 23,
    "is_exceptional_final": false
  }
}
```

7. **Payment Response (`POST /api/v1/payments`, requires `Idempotency-Key`)**:
```json
{
  "payment_id": 1,
  "status": "SUCCESS",
  "provider": "MOCK",
  "token": {
    "token_no": 1,
    "qr": "SMARTCANTEEN:1:1:..."
  }
}
```

8. **Kitchen Board Response (`GET /api/v1/kitchen/board`)**:
```json
{
  "PLACED": [],
  "CONFIRMED": [
    {
      "order_id": 1,
      "lane": "STUDENT",
      "status": "CONFIRMED",
      "token_no": 1,
      "slot_id": 1,
      "slot_starts_at": "2026-12-18T06:00:00Z",
      "slot_ends_at": "2026-12-18T06:05:00Z",
      "assigned_stations": ["Dosa Grill"],
      "total_prep_min": 8.0,
      "estimated_ready_at": "2026-12-18T06:00:00Z",
      "items": [
        {
          "item_id": 1,
          "name": "Masala Dosa",
          "qty": 2,
          "prep_time_min": 8.0,
          "station_name": "Dosa Grill"
        }
      ]
    }
  ],
  "PREPARING": [],
  "READY": []
}
```

9. **Rescue Offer Response (`GET /api/v1/rescue/offers`)**:
```json
[
  {
    "id": 1,
    "item_name": "Masala Dosa",
    "qty": 1,
    "price_paise": 2250,
    "expires_at": "2026-12-18T06:30:00Z"
  }
]
```

10. **Assistant Response (`POST /api/v1/assistant/chat`)**:
```json
{
  "reply": "Would you like me to request cancellation of order #1?",
  "pending_action": {
    "id": 1,
    "tool": "request_order_cancellation",
    "summary": "Request cancellation of order #1"
  }
}
```

11. **Admin Analytics Response (`GET /api/v1/admin/analytics/summary`)**:
```json
{
  "label": "SIMULATED",
  "baseline": {
    "avg_wait_min": 18.4,
    "avg_queue_len": 24.6
  },
  "smart": {
    "avg_wait_min": 7.8,
    "avg_queue_len": 9.2
  }
}
```

---

## 14. Implementation Status & Known Limitations

### Implementation Status

| Capability | Status | Notes |
|---|---|---|
| Auth, JWT & RBAC | `IMPLEMENTED` | `POST /api/v1/auth/login`, `bcrypt`, HS256 JWT, ownership & role checks |
| Menu & Inventory | `IMPLEMENTED` | `on_hand - reserved`, atomic reservations, deductions, restorations, audit logs |
| Orders & Cancellation | `IMPLEMENTED` | Idempotent `POST /api/v1/orders`, `POST /api/v1/orders/{id}/cancel` |
| Smart Buffer & Slot Booking | `IMPLEMENTED` | `counters * floor(slot_minutes / handover_min)`, `ceil` offline floor, daily generator (`python -m app.generate_slots`) |
| BITA & Reliability Policy | `IMPLEMENTED` | Per-booking 5-stage evaluation (`50 + urgency + reliability + aging`), `RELIABILITY_RESTRICTION` (403), `TIMETABLE_INFEASIBLE` (422) |
| Kitchen Status & QR Verify | `IMPLEMENTED` | Board, `PREPARING -> READY -> COLLECTED`, QR verify endpoint at `POST /api/v1/kitchen/tokens/verify` |
| No-Show & Food Rescue | `IMPLEMENTED` | 30s scheduler, `safe_until` safety gate, atomic rescue claims |
| Gemini Tools & Assistant | `IMPLEMENTED` | 5 allow-listed tools, explicit confirmation gate, fallback mode |
| Admin Config & Analytics | `IMPLEMENTED` | Fractional `handover_min`, audited config, `SIMULATED` & `OPERATIONAL` analytics |
| Payments | `MOCKED` | Mock-only (`provider = "MOCK"`); no real payment gateway |
| Notifications | `MOCKED` | In-app SQLite notifications (`GET /api/v1/notifications`); no SMS/email/push provider |
| Cart | `PLANNED` | Not built (clients submit item list on order creation) |
| Timetable & Calendar Exceptions | `PLANNED` | Not built |
| Campus Planner | `PLANNED` | Not built |
| Refunds | `PLANNED` | Not built |
| Group Orders | `PLANNED` | Not built |
| Offline Sync | `PLANNED` | Not built |
| Privacy / Deletion | `PLANNED` | Not built |
| Rescheduling | `PLANNED` | Not built |
| ETA / EWMA | `PLANNED` | Not built |
| Per-Item Station Scheduling | `PLANNED` | Not built (aggregate station workload per slot is implemented instead) |
| Pooled Batch BITA | `PLANNED` | Not built |
| Simulator Endpoint | `PLANNED` | Not built (reads stored `simulation_runs` rows only) |
| Register / Refresh Endpoints | `PLANNED` | Not built |

### Explicit Implementation Notes & Limitations

- **BITA Simplification**: BITA uses a simplified bounded priority formula (`50 + urgency + reliability + aging`) with per-booking evaluation, **not** the blueprint's pooled `U_MAX`/aging batch algorithm.
- **QR Verification Endpoint**: Kitchen/admin QR verification is exposed at `POST /api/v1/kitchen/tokens/verify`.
- **External Integrations**: **Gemini was never tested live** (verified only in fallback mode and with a mocked `FakeGeminiClient` tool loop because `GEMINI_API_KEY` is unset), and **payments are mock** (`provider = "MOCK"`).
- **Single-Worker Scope**: The in-process APScheduler background scheduler and `/api/v1/assistant/chat` sliding-window rate limiter require running **1 Uvicorn worker** (`uvicorn app.main:app --reload`).
