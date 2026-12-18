# SmartCanteen Final Database Setup Guide (Windows PowerShell)

All commands below must be executed from the project root (`<project_root>`) in **Windows PowerShell 5.1**.

---

## 1. Prerequisites & Environment Setup

- **Python**: Python `3.10+` (verified in this workspace on **Python 3.14.5** with built-in SQLite `sqlite3`).
- **Required Python Packages** (`database/integration/requirements.txt`):
  - `bcrypt` (password hashing & verification)
  - `pytest` (automated verification suite)
- **Optional Environment Variables**:
  - `SMARTCANTEEN_DB_PATH`: Overrides default database file (`database/smartcanteen.db`). Checked first by `resolve_db_path()`.
  - `DB_PATH`: Secondary override if `SMARTCANTEEN_DB_PATH` is unset.

```powershell
# Install minimal database dependencies (if using a virtual environment)
python -m pip install bcrypt pytest
```

---

## 2. Database Initialization & Migrations (`Schema Version 8`)

- **Preserving Existing Data (Safe Startup)**: `init_db(reset=False)` applies only unapplied migrations from `database/migrations/001..007` and validates checksums.
- **Fresh Seeded Demo Database (`--reset`)**: Resets `database/smartcanteen.db`, applies all 7 migrations, and loads deterministic demo data (5 users, 14 menu items, 85 slots, 2 open rescue offers, yesterday's historical collected demo order).

```powershell
# Initialize/upgrade without overwriting existing data
python -c "import sys; sys.path.insert(0, 'database'); import db_helpers; p = db_helpers.init_db(reset=False); print('Initialized:', p)"

# Reset and seed demo database from scratch
python database/seed.py --reset

# Verify idempotent re-seed (safe to re-run)
python database/seed.py
```

---

## 3. Running Verification Suites

```powershell
# 1. Contract validation & Phase 7 integration simulation (11 tests)
python -m pytest database/integration/contract_validation_test.py database/integration/phase7_integration_test.py -v

# 2. All 15 backend handover usage examples (isolated temporary DB)
python database/integration/backend_usage_examples.py

# 3. Full database regression test suite (33 tests across 15 test modules)
python -m pytest database/tests -v

# 4. 20-step end-to-end architecture simulation
python database/integration/architecture_integration_test.py

# 5. Multithreaded SQLite WAL concurrency tests (4 scenarios)
python database/concurrency_test.py

# 6. 10-scenario synthetic concurrent load test
python database/load_test.py --seed 42

# 7. Deterministic BASELINE vs SMART simulation
python database/simulator.py --students 500 --seed 42

# 8. Direct SQLite integrity, foreign-key & schema version check
python -c "import sqlite3; c=sqlite3.connect('database/smartcanteen.db'); print('integrity:', c.execute('PRAGMA integrity_check').fetchall()); print('fk:', c.execute('PRAGMA foreign_key_check').fetchall()); print('version:', c.execute('PRAGMA user_version').fetchone()[0]); c.close()"
```

---

## 4. Safe SQLite WAL Backup & Restore

Never copy a live WAL database file via raw `Copy-Item` while writers may hold uncommitted frames in `-wal`. Always use `backup_database()` and `restore_database()`, which execute `PRAGMA wal_checkpoint(TRUNCATE)` and SQLite's Online Backup API with automatic post-backup `integrity_check` and `foreign_key_check`:

```powershell
# Create a verified timestamped backup under database/backups/
python -c "import sys; sys.path.insert(0, 'database'); import db_helpers; print(db_helpers.backup_database(backup_path='database/backups/manual_backup.db'))"

# Restore from a verified backup
python -c "import sys; sys.path.insert(0, 'database'); import db_helpers; print(db_helpers.restore_database('database/backups/<your_backup_file>.db'))"
```

---

## 5. Seeded Demo Accounts (Development Only)

All seeded accounts share development password `demo123` (stored strictly as salted `bcrypt` hashes in `users.password_hash`):

| Email | Role | Initial Reliability Score |
|---|---|---|
| `student01@demo.local` | `STUDENT` | `100` |
| `student07@demo.local` | `STUDENT` | `45` |
| `staff01@demo.local` | `STAFF` | `100` |
| `kitchen01@demo.local` | `KITCHEN` | `100` |
| `admin01@demo.local` | `ADMIN` | `100` |
