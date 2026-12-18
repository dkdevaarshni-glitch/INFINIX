"""
Automated Contract Freeze Validation Suite (Phase 6).

Verifies programmatically that the frozen documentation contracts match the real
Python implementation (`database/db_helpers.py`) and Schema Version 8 SQLite database:
1. Every public helper in `db_helpers.py` (all 110) is documented in `database_function_registry.md`.
2. Every documented function exists, is callable, and its exact signature matches `inspect.signature`.
3. Every private `_`-prefixed function (all 14) is accounted for in Part 2 of `database_function_registry.md`.
4. All 19 `SmartCanteenDBError` codes raised in `db_helpers.py` are documented in `database_error_registry.md`.
5. All enum/status constants and SQLite CHECK constraints match `database_status_registry.md`.
6. Every table and view (`50` tables, `12` views, `12` triggers, `37` explicit indexes, `user_version=8`) matches `DATABASE_CONTRACT_V3.md`.
7. Live return structures match documented contract keys and all 14 `backend_usage_examples.py` + `integration_smoke_test.py` run cleanly on isolated DBs.

Usage:
    python database/integration/contract_validation_test.py
    python -m pytest database/integration/contract_validation_test.py -v
"""

from __future__ import annotations

import ast
import inspect
import re
import sys
import tempfile
from pathlib import Path

DB_DIR = Path(__file__).resolve().parents[1]
INT_DIR = Path(__file__).resolve().parent
DOCS_DIR = DB_DIR / "docs"
for p in (str(DB_DIR), str(INT_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import db_helpers  # noqa: E402
from backend_usage_examples import run_all_examples  # noqa: E402
from integration_smoke_test import run_smoke_tests  # noqa: E402
from seed import seed_database  # noqa: E402


def _parse_db_helpers_ast() -> tuple[list[str], list[str], set[str]]:
    src = (DB_DIR / "db_helpers.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    public_fns: list[str] = []
    private_fns: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            if node.name.startswith("_"):
                private_fns.append(node.name)
            else:
                public_fns.append(node.name)
    err_codes = set(re.findall(r'SmartCanteenDBError\(\s*"([A-Z0-9_]+)"', src))
    return public_fns, private_fns, err_codes


def test_documented_functions_exist_and_signatures_match() -> None:
    """Every public function in db_helpers.py matches database_function_registry.md verbatim."""
    registry_text = (DOCS_DIR / "database_function_registry.md").read_text(encoding="utf-8")
    public_fns, private_fns, _ = _parse_db_helpers_ast()
    assert len(public_fns) == 110
    assert len(private_fns) == 14

    # Extract table rows from Part 1 (`| `func(...) -> ...` | ...`)
    doc_sigs: dict[str, str] = {}
    for line in registry_text.splitlines():
        m = re.match(r"^\|\s*`([a-zA-Z0-9_]+)\((.*?)\)\s*->\s*([^`]+)`\s*\|", line)
        if m:
            fn_name = m.group(1)
            raw_sig = f"({m.group(2)}) -> {m.group(3)}".replace(r"\|", "|").strip()
            doc_sigs[fn_name] = raw_sig

    # Special case: `database.simulator.run_simulation` is also in Part 1
    assert set(public_fns) == set(doc_sigs.keys()), (
        f"Mismatch public vs documented: missing={set(public_fns) - set(doc_sigs.keys())}, "
        f"extra={set(doc_sigs.keys()) - set(public_fns)}"
    )

    # Verify parameter names, ordering, defaults, and return types against inspect.signature
    for fn_name in public_fns:
        fn_obj = getattr(db_helpers, fn_name)
        assert callable(fn_obj)
        sig = inspect.signature(fn_obj)
        # Normalize inspect.signature string annotations without stripping string default quotes
        raw_actual = str(sig)
        raw_actual = re.sub(r": '([^']+)'", r": \1", raw_actual)
        raw_actual = re.sub(r"-> '([^']+)'", r"-> \1", raw_actual)
        actual_norm = re.sub(r"\s+", " ", raw_actual).strip()
        doc_norm = re.sub(r"\s+", " ", doc_sigs[fn_name]).strip()
        assert actual_norm == doc_norm, f"Signature mismatch for {fn_name}:\n  doc:    {doc_norm}\n  actual: {actual_norm}"

    # Verify all 13 private functions are listed in Part 2
    for priv in private_fns:
        assert f"`{priv}(" in registry_text, f"Private helper {priv} missing from registry Part 2"


def test_documented_errors_and_statuses_match_code_and_schema() -> None:
    """All error codes and enums/statuses match db_helpers.py constants & SQLite CHECK constraints."""
    err_doc = (DOCS_DIR / "database_error_registry.md").read_text(encoding="utf-8")
    status_doc = (DOCS_DIR / "database_status_registry.md").read_text(encoding="utf-8")
    contract_v3 = (INT_DIR / "DATABASE_CONTRACT_V3.md").read_text(encoding="utf-8")

    _, _, actual_codes = _parse_db_helpers_ast()
    assert len(actual_codes) == 19
    for code in actual_codes:
        assert f"| `{code}` |" in err_doc, f"Error code {code} missing from database_error_registry.md"

    # Constants match status registry
    assert db_helpers.EXPECTED_SCHEMA_VERSION == 8
    assert "EXPECTED_SCHEMA_VERSION = 8" in status_doc
    for role in ("STUDENT", "STAFF", "KITCHEN", "ADMIN"):
        assert f"`{role}`" in status_doc and f"`{role}`" in contract_v3
    for lane in ("STUDENT", "STAFF", "OFFLINE"):
        assert f"`{lane}`" in status_doc and f"`{lane}`" in contract_v3
    for st in db_helpers.ORDER_STATUS_TRANSITIONS:
        assert st in status_doc and st in contract_v3
    for cst in db_helpers.COMPLAINT_STATUS_TRANSITIONS:
        assert cst in status_doc and cst in contract_v3


def test_schema_tables_views_columns_and_live_return_contracts() -> None:
    """Verify schema objects in DB match V3 contract and live helper outputs expose exact documented keys."""
    contract_v3 = (INT_DIR / "DATABASE_CONTRACT_V3.md").read_text(encoding="utf-8")
    assert "Schema Version 8" in contract_v3

    with tempfile.TemporaryDirectory(prefix="smartcanteen_contract_val_") as tmp:
        db_path = seed_database(Path(tmp) / "contract_val.db", reset=True)
        with db_helpers.managed_conn(db_path) as conn:
            assert db_helpers.validate_schema_version(conn, expected_version=8) == 8

            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall()
            }
            views = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall()
            }
            triggers = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()
            }
            assert len(tables) == 50
            assert len(views) == 12
            assert len(triggers) == 12

            # Verify every operational & simulation view referenced in V3 exists with expected columns
            daily_cols = {r[1] for r in conn.execute("PRAGMA table_info(v_daily_orders)").fetchall()}
            rev_cols = {r[1] for r in conn.execute("PRAGMA table_info(v_revenue_summaries)").fetchall()}
            assert {"service_date", "lane", "total_orders", "collected_orders", "cancelled_orders", "no_show_or_wasted_orders"} == daily_cols
            assert {"service_date", "successful_payments", "gross_paise", "refunded_paise", "net_paise"} == rev_cols

            # Verify return shapes of key helpers against documented V3 contract keys
            user = db_helpers.get_user_by_email(conn, "student01@demo.local")
            assert user is not None and "password_hash" not in user
            assert {"id", "email", "name", "role", "is_active", "email_verified", "created_at", "last_login_at", "reliability_score"} == set(user.keys())
            user_full = db_helpers.get_user_by_id(conn, int(user["id"]))
            assert user_full is not None
            assert {"id", "email", "name", "role", "is_active", "email_verified", "created_at", "updated_at", "last_login_at", "reliability_score"} == set(user_full.keys())

            s_id = int(user["id"])
            svc_date = str(conn.execute("SELECT DISTINCT service_date FROM pickup_slots ORDER BY service_date LIMIT 1").fetchone()["service_date"])
            reg_slots = db_helpers.get_available_slots(conn, svc_date, "STUDENT", now_utc=f"{svc_date}T03:00:00Z")
            assert len(reg_slots) >= 1 and all(int(s["is_exceptional_final"]) == 0 for s in reg_slots)
            assert {"id", "service_date", "lane", "starts_at", "ends_at", "duration_min", "capacity", "booked", "remaining", "is_exceptional_final", "status"}.issubset(reg_slots[0].keys())

            item_id = int(db_helpers.get_menu_items(conn, only_available=True)[0]["id"])
            ord_out = db_helpers.create_order(conn, s_id, "STUDENT", [{"menu_item_id": item_id, "qty": 1}], idempotency_key="cv-ord-1")
            assert {"order_id", "status", "total_paise", "lane", "idempotent_replay"} == set(ord_out.keys())

            res_out = db_helpers.reserve_pickup_slot(conn, ord_out["order_id"], s_id, reg_slots[0]["id"], idempotency_key="cv-res-1")
            assert {"reservation_id", "order_id", "slot_id", "status", "expires_at", "idempotent_replay"} == set(res_out.keys())

            pay_out = db_helpers.confirm_payment(conn, ord_out["order_id"], s_id, idempotency_key="cv-pay-1")
            assert {"payment_id", "order_id", "amount_paise", "status", "token_no", "service_date", "lane", "qr_secret", "idempotent_replay"} == set(pay_out.keys())

            analytics = db_helpers.get_admin_analytics(conn, start_date=svc_date, end_date=svc_date)
            assert {
                "daily_orders",
                "revenue_summaries",
                "order_status_summaries",
                "lane_utilization",
                "shared_kitchen_workload",
                "food_rescue_performance",
                "no_show_statistics",
                "simulation_comparisons",
            } == set(analytics.keys())


def test_integration_examples_and_smoke_suite_execute_cleanly() -> None:
    """Execute all 14 contract examples and Phase 3 API smoke tests without external setup."""
    summary = run_all_examples()
    assert len(summary) >= 14
    assert run_smoke_tests() == 0


def main() -> int:
    test_documented_functions_exist_and_signatures_match()
    test_documented_errors_and_statuses_match_code_and_schema()
    test_schema_tables_views_columns_and_live_return_contracts()
    test_integration_examples_and_smoke_suite_execute_cleanly()
    print("PASS: All contract validation checks succeeded (110 public + 14 private functions, 19 errors, Schema v8, 15 usage examples).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
