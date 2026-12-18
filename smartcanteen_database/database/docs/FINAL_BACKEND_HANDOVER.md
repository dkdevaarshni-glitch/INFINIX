# SmartCanteen Final Backend Handover Guide (FastAPI)

**Authoritative Active Contract**: [`database/integration/DATABASE_CONTRACT_V3.md`](../integration/DATABASE_CONTRACT_V3.md)  
**Companion Registries**: [`database_function_registry.md`](database_function_registry.md) (110 public + 14 private functions), [`database_status_registry.md`](database_status_registry.md), [`database_error_registry.md`](database_error_registry.md)  
**Creating Backups**: [`database/backups/<your_backup_file>.db`](../backups/<your_backup_file>.db)

---

## 1. Importing & Initializing the Database Layer

Ensure `database/` is on `sys.path` (or import as `from database import db_helpers`):

```python
import sys
from pathlib import Path
from typing import Iterator
import sqlite3
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

DB_DIR = Path(__file__).resolve().parents[1] / "database"
if str(DB_DIR) not in sys.path:
    sys.path.insert(0, str(DB_DIR))

from db_helpers import (
    SmartCanteenDBError,
    get_conn,
    init_db,
    managed_conn,
    validate_schema_version,
)

app = FastAPI(title="SmartCanteen API", root_path="/api/v1")

@app.on_event("startup")
def on_startup() -> None:
    db_path = init_db(reset=False)
    with managed_conn(db_path) as conn:
        validate_schema_version(conn, expected_version=8)

def get_db() -> Iterator[sqlite3.Connection]:
    """Per-request dependency: fresh connection closed on response completion."""
    conn = get_conn()
    try:
        yield conn
    finally:
        conn.close()
```

---

## 2. Mandatory Connection, Transaction & Deployment Rules

1. **One Connection Per Request / Thread**: Never store or share a `sqlite3.Connection` globally across FastAPI routes or concurrent tasks (`check_same_thread=True`).
2. **Do Not Write Raw DML Against Protected Tables**: Always invoke `db_helpers.py` functions. Every write helper owns its `BEGIN IMMEDIATE` transaction, `RLock` coordination, `audit_logs` write, and optimistic/conditional concurrency check.
3. **Nested Writes Inside AI Executors**: When `confirm_and_execute_ai_action(conn, pending_action_id, user_id, executor_fn)` calls `executor_fn(tx_conn, uid, tool, args)`, pass `tx_conn` directly to downstream helpers (e.g., `cancel_order(tx_conn, ...)`). Same-connection nesting executes via SQLite `SAVEPOINT`s atomically; opening a second independent write connection raises `VALIDATION_ERROR`.
4. **Single-Worker Production Server Requirement (CRITICAL)**: Deploy with **`uvicorn main:app --workers 1`**. `_WRITE_LOCKS` uses an in-process `threading.RLock`; multiple worker processes do not share in-memory locks across OS process boundaries.

---

## 3. Global `/api/v1` Error Handling

Register one exception handler mapping every `SmartCanteenDBError` via `exc.to_api_error(request_id)` (full mapping in [`database_error_registry.md`](database_error_registry.md) and [`error_mapping.md`](../integration/error_mapping.md)):

```python
ERROR_HTTP_MAP = {
    "UNAUTHORIZED": 401,
    "FORBIDDEN": 403,
    "RELIABILITY_RESTRICTION": 403,
    "ORDER_NOT_FOUND": 404,
    "INVALID_QR_TOKEN": 400,
    "PAYMENT_FAILED": 402,
    "SLOT_FULL": 409,
    "OUT_OF_STOCK": 409,
    "OFFER_TAKEN": 409,
    "WORKLOAD_LIMIT_EXCEEDED": 409,
    "INVALID_ORDER_STATUS": 409,
    "IDEMPOTENCY_CONFLICT": 409,
    "OFFER_EXPIRED": 410,
    "RESERVATION_EXPIRED": 410,
    "VALIDATION_ERROR": 422,
    "TIMETABLE_INFEASIBLE": 422,
    "INVALID_SLOT_CONFIG": 422,
    "RATE_LIMITED": 429,
    "BACKUP_CORRUPT": 500,
    "SCHEMA_VERSION_MISMATCH": 500,
    "WAL_INIT_FAILED": 500,
    "MIGRATIONS_MISSING": 500,
    "MIGRATION_CHECKSUM_MISMATCH": 500,
}

@app.exception_handler(SmartCanteenDBError)
async def db_error_handler(request: Request, exc: SmartCanteenDBError) -> JSONResponse:
    req_id = getattr(request.state, "request_id", "r_1")
    return JSONResponse(
        status_code=ERROR_HTTP_MAP.get(exc.code, 400),
        content=exc.to_api_error(request_id=req_id),
    )
```

---

## 4. Exact Backend Responsibilities Outside `db_helpers.py`

1. **JWT Authentication & Authorization**: Minting/validating JWTs, hashing `jti` (`hash_qr_secret`) for `create_user_session()` / `get_user_session()`, enforcing `min_length >= 8` on public passwords, never passing `allow_privileged=True` to `create_user()` outside `ADMIN` routes, and protecting read-only admin helpers (`get_admin_analytics`, `get_audit_history`, `get_role_audit_history`, `get_bita_admin_report`, `get_preparation_queue`, `get_kitchen_workload`, `get_complaints(user_id=None)`).
2. **BITA & Campus Scheduling Math**: Read `get_user_timetable_for_date`, `get_break_periods`, `get_scheduling_rules`, and `get_available_slots` (`include_exceptional=True` only on buffer escalation), compute priorities & routes in Python, then persist via `save_bita_decision()`.
3. **Gemini AI SDK & Background Tasks**: Invoke Gemini API outside any DB write transaction; stage tool proposals via `create_ai_pending_action(..., conversation_id=conv_id)`; run periodic background cleanup (`cleanup_expired_reservations`, `cleanup_expired_sessions`, `cleanup_expired_password_reset_tokens`).

---

## 5. Runnable Handover Workflows

All 15 copy-ready integration workflows—covering connection opening, user/session lookup, menu retrieval, ordering (`STUDENT`/`OFFLINE` POS), regular & buffer slot booking, status updates, payment failure/success, refunds (`cancel_order` & `record_rescue_recovery_refund`), QR verification/collection, no-show, rescue claim, AI pending action + nested confirmation, complaints, menu admin, and analytics—are verified in [`database/integration/backend_usage_examples.py`](../integration/backend_usage_examples.py) and [`database/integration/integration_examples.py`](../integration/integration_examples.py).
