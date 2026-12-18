# SmartCanteen Final Database Security Architecture

**Audit Status**: `0 Critical / 0 High` database-layer findings (Verified in Phase 7 [`integration_security_audit.md`](integration_security_audit.md))

---

## 1. Password Hashing & Authentication Boundaries
- **Algorithm**: `bcrypt.gensalt(rounds=12)` via `hash_password()` and `verify_password()` (`database/db_helpers.py`). Never stores plaintext passwords.
- **Schema Constraint**: `users.password_hash` requires `CHECK (length(password_hash) >= 20)`.
- **Data Minimization**: `get_user_by_id()` and default `get_user_by_email(..., include_password_hash=False)` exclude `password_hash`; no analytics view exposes auth or secret columns.
- **API Boundary**: `hash_password()` enforces `>= 4` chars for dev fixtures (`demo123`); FastAPI production registration/reset routes should require `>= 8` characters + complexity before invoking `create_user()`.

---

## 2. Session, Password-Reset & QR Token Security
- **User Sessions (`user_sessions`)**: Stores SHA-256 hashes of JWT `jti` (`token_jti_hash`), not raw tokens. `get_user_session()` validates `revoked_at IS NULL`, `expires_at > now`, and `users.is_active == 1`. `revoke_user_session()` checks `user_id` ownership (`FORBIDDEN`).
- **Password Reset Tokens (`password_reset_tokens`)**: Stores `token_hash` only; `consume_password_reset_token()` enforces single-use (`used_at IS NULL`), expiry checks (`RESERVATION_EXPIRED`), and automatically revokes all active `user_sessions` on password update.
- **QR Collection Tokens (`tokens`)**: `generate_qr_secret()` mints a 24-byte random secret returned **once** on initial `confirm_payment()` (`idempotent_replay=False`) and stores only the SHA-256 hex digest (`qr_secret_hash`), checked with timing-safe `hmac.compare_digest()`.

---

## 3. SQL Injection & Constraint Enforcement
- **100% Parameterized SQL**: Every public helper binds user/external inputs using `?` placeholders. Explicitly tested with SQLi payloads (`' OR '1'='1`).
- **Foreign Keys Always Enabled**: Every `get_conn()` executes `PRAGMA foreign_keys = ON`.
- **Server-Trusted Deadlines & Pricing**: `create_order()` ignores client prices (`menu_items.price_paise` only); `create_rescue_offer()` computes `safe_until` strictly from server `ready_at + menu_items.max_hold_minutes`.

---

## 4. Role-to-Lane, POS & Ownership Enforcement
- **Role-to-Lane Policy (`ROLE_ALLOWED_LANES`)**:
  - `STUDENT` -> `STUDENT` lane only
  - `STAFF` -> `STAFF` lane only
  - `KITCHEN` / `ADMIN` -> `OFFLINE` lane only
- **Walk-in POS Attribution (`POS_OPERATOR_ROLES`)**: `create_order(..., lane="OFFLINE", pos_actor_id=<int>)` allows attributing an offline order to an active customer **only** when `pos_actor_id` resolves to an active `KITCHEN` or `ADMIN`. Passing `pos_actor_id` on `STUDENT`/`STAFF` lanes raises `FORBIDDEN`.
- **Privileged Registration & Read Routes**: `create_user(..., allow_privileged=False)` blocks self-assigning `ADMIN`/`KITCHEN`; FastAPI must restrict `allow_privileged=True` and admin/queue read helpers (`get_admin_analytics`, `get_audit_history`, `get_role_audit_history`, `get_bita_admin_report`, `get_preparation_queue`, `get_kitchen_workload`, unfiltered `get_complaints`) via JWT role checks.

---

## 5. Gemini AI Action Confirmation & Audit Immutability
- **Human Confirmation & Ownership**: `ai_conversations`, `ai_messages`, and `ai_pending_actions` (linked via `conversation_id REFERENCES ai_conversations(id) ON DELETE RESTRICT`) verify `user_id` ownership on every read, cancel, or confirm.
- **Replay & Expiry Protection**: Expired pending actions fail with `RESERVATION_EXPIRED`; partial unique index `uq_ai_action_success` prevents executing the same pending action twice (`IDEMPOTENCY_CONFLICT`).
- **Append-Only Audit Trails**: `audit_logs` (`trg_audit_logs_no_update`/`no_delete`) and `role_audit_history` (`trg_role_audit_no_update`/`no_delete`) block any historical mutation at the SQLite engine level.

---

## 6. Secret Management
- Zero Gemini API keys, JWT signing secrets, or raw credentials are stored in SQLite or `seed.py`.
- `upsert_system_config()` explicitly blocks keys containing `secret`, `password`, `api_key`, `jwt`, or `token` (`FORBIDDEN`).
- Root `.gitignore` excludes `.env*`, WAL runtime files (`*.db-wal`, `*.db-shm`), and generated backups.
