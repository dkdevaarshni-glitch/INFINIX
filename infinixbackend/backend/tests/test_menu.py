"""Menu endpoint tests."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.db import get_connection, immediate_transaction


def test_menu_returns_backend_computed_stock(client: TestClient, auth_headers, test_db_path) -> None:
    conn = get_connection(test_db_path)
    try:
        with immediate_transaction(conn):
            conn.execute("UPDATE inventory SET on_hand = 25, reserved = 5 WHERE menu_item_id = 1")
            conn.execute("UPDATE menu_items SET is_available = 0 WHERE id = 2")
    finally:
        conn.close()

    hdrs = auth_headers("student01@demo.local")
    resp = client.get("/api/v1/menu", headers=hdrs)
    assert resp.status_code == 200
    items = {item["id"]: item for item in resp.json()}

    assert items[1]["name"] == "Masala Dosa"
    assert items[1]["price_paise"] == 4500
    assert items[1]["stock_available"] == 20
    assert items[1]["is_available"] is True
    assert items[2]["is_available"] is False


def test_menu_search_query(client: TestClient, auth_headers) -> None:
    hdrs = auth_headers("staff01@demo.local")
    resp = client.get("/api/v1/menu?q=coffee", headers=hdrs)
    assert resp.status_code == 200
    names = [item["name"] for item in resp.json()]
    assert "Filter Coffee" in names
    assert "Masala Dosa" not in names
