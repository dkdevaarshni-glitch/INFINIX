# SmartCanteen Authoritative Database Error Registry

Every domain/database failure raised by `database/db_helpers.py` is an instance of `SmartCanteenDBError(code, message, details)`. Calling `exc.to_api_error(request_id=...)` emits the shared `/api/v1` error body:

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

---

## 1. Complete `SmartCanteenDBError.code` Catalog (19 Codes Verified in `db_helpers.py`)

| Code | Recommended HTTP | Raised By (`db_helpers.py` Helpers) | Exact Trigger Conditions |
|---|---|---|---|
| `UNAUTHORIZED` | `401` | `create_order`, `cancel_order`, `claim_rescue_offer`, `create_ai_conversation`, `create_ai_pending_action`, `save_bita_decision`, `create_timetable_entry`, `create_user_session`, `create_password_reset_token`, `validate_password_reset_token`, `consume_password_reset_token` | Target `user_id` missing, `pos_actor_id` missing, or `token_hash` in `password_reset_tokens` does not exist. (Also raised by backend login check on invalid credentials.) |
| `FORBIDDEN` | `403` | `create_user`, `adjust_inventory`, `create_order`, `get_order`, `reserve_pickup_slot`, `record_payment_failure`, `confirm_payment`, `cancel_order`, `collect_order`, `mark_order_wasted`, `process_no_show`, `create_rescue_offer`, `withdraw_rescue_offer`, `record_rescue_recovery_refund`, `append_ai_message`, `get_ai_conversation`, `create_ai_pending_action`, `get_conversation_pending_actions`, `cancel_ai_pending_action`, `confirm_and_execute_ai_action`, `mark_notification_read`, `submit_feedback`, `create_complaint`, `save_bita_decision`, `update_timetable_entry`, `deactivate_timetable_entry`, `create_station_assignments_for_order`, `create_preparation_batch`, `update_preparation_batch_status`, `update_order_status`, `create_user_session`, `revoke_user_session`, `create_password_reset_token`, `validate_password_reset_token`, `consume_password_reset_token`, `change_user_role`, `upsert_system_config`, `update_complaint_status`, `create_menu_item`, `update_menu_item`, `set_menu_item_availability`, `create_pickup_slot`, `update_pickup_slot`, `set_pickup_slot_status` | Inactive account (`is_active = 0`), resource ownership mismatch (`order.user_id != actor`, AI conversation/action ownership mismatch, timetable/notification ownership mismatch), unauthorized role (`STUDENT`/`STAFF` attempting admin/kitchen action or self-assigning `ADMIN`/`KITCHEN`), unauthorized role-to-lane attempt (`STUDENT` ordering `STAFF`/`OFFLINE` without valid `KITCHEN`/`ADMIN` POS actor), `pos_actor_id` used on non-`OFFLINE` lane, or forbidden secret key prefix in `upsert_system_config`. |
| `RELIABILITY_RESTRICTION` | `403` | `check_reliability_policy` | User reliability score is below `system_config['reliability.restriction_threshold']` (default `60`) when `enforce=True` (`ORDER` with `requested_qty > 2`, or `REFUND`). |
| `ORDER_NOT_FOUND` | `404` | `get_order`, `reserve_pickup_slot`, `record_payment_failure`, `confirm_payment`, `cancel_order`, `collect_order`, `mark_order_wasted`, `process_no_show`, `save_bita_decision`, `create_station_assignments_for_order`, `update_order_status`, `submit_feedback`, `create_complaint` | Referenced `order_id` does not exist in `orders`. |
| `INVALID_QR_TOKEN` | `400` | `verify_qr_token`, `collect_order` | Token row missing, raw `qr_secret` fails SHA-256 `hmac.compare_digest` check, or token already `COLLECTED` (`collect_order` also checks `tokens.status == 'ACTIVE'`). |
| `SLOT_FULL` | `409` | `reserve_pickup_slot` | Slot `status != 'OPEN'`, slot window already ended (`ends_at <= now`), or conditional `UPDATE pickup_slots SET booked = booked + 1 WHERE booked < capacity` affected 0 rows. |
| `OUT_OF_STOCK` | `409` | `adjust_inventory`, `create_order`, `reserve_pickup_slot`, `collect_order` | Item `is_available = 0`, insufficient available inventory (`on_hand - reserved < qty`), or admin reduction causes `on_hand < reserved`. |
| `OFFER_TAKEN` | `409` | `claim_rescue_offer` | Conditional update `WHERE status = 'OPEN'` affected 0 rows because offer status is already `'CLAIMED'` (or `'WITHDRAWN'`). |
| `WORKLOAD_LIMIT_EXCEEDED` | `409` | `reserve_pickup_slot` | Shared physical kitchen station workload (`window_station_workload` across `STUDENT`+`STAFF`+`OFFLINE`) or lane-specific handover counter workload (`slot_workload`) exceeds capacity constraints. |
| `INVALID_ORDER_STATUS` | `409` | `reserve_pickup_slot`, `record_payment_failure`, `confirm_payment`, `cancel_order`, `collect_order`, `mark_order_wasted`, `process_no_show`, `create_rescue_offer`, `withdraw_rescue_offer`, `record_rescue_recovery_refund`, `cancel_ai_pending_action`, `confirm_and_execute_ai_action`, `create_station_assignments_for_order`, `update_order_status`, `validate_password_reset_token`, `consume_password_reset_token`, `update_complaint_status` | Disallowed state transition (order, slot reservation, rescue offer, complaint status, already-used password reset token, or cancelled AI action execution). |
| `IDEMPOTENCY_CONFLICT` | `409` | `create_order`, `reserve_pickup_slot`, `record_payment_failure`, `confirm_payment`, `create_rescue_offer`, `create_ai_conversation`, `confirm_and_execute_ai_action`, `submit_feedback`, `create_user_session`, `create_password_reset_token`, `create_pickup_slot` | Same `idempotency_key` reused across different users/orders/slots, order already holds a different slot, duplicate confirmed payment/feedback/AI execution, active `OPEN`/`CLAIMED` rescue offer already exists (`uq_rescue_offer_active_item`), duplicate session JTI / reset token hash / AI `session_reference`, or duplicate slot `(service_date, lane, starts_at)`. |
| `OFFER_EXPIRED` | `410` | `create_rescue_offer`, `claim_rescue_offer` | Current UTC time `>= safe_until` or `>= expires_at`, or offer `status = 'EXPIRED'`. |
| `RESERVATION_EXPIRED` | `410` | `reserve_pickup_slot`, `confirm_payment`, `confirm_and_execute_ai_action`, `validate_password_reset_token`, `consume_password_reset_token` | Order stock/slot reservation hold expired (`expires_at <= now`), `ai_pending_actions.expires_at <= now`, or `password_reset_tokens.expires_at <= now`. |
| `VALIDATION_ERROR` | `422` | `hash_password`, `begin_immediate`, `create_user`, `get_menu_item_details`, `adjust_inventory`, `create_order`, `get_available_slots`, `reserve_pickup_slot`, `confirm_payment`, `process_no_show`, `create_rescue_offer`, `withdraw_rescue_offer`, `claim_rescue_offer`, `record_rescue_recovery_refund`, `append_ai_message`, `get_ai_conversation`, `create_ai_pending_action`, `get_conversation_pending_actions`, `cancel_ai_pending_action`, `confirm_and_execute_ai_action`, `submit_feedback`, `create_complaint`, `save_bita_decision`, `create_timetable_entry`, `update_timetable_entry`, `deactivate_timetable_entry`, `get_user_timetable_for_date`, `create_preparation_batch`, `update_preparation_batch_status`, `update_order_status`, `create_user_session`, `revoke_user_session`, `create_password_reset_token`, `consume_password_reset_token`, `change_user_role`, `get_system_config`, `upsert_system_config`, `update_complaint_status`, `create_menu_item`, `update_menu_item`, `set_menu_item_availability`, `create_pickup_slot`, `update_pickup_slot`, `backup_database`, `restore_database` | Input validation failure: empty items/keys, non-positive qty/price/capacity, invalid lane/role/rating/category/HH:MM format, cross-connection nested write attempt, timetable overlap, grace period not yet elapsed on `process_no_show`, invalid `conversation_id`, or `capacity < booked` on slot update. |
| `WAL_INIT_FAILED` | `500` | `init_db` | SQLite failed to switch into `WAL` journal mode at initialization. |
| `MIGRATIONS_MISSING` | `500` | `init_db` | No `*.sql` migrations found in `migrations_dir`. |
| `MIGRATION_CHECKSUM_MISMATCH` | `500` | `init_db` | Applied migration file's SHA-256 checksum differs from `schema_migrations.checksum`. |
| `SCHEMA_VERSION_MISMATCH` | `500` | `validate_schema_version` | Live DB schema version does not match `expected_version` (`8`). |
| `BACKUP_CORRUPT` | `500` | `backup_database`, `restore_database` | Backup file missing or failed `PRAGMA integrity_check` / `foreign_key_check` / `schema_version >= 1`. |

---

## 2. Backend Middleware & Raw SQLite Errors (Non-DB Codes)

- **`PAYMENT_FAILED` (`402`)**: Reserved in `/api/v1` error mapping (`database/integration/error_mapping.md`) for mock gateway failure responses raised by FastAPI routes after calling `record_payment_failure(...)`. Not raised directly by `db_helpers.py`.
- **`RATE_LIMITED` (`429`)**: FastAPI rate-limiting middleware (not raised by SQLite).
- **`TIMETABLE_INFEASIBLE` (`422`)**: FastAPI campus planner service when return + safety buffer misses next class.
- **`INVALID_SLOT_CONFIG` (`422`)**: FastAPI slot generator when non-final slot durations are unequal or breaks are invalid.
- **`ALREADY_PAID` (`200` idempotent replay)**: In `POST /api/v1/payments`, return the existing succeeded payment/token idempotently rather than failing (matching `SmartCanteen_Architecture.pdf` §5.1).
- **`sqlite3.IntegrityError` / `sqlite3.DatabaseError`**: Triggered directly if caller executes unsafe DML violating triggers (`trg_audit_logs_no_update`, `trg_role_audit_no_delete`, `trg_refunds_amount_cap`, `trg_orders_status_transition`, `trg_timetable_no_overlap_*`) or FK constraints (`ON DELETE RESTRICT` when deleting an `ai_conversations` row linked to `ai_pending_actions`). Backend should always invoke `db_helpers.py` functions rather than raw DML.
- **`sqlite3.OperationalError` (`SQLITE_BUSY`)**: Handled transparently inside `begin_immediate()` up to `max_retries=8` with exponential backoff + jitter (`base_backoff_sec=0.012`) plus SQLite `PRAGMA busy_timeout = 5000`. If exhausted across external OS processes, map to `503 Service Unavailable`.
