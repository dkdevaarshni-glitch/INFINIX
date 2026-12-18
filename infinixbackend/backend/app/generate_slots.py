"""CLI entrypoint to idempotently generate today's pickup slots."""

from __future__ import annotations

from app.config import get_settings
from app.db import ensure_schema, get_connection
from app.services.slot_service import generate_today_slots


def main() -> int:
    settings = get_settings()
    ensure_schema(settings.resolved_db_path)
    conn = get_connection(settings.resolved_db_path)
    try:
        created = generate_today_slots(conn)
        print(f"Generated {created} pickup_slots rows (idempotent).")
        return created
    finally:
        conn.close()


if __name__ == "__main__":
    main()
