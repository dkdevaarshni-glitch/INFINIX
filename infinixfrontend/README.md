# SmartCanteen Frontend

Smart Campus Canteen Pre-Ordering and Intelligent Pickup Management System built with React, Vite, Tailwind CSS, Axios, Recharts, and `qrcode.react`.

## Setup

```bash
cd frontend
npm install
npm run dev
```

## Environment Configuration

Configured in `.env` (see `.env.example`):

```env
VITE_API_BASE_URL=http://localhost:8000/api/v1
```

## Scripts

- `npm run dev` — Start Vite dev server on `http://localhost:5173` (proxies `/api` to `http://localhost:8000`)
- `npm run build` — Production build
- `npm test` — Run API client & service contract test suite (uses an Axios test adapter)

## Run and Demo Checklist

1. Start the FastAPI backend on `http://localhost:8000` (or update `VITE_API_BASE_URL` in `.env` if hosted elsewhere).
2. In `frontend/`, run `npm install`.
3. Start the frontend with `npm run dev` and open `http://localhost:5173`.
4. Walk through the end-to-end demo flow:
   - **Login** (`/login`) → sign in with Student, Staff, Kitchen, or Admin credentials (demo chips fill `student01@demo.local`, `student07@demo.local`, `staff01@demo.local`, `kitchen01@demo.local`, `admin01@demo.local` with `demo123`).
   - **Menu** (`/menu`) → search, filter by category/availability, add available items to cart.
   - **Cart** (Cart Drawer) → adjust quantities, verify `₹` subtotals/total, click **Proceed to Checkout**.
   - **Checkout & Slot** (`/checkout`) → review cart (or choose whether to resume an existing unpaid order), place order, select pickup lane/slot (handling `SLOT_FULL` alternatives and `OUT_OF_STOCK` if returned), reserve slot.
   - **Payment & Token/QR** (`/checkout` → `/orders/:id`) → complete **MOCK PAYMENT** before hold expiry, verify token number and QR code, track 5-second live status updates.
   - **Kitchen** (`/kitchen`, `/kitchen/orders`) → sign in as `kitchen01@demo.local`, transition orders (`PREPARING` → `READY` → `COLLECTED`).
   - **Food Rescue** (`/rescue`) → claim surplus offers, verify `OFFER_TAKEN`/`OFFER_EXPIRED` handling.
   - **Admin** (`/admin`, `/admin/queues`, `/admin/config`, `/admin/analytics`, `/admin/bita-logs`) → update configuration, inspect theoretical capacity preview, view **SIMULATED** analytics charts, and verify BITA log unavailability state.

## API Contract Notes

- All backend requests go solely through `src/services/apiClient.js`.
- Currency values are integer `price_paise` / `total_paise` and formatted to `₹` only at display time.
- Timestamps are UTC ISO-8601 from the backend and formatted in the user's local timezone for display only.
- Mutating operations (`POST /orders`, `POST /orders/{id}/book-slot`, `POST /payments`, `POST /rescue/offers/{id}/claim`) attach `Idempotency-Key` headers generated via `crypto.randomUUID()`.
- Payment step displays **MOCK PAYMENT** (matching the backend's `MOCK` provider) and impact analytics charts display **SIMULATED**.
- BITA logs UI displays an unavailable state until a dedicated backend endpoint is exposed.

## Backend Integration Notes

- **`GET /kitchen/board`** (`src/utils/kitchenBoard.js`):
  - Unwraps one level when wrapped under a single wrapper key among `data`, `result`, `board`, `columns`, or `groups`.
  - Tolerates flat order arrays at root or under `orders`, `items`, or `results`, grouping by each order's `status` (`PLACED` and `CONFIRMED` merged and deduplicated by `id`; `PREPARING`; `READY`; `COLLECTED`).
  - Tolerates grouped object keys in any case (`placed`, `confirmed`, `placed_or_confirmed`, `placed / confirmed`, `preparing`, `ready`, `collected`), merging and deduplicating `PLACED` + `CONFIRMED`.
  - Passes through `stations`, `prep_load`, and `prep_capacity` (at root or inside wrapper) and per-order `priority` when provided.
  - Flags `unrecognized: true` with `received_keys` for unknown non-empty payloads so Kitchen pages display a visible warning instead of an empty board.
- **`409 SLOT_FULL` `error.details`** (`src/utils/errorHandler.js`):
  - Tolerates alternative slot lists under `alternatives`, `alternative_slots`, `alternate_slots`, `suggested_slots`, or `suggestions`.
  - Entries may be full slot objects (`id`/`slot_id`, `starts_at`, `ends_at`, `capacity`, `booked`, `remaining`) or slot ID strings / `{ id }` objects matched against freshly fetched `GET /slots`.
- **Hold-expiry fields on `GET /orders/{id}`** (`src/utils/dateTime.js`):
  - `getHoldExpiry(order)` checks in order: `order.reservation?.expires_at`, `order.slot_reservation?.expires_at`, `order.reservation_expires_at`, `order.hold_expires_at`, `order.expires_at`.
  - If a `SLOT_HELD` order has no valid future expiry, payment is blocked and the user is returned to slot selection.
- **Payment statuses on `POST /payments`** (`src/services/paymentService.js`):
  - Only `status === 'SUCCESS'` is treated as paid, followed by `GET /orders/{id}` verification.
  - Definite failures (`FAILED`, `DECLINED`, `CANCELLED`, `ERROR`, or deterministic HTTP errors) reset the idempotency key so retries use a new key.
  - Uncertain results (`PENDING`, unknown status, `TIMEOUT`, `NETWORK_ERROR`) retain the same `Idempotency-Key` and verify `GET /orders/{id}` before allowing a safe retry.
