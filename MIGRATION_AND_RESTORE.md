# Migration, backup, restore and setup

## Stack

Python 3.10+ (tested with 3.11), Flask 3, SQLite 3. No XAMPP/MySQL and no frontend build step is required. `lazaro_resort_mysql.sql` is only a reference document from the original project.

## Fresh setup

1. Extract the delivered ZIP (virtualenvs, `.env`, `.git`, `backups/` and the duplicate nested upload are intentionally excluded; the safety backups remain in the working folder).
2. `python -m venv .venv` then activate it (`.venv\Scripts\activate` on Windows, `source .venv/bin/activate` on macOS/Linux).
3. `python -m pip install -r requirements.txt`
4. Copy `.env.example` to `.env` and fill in mail settings only if you want email notifications. Keep `.env` private. The local Git index no longer tracks `.env`, `instance/secret_key` or `venv/`; historical commits still do, so rotate those secrets if the repository was shared.
5. Start with `python app.py` (or the supplied `run_windows.bat` / `run_mac_linux.sh`).
6. Public guest site: `http://127.0.0.1:5000/`. Private Staff/Owner login: `http://127.0.0.1:5000/admin-access`. Existing `/login` bookmarks still work.
7. On first start the app creates missing tables and sets `user_version = 4`. A new database gets the default Owner account (`owner@lazaro.local` / `Owner123!`) — change the password immediately.

## What the v4 migration does

The migration runs automatically from `init_db()` at startup and is safe to run repeatedly.

- Creates (if missing): `login_activity`, `booking_status_history`, `receipts`, `refunds`, `inventory_items`, `inventory_transactions`.
- Adds columns (if missing): `payments.idempotency_key`, `users.can_inventory`.
- Adds indexes for date/actor/payment filtering.
- Adds triggers that block overlapping confirmed bookings, prevent negative stock and non-positive refunds, and make audit/receipt/transaction tables append-only.
- Sets `PRAGMA user_version = 4`.

No existing row is deleted, renamed or rewritten. `SCHEMA_VERSION` changed from 3 to 4. `Declined` and `Checked-out` remain the stored status values; the UI labels them **Rejected** and **Completed**.

## v11 correction pass

The v11 approved fixes are code, template, test and documentation changes only. **No database migration is required or performed.** `lazaro_resort.db` remains at `user_version = 4`; no table, column, index, trigger, record, password, price or stored status was changed. No DB reset was performed.

The v12 navigation consolidation (sidebar cleanup and combined Payments page) also made **no database migration, reset or data rewrite**. It only changed routes/context helpers and templates.

The v13 tabbed Payments dashboard (adding Receipts and Refunds tabs and removing anchor scrolling) made **no database migration, reset or data rewrite** either.

The v14 pass made an intentional, additive data change only: six sample `Available` accommodation rows were inserted with prices, capacities and amenities. **No schema, table, column, index, trigger, account, password, existing price or existing status was changed**, and `user_version` remains `4`. A byte-identical pre-change backup was verified first: `backups/lazaro_resort_before_sample_rooms_20261121_155723.db` (SHA-256 `507254312d7188de1a564f1cac3a96eecb69050c076e39e8f15aa4f5d13d26c6`). Final DB SHA-256 is `51b437320aeb65e847fd969f41951d509cf4affb446aea5f641561c6cf2fb236`; integrity `ok`, foreign-key violations `0`.

Pre-implementation safety copies were created and verified before any v11 edit:

- `backups/source_backup_before_implementation_20261121_125653.zip`
- `backups/lazaro_resort_before_implementation_20261121_125653.db`
- `backups/implementation_backup_verification_20261121_125653.txt`

Before changing an existing database whose `user_version` is below 4, the app writes `backups/lazaro_resort_before_upgrade_v4_<timestamp>.db` using SQLite's online backup API.

## Verified migration of the delivered database

| Check | Before | After |
|---|---|---|
| `PRAGMA user_version` | 3 | 4 |
| `PRAGMA integrity_check` | ok | ok |
| users | 2 | 2 |
| accommodations | 3 | 3 |
| reservations | 3 | 3 |
| payments | 0 | 0 |
| activity_logs | 23 | 23 |
| notifications | 8 | 8 |
| guests | 3 | 3 |
| resort | 1 | 1 |

The delivered `lazaro_resort.db` has already been migrated to version 4. If you restore the pre-enhancement backup, simply start the app once to re-apply the additive migration.

## Restore instructions

### Restore the database only

1. Stop the application.
2. Copy the current `lazaro_resort.db` somewhere safe (this is a second safety copy).
3. Copy a backup over `lazaro_resort.db`, for example `backups/lazaro_resort_before_enhancement_20261120_224919.db`.
4. Start the app. The migration will re-add the v4 structures if the restored file is older.
5. Verify: `python -c "import sqlite3; c=sqlite3.connect('lazaro_resort.db'); print(c.execute('pragma user_version').fetchone()[0], c.execute('pragma integrity_check').fetchone()[0])"`

### Restore the whole project

1. Stop the application.
2. Extract `backups/source_backup_before_enhancement_<timestamp>.zip` into a new folder.
3. Copy your desired database backup over `lazaro_resort.db` in that folder.
4. Restore your private `.env` if email is used. The pre-change source backup ZIP includes `.env` so a full restore is possible; keep that archive private and never share it.
5. Install requirements and start the app as in *Fresh setup*.

### Roll back code without touching data

The enhanced code is additive. To return to the pre-enhancement source, extract the source backup ZIP and keep the current `lazaro_resort.db`. Extra empty v4 tables/columns are harmless to the original code. To return to the exact original schema, restore the database backup instead. There is no destructive SQL down-migration, by design.

## Verification commands

```bat
python -m py_compile app.py lazaro_enhancements.py
python tests/run_checks.py
python tests/run_enhancement_checks.py
python tests/run_ui_button_checks.py
```

Expected: `109/109 checks passed`, `63/63 enhancement checks passed` (49 v10 + 14 v11) and `17/17 UI/button checks passed`. All suites copy the database into a temporary folder first; the live database is never written by tests.

Final-review verification also re-ran a simulated v3 → v4 migration and a database-only restore on throwaway copies. Core row counts and values were preserved, all v4 tables/columns/triggers were restored, a pre-upgrade backup was created automatically, and the restored database reported `4 ok` with zero foreign-key violations.

## Backup locations in this delivery

- `backups/source_backup_before_enhancement_20261120_224919.zip` — complete project source before any edit (excludes virtualenvs and secrets).
- `backups/lazaro_resort_before_enhancement_20261120_224919.db` — verified online database backup before any edit.
- `backups/lazaro_resort_before_upgrade_v4_*.db` — automatic safety copy written by `init_db()` before the live schema upgrade.
- `backups/lazaro_resort_before_sample_rooms_20261121_155723.db` — byte-identical v14 pre-INSERT backup; old hash `507254312d7188de1a564f1cac3a96eecb69050c076e39e8f15aa4f5d13d26c6`.
