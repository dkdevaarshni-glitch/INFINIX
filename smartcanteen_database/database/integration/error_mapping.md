# SmartCanteen Database Error Mapping (`/api/v1`)

Every domain/database failure raised by `database/db_helpers.py` is an instance of `SmartCanteenDBError(code, message, details)`.
Calling `exc.to_api_error(request_id=...)` produces the exact shared `/api/v1` error payload:

```json
{
  "error": {
    "code": "SLOT_FULL",
    "message": "Pickup slot has reached full capacity.",
    "details": {"slot_id": 15},
    "request_id": "r_1"
  }
}
```

## HTTP Status Mapping Table

| `SmartCanteenDBError.code` | HTTP Status | Triggering Scenarios |
|---|---|---|
| `UNAUTHORIZED` | `401` | User missing, invalid credentials, inactive user where authentication required |
| `FORBIDDEN` | `403` | Ownership mismatch (order/AI conversation/notification), unauthorized role (`STUDENT` attempting `collect_order`, `adjust_inventory`, `process_no_show`, or self-assigning `ADMIN`/`KITCHEN`) |
| `ORDER_NOT_FOUND` | `404` | `order_id` does not exist |
| `INVALID_QR_TOKEN` | `400` | Missing token, already `COLLECTED`/`CANCELLED`/`EXPIRED` token, or wrong `qr_secret` |
| `PAYMENT_FAILED` | `402` | Payment failure condition |
| `SLOT_FULL` | `409` | Pickup slot `booked == capacity` or slot `CLOSED` |
| `OUT_OF_STOCK` | `409` | `inventory.on_hand - inventory.reserved < qty`, unavailable item, or admin adjustment below `reserved` |
| `OFFER_TAKEN` | `409` | Rescue offer already claimed (`CLAIMED`) |
| `WORKLOAD_LIMIT_EXCEEDED` | `409` | Shared physical kitchen station (`window_station_workload`) or lane counter workload exceeded |
| `INVALID_ORDER_STATUS` | `409` | Illegal order/reservation/AI action state transition |
| `IDEMPOTENCY_CONFLICT` | `409` | Same `idempotency_key` reused with mismatched user/order/slot, duplicate payment, duplicate feedback, or replayed AI action |
| `OFFER_EXPIRED` | `410` | Rescue offer past `expires_at` or server-trusted `safe_until` |
| `RESERVATION_EXPIRED` | `410` | `HELD` slot reservation or `ai_pending_actions` past `expires_at` |
| `VALIDATION_ERROR` | `422` | Empty items, `qty <= 0`, invalid lane/role/rating/category, missing `idempotency_key`, no-show before grace deadline |
| `RATE_LIMITED` | `429` | Rate limiter (FastAPI middleware layer) |
| `BACKUP_CORRUPT` / `SCHEMA_VERSION_MISMATCH` / `WAL_INIT_FAILED` / `MIGRATIONS_MISSING` / `MIGRATION_CHECKSUM_MISMATCH` | `500` | Startup WAL/migration/schema-version mismatch or corrupt backup file (see [database_error_registry.md](../docs/database_error_registry.md)) |

## Additional Architecture Error Codes (Schema v8)

| Code | HTTP | Owner | Behavior |
|---|---|---|---|
| `RELIABILITY_RESTRICTION` | `403` | DB / Backend | Raised by `check_reliability_policy(..., enforce=True)` when score < `reliability.restriction_threshold` (default `60`) |
| `TIMETABLE_INFEASIBLE` | `422` | FastAPI Planner | Computed return + safety buffer misses next class start |
| `INVALID_SLOT_CONFIG` | `422` | FastAPI Slot Gen | Unequal non-final slot durations or invalid break window |
| `ALREADY_PAID` | `200` (idempotent) | FastAPI `/payments` | Return existing succeeded payment/token idempotently on duplicate `idempotency_key` or `callback_ref` |
