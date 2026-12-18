# SmartCanteen TiDB Cloud Database Integration Contract

**Target Engine**: TiDB Cloud Serverless (`8.0.11-TiDB-v8.5.3-serverless`, InnoDB, `utf8mb4_unicode_ci`)  
**Schema Version**: `8` (`schema_migrations.version = 8`, `50` base tables, `12` views)  
**Authoritative Modules**:
- Connection & TLS: [`database/tidb_connection.py`](../tidb_connection.py)
- Domain Helpers: [`database/tidb/db_helpers_tidb.py`](db_helpers_tidb.py)
- DDL Schema: [`database/tidb/schema.sql`](schema.sql)
- Migration Utility: [`database/tidb/migrate_sqlite_to_tidb.py`](migrate_sqlite_to_tidb.py)

> **Contract Parity**: Preserves [`DATABASE_CONTRACT_V3.md`](../integration/DATABASE_CONTRACT_V3.md), [`database_function_registry.md`](../docs/database_function_registry.md), [`database_status_registry.md`](../docs/database_status_registry.md), and [`error_mapping.md`](../integration/error_mapping.md) for the `/api/v1` FastAPI backend.

---

## 1. Environment Variables & Security Configuration

Configure via local `.env` (gitignored) or deployment secret injection. Never hardcode passwords or commit `.env` files.

| Variable | Required | Example / Purpose |
|---|---|---|
| `TIDB_HOST` | Yes | `gateway01.ap-northeast-1.prod.aws.tidbcloud.com` |
| `TIDB_PORT` | Yes | `4000` |
| `TIDB_USER` | Yes | Least-privilege app user (e.g., `<tenant>.smartcanteen_app`) |
| `TIDB_PASSWORD` | Yes | Database user password (never logged or returned) |
| `TIDB_DATABASE` | Yes | `smartcanteen` |
| `TIDB_SSL_CA` | Yes | Path to trusted CA bundle (defaults to `certifi.where()` if blank; `CERT_REQUIRED` + `check_hostname=True` always enforced) |
| `TIDB_CONNECT_TIMEOUT` | Optional | Default `10` seconds |
| `TIDB_READ_TIMEOUT` | Optional | Default `30` seconds |
| `TIDB_WRITE_TIMEOUT` | Optional | Default `30` seconds |

---

## 2. FastAPI Connection Lifecycle & Helper Imports

FastAPI routes must **never** import SQLite `database.db_helpers` in production or embed raw SQL in route handlers. Always import from `database.tidb.db_helpers_tidb`:

```python
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from database.tidb import db_helpers_tidb as db
from database.tidb_connection import check_tidb_health


def get_db():
    with db.managed_conn() as conn:
        yield conn


@app.exception_handler(db.SmartCanteenDBError)
def handle_db_error(request: Request, exc: db.SmartCanteenDBError):
    status_code = ERROR_HTTP_STATUS_MAP.get(exc.code, 400)
    request_id = getattr(request.state, "request_id", "r_1")
    return JSONResponse(status_code=status_code, content=exc.to_api_error(request_id=request_id))
```

### Startup Verification

On FastAPI startup (lifespan hook), verify connectivity and schema version (without calling `init_db(reset=True)`):

```python
with db.managed_conn() as conn:
    health = check_tidb_health(conn)
    assert health["ok"] and health["foreign_keys_enabled"]
    db.validate_schema_version(conn, expected_version=8)
```

---

## 3. Sync vs Async Access & Multi-Worker Deployment

- `PyMySQL` is **synchronous**.
- **Recommended FastAPI pattern**:
  - Define DB-backed FastAPI endpoints as synchronous `def` functions so Starlette/FastAPI automatically runs each request in the AnyIO worker threadpool without blocking the asyncio event loop.
  - Inside `async def` endpoints (such as Gemini async HTTP calls), wrap DB helper calls with `await anyio.to_thread.run_sync(...)` or `fastapi.concurrency.run_in_threadpool(...)` — never share a single `pymysql.Connection` across concurrent threads.
- **Multi-Worker Support**:
  - Unlike SQLite (`--workers 1` required due to process-local `_WRITE_LOCKS`), TiDB Cloud coordinates locks transactionally in the cluster. FastAPI may deploy with `--workers N` (`uvicorn main:app --workers 4`).

---

## 4. Connection Pooling Guidance

- `managed_conn()` opens a TLS-verified connection per request and closes it reliably on exit (`finally: conn.close()`).
- For higher throughput or lower TLS handshake overhead (~50–100 ms per handshake), add a thread-safe pool (e.g., `dbutils.pooled_db.PooledDB` or SQLAlchemy `QueuePool` wrapping `get_tidb_connection`) with:
  - `ping=1` (or pre-ping on checkout) to handle TiDB Cloud Serverless idle connection timeouts
  - `pool_recycle=300` seconds
  - `maxconnections` sized to `workers * threadpool_size` within TiDB Cloud connection limits.

---

## 5. Transaction Management & Concurrency Rules

1. **Snapshot Isolation Outside Transactions**: Connections open with `autocommit=True` (`SET SESSION time_zone = '+00:00'`, `ONLY_FULL_GROUP_BY`, `STRICT_TRANS_TABLES`). Standalone `SELECT`s always read the latest committed state without lingering in stale `REPEATABLE-READ` snapshots.
2. **Explicit Write Transactions**: `begin_immediate(conn)` delegates to `tidb_transaction(conn)` (`autocommit=False` + `START TRANSACTION` -> `COMMIT` / `ROLLBACK`).
3. **Nested Writes (AI Confirmation)**: Nested calls on the same `conn` (e.g., `confirm_and_execute_ai_action` invoking `cancel_order`) use `SAVEPOINT` / `RELEASE SAVEPOINT` / `ROLLBACK TO SAVEPOINT`. Always pass the provided `conn` to downstream helpers.
4. **Row Locking & Retries**: Critical mutations (`create_order`, `reserve_pickup_slot`, `confirm_payment`, `cancel_order`, `collect_order`, `claim_rescue_offer`, `adjust_inventory`) use deterministic lock ordering, `SELECT ... FOR UPDATE`, atomic conditional `UPDATE ... WHERE`, and `_run_txn_with_retry` (retrying MySQL/TiDB errnos `1205, 1213, 8022, 8028, 9007` and `uq_tokens_date_lane_no` races).

---

## 6. TiDB Compatibility Notes & Differences from SQLite

1. **No SQL Triggers / `CHECK` Enforcement OFF**: TiDB Serverless `v8.5.3` does not support `CREATE TRIGGER` and has `tidb_enable_check_constraint = OFF`. All 12 SQLite trigger rules (order transition graph, cumulative refund cap, append-only audit/role/reliability tables, `system_config` numeric checks, timetable overlap detection) and `CHECK` constraints are enforced inside `db_helpers_tidb.py`. **Never bypass `db_helpers_tidb.py` with raw DML.**
2. **Partial Unique Indexes**: Implemented via `VIRTUAL` generated columns + `UNIQUE KEY` (`uq_payments_order_succeeded`, `uq_rescue_offer_active_item`, `uq_ai_action_success`, `uq_carts_one_active_per_user`) and native nullable `UNIQUE KEY` (`uq_payments_callback_ref`).
3. **Omitted File-Only Helpers**: `resolve_db_path`, `backup_database`, and `restore_database` are SQLite-file-specific and intentionally omitted; backups/point-in-time recovery are managed by TiDB Cloud Serverless. `init_db(reset=True)` is disabled by default on TiDB to prevent accidental table/data loss.

---

## 7. Health Check, Verification & Migration Commands

```powershell
# 1. Verify DNS, TLS 1.3, authentication, database selection, and temp-table R/W/rollback
python -m database.tidb_connection

# 2. Migrate read-only SQLite V8 database to TiDB Cloud and verify parity
python -m database.tidb.migrate_sqlite_to_tidb --sqlite-path database/smartcanteen.db

# 3. Run TiDB integration & concurrency tests against isolated smartcanteen_test DB
python -m pytest database/tidb/tests -v --tb=short
```

---

## 8. Least-Privilege Deployment Grants

Run once as cluster admin (outside application runtime):

```sql
CREATE USER IF NOT EXISTS '<tenant>.smartcanteen_app'@'%' IDENTIFIED BY '<strong-random-password>';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE TEMPORARY TABLES
    ON smartcanteen.* TO '<tenant>.smartcanteen_app'@'%';
FLUSH PRIVILEGES;
```

- **App runtime**: use `<tenant>.smartcanteen_app` (no `DROP`, `ALTER`, `CREATE USER`, or `GRANT OPTION`).
- **Schema migrations / admin**: use administrative credentials only during controlled maintenance windows.
- **Responsibility Split**:
  - **FastAPI Backend**: JWT auth, route authorization, BITA scoring math, Gemini API calls, HTTP error mapping.
  - **TiDB Database Layer**: Persistent relational storage, foreign keys, unique guards, atomic inventory/slot/workload locking, audit ledgers.
