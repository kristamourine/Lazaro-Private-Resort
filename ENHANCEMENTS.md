# v10 enhancement delivery notes + v11 corrections

This delivery is **additive**. It keeps the original Flask + SQLite application, all existing routes, records, accounts, passwords, prices, images, email notifications, theme, calendar, analytics charts, and mobile menu. Nothing was reset or rewritten.

## v11 approved corrections (this delivery)

| Area | Change |
|---|---|
| Analytics | `outstanding` is filtered by the selected check-in range; occupancy counts overnight room-nights only and excludes non-`Available` accommodations from capacity. The original `#donutChart` and offline SVG fallback remain. |
| Labels | Doughnut series labels and Analytics copy use `Rejected` / `Completed`; stored `Declined` / `Checked-out` values are untouched. |
| Navigation | Booking History sidebar entry compares its `enh.*` endpoint so its active state renders. Inventory's focused view is retained, but its sidebar entry was removed in v12. |
| Email | Delivery failures keep `email_sent = 0` and are audited; success sets it to `1`. Plaintext SMTP login on a non-465 port is refused. Original booking/status email templates and triggers are unchanged. |
| Validation | `math.isfinite()` rejects `NaN`/infinite values for payments, refunds, inventory quantities and accommodation prices. |
| Integrity check | The page no longer writes an `activity_logs` row; it is now strictly read-only. |
| Security hygiene | `.gitignore` adds `instance/secret_key`; `.env`, `instance/secret_key` and `venv/` were untracked from the Git index locally. No file deletion or history rewrite. |
| Tests | Added 14 regression checks; suites now pass 109/109 and 63/63. |

## Implemented features

| Requirement | Implementation |
|---|---|
| Hide Owner/Staff login from the public guest site; keep a private route | `/admin-access` added as the canonical private login. `/login` remains as a compatibility alias. Guest templates no longer contain a login link, keyboard shortcut, footer-tap shortcut, or route hint. |
| Logout returns to the public booking page | `/logout` clears the session and redirects to `/`. |
| Login Activity Log | New `login_activity` table records success, failure, logout, role, time and IP (no passwords/secrets). Owner page `/login-activity` shows a compact summary and a **Show Activity Logs** button revealing a searchable/filterable/paginated table plus detail records. |
| Automatic availability + overlap prevention | Existing transactional availability checks retained; new SQLite triggers `trg_no_overlap_insert` / `trg_no_overlap_update` reject a second `Confirmed`/`Checked-in` booking over the same dates. |
| Booking status tracker | `booking_status_history` records previous status, new status, actor, time, reason and email-handled flag on every valid transition. UI maps `Declined`→**Rejected** and `Checked-out`→**Completed** without changing stored data. One deduplicated guest status email is attempted; delivery failures are audited and never block the status change. |
| Receipts from actual payments | One immutable `receipts` row per verified payment, generated inside the payment transaction. Printable receipt at `/receipt/<id>` and `/receipt/<id>/print`. Payment form nonce + unique `payments.idempotency_key` prevent duplicate submissions. |
| Revenue dashboard (collections minus refunds) | Owner-only `/revenue` reports verified collections by payment date, refunds by refund date, net collected, outstanding balances and partially paid bookings, with daily/weekly/monthly/yearly grouping. The original Analytics page and doughnut chart are preserved; v11 corrected their labels and metric definitions. |
| Guest booking history | Verified guest session set by booking/tracking. `/my-bookings` shows a compact status summary and a **View History** button; only that guest's reservations are queryable. |
| Inventory monitoring | `inventory_items` + append-only `inventory_transactions`; non-negative stock, low-stock alerts, adjustment history with actor, and a new additive `can_inventory` Staff permission. `/inventory` shows **View Inventory History** on demand. |
| Role/permission management | Staff management form includes the new *Manage inventory* permission; Owner always has full access. All new privileged routes re-check role/permission server-side. |
| Complete audit trail | `/audit-trail` consolidates login events, general activity, status transitions, receipts, refunds and inventory movements, with filters and pagination. Audit tables have append-only triggers. |
| Owner-only read-only Data Integrity Check | `/integrity-check` runs 13 non-mutating checks for overlaps, overpayment, refund consistency, payment-status mismatch, duplicate/missing receipts, negative stock, invalid overnight dates, maintenance/availability consistency, orphaned records and legacy status history. It never repairs data; v11 also removed its audit write so the page writes nothing at all. |
| Show-on-demand consistency | Compact summary + button first on: Login Activity, general Activity Logs, Booking History, Payment History, Guest History, Inventory History, and Audit Trail. Full views include search, filters, date range and pagination. |
| Timezone | All application timestamps now use `Asia/Manila`; date-only business fields remain ISO calendar dates. |

## Modified files

| File | Change |
|---|---|
| `app.py` | Imported `lazaro_enhancements`; `SCHEMA_VERSION` 3→4; `Asia/Manila` `now()`/`today()`; all `date.today()` uses redirected and shadowing locals fixed; `enhance.migrate()` in `init_db()`; blueprint registration; login/logout activity hooks; logout redirect; guest session id on booking/track; status-transition hook; idempotent payment + receipt generation; `can_inventory` permission persistence; show-on-demand Activity Logs. **v11:** date-filtered `outstanding`, overnight-only occupancy, UI status labels, finite-number validation, SMTP plaintext guard. |
| `lazaro_resort.db` | Additive migration only: 6 new tables, 2 new columns, indexes, triggers, `user_version` 4. All pre-existing row counts verified unchanged. |
| `templates/analytics.html` | **v11:** status-distribution and occupancy copy clarified; chart element and JS untouched. |
| `tests/run_checks.py` | **v11:** doughnut assertion updated to compare UI labels (`Rejected`, `Completed`) with stored DB statuses. |
| `README.md` | v10 summary, private login URL, test commands and requirement mapping. |
| `TEST_REPORT.md` | v10 test report appended with PASSED/BLOCKED/NOT TESTED classification. |
| `templates/base.html` | Load `enhancements.css`; sidebar links for all new Owner/Staff views; Payment History link. **v11:** corrected active-state comparisons for Booking History and Inventory. |
| `templates/guest_base.html` | Load `enhancements.css`; *My Bookings* nav link; removed hidden login shortcut and route hints. |
| `templates/activity.html` | Converted to compact summary + **Show Activity Logs** with filters/date range/pagination. |
| `templates/dashboard.html` | Status labels in calendar tooltips. |
| `templates/payments.html` | Payment nonce field; receipt link on each payment. |
| `templates/reservation_detail.html` | Status labels, rejection wording, conflict labels. |
| `templates/reservations.html` | Status labels in filter and table. |
| `templates/staff.html` | Added `can_inventory` permission control. |

## New files

- `lazaro_enhancements.py` — migration, blueprint routes, helpers, audit and revenue logic. **v11:** retryable failed emails, finite-number validation, no audit write on integrity check.
- `static/enhancements.css` — additive styles and print rules for receipts.
- `.gitignore` — excludes `.env`, virtualenvs, caches, backups, generated archives and the duplicate upload.
- `templates/_pager.html` — reusable pagination macro.
- `templates/login_activity.html`, `templates/login_activity_detail.html`
- `templates/booking_history.html`, `templates/payment_history.html`, `templates/my_bookings.html`
- `templates/inventory.html`, `templates/revenue.html`
- `templates/receipts.html`, `templates/receipt.html`, `templates/refunds.html`
- `templates/audit_trail.html`, `templates/integrity_check.html`
- `tests/run_enhancement_checks.py` — 63 automated checks (49 v10 + 14 v11).
- `MIGRATION_AND_RESTORE.md`, `ENHANCEMENTS.md` — this documentation.
- `backups/source_backup_before_enhancement_*.zip`, `backups/lazaro_resort_before_enhancement_*.db`, `backups/lazaro_resort_before_upgrade_v4_*.db` — pre-change safety copies.

## Bugs found and fixed during implementation

1. Replacing `date.today()` globally shadowed local variables named `today` in `build_calendar()`, `parse_range()` and notifications grouping, causing `UnboundLocalError` on `/`, room detail, dashboard, analytics and notifications. Renamed those locals to `today_d`.
2. The first pager macro used invalid Jinja syntax (`**dict` followed by a keyword argument). Rewritten to build the query dict before `url_for`.
3. `guest_base.html` uses `{% block body %}`, not `content`; the guest history template was corrected so its content actually renders.
4. The audit-trail query did not alias `changed_at`/`issued_at` as `created_at`, causing a `KeyError` when those sources had rows. Aliases added.
5. The integrity check crashed when no refund rows existed (aggregate query returned `NULL`); now normalised to zero.
6. Hidden public-login affordances (`Alt+Shift+L`, five footer taps) and route comments were removed from the guest template along with the `lzMark` identifier.

## Test results

- Original regression suite: **PASSED 109/109**.
- New enhancement suite: **PASSED 63/63** (49 v10 + 14 v11).
- Python syntax: **PASSED** for `app.py` and `lazaro_enhancements.py`.
- Live DB migration: **PASSED** — integrity `ok`, `user_version` 3→4, all pre-existing row counts identical. v11 made no DB changes.
- Full classification, including BLOCKED and NOT TESTED items, is in `TEST_REPORT.md`.

## Remaining issues / not tested

- Real SMTP delivery is not exercised; the app logs skipped/failed mail and never loses a booking. Configure `.env` and run `python tools/test_email.py <address>` on the target machine.
- Safari/Firefox rendering and real mobile hardware were not available. Chromium structural/UI checks from the earlier project remain in `TEST_REPORT.md`.
- Chart.js CDN loading is blocked offline; the existing dependency-free SVG fallback in `static/charts.js` is used by default and verified by the regression suite.
- Concurrent multi-process writes were not load-tested; the design uses `BEGIN IMMEDIATE` plus database triggers for a single SQLite writer.
- `.env`, `instance/secret_key` and `venv/` were untracked from the local Git index and are now ignored. Historical commits still contain them; no history rewrite was performed. The delivery ZIP excludes them. If the repository was ever shared, rotate the mail password and Flask signing key.
- The MySQL reference file `lazaro_resort_mysql.sql` is retained for documentation only; this system runs on SQLite.

## Final review additions (2026-11-21)

The final delivery review added `FINAL_DELIVERY.md` and appended a final-review section to `TEST_REPORT.md`. It also corrected two stale documentation statements and removed obsolete `tests/last_run_output.txt`.

Additional final-review results:

- Original suite: 109/109; enhancement suite: 63/63; full-system harness: 118/118.
- Simulated v3 → v4 migration and database-only restore both passed on throwaway copies with core data preserved and `4 ok` verification.
- Real `python app.py` startup on Python 3.11.9 served all tested public/private routes with 200 and no server errors.
- Chromium Analytics doughnut rendered real DB values with 22,718 painted canvas pixels and 0 console errors.
- Chromium owner logout redirected to `/`.
- Live DB hash, integrity, FK count and `user_version` were unchanged.

The complete inventory, installation/run, migration, backup/recovery, testing report and limitations are in `FINAL_DELIVERY.md`.

## v12 navigation consolidation (2026-11-21)

- Removed Data Integrity Check, Inventory, Audit Trail and Login Activity from the admin sidebar. Their routes, decorators, permissions and full views remain unchanged for direct access, audits and backups.
- Merged Payment Records, Revenue Dashboard and Payment History into one **Payments** page at `/payments`.
- Added shared partials `templates/_payments_revenue.html` and `templates/_payments_history.html`, plus `payment_history_context()` and `revenue_context()` helpers in `lazaro_enhancements.py`, so `/revenue` and `/payment-history` remain focused compatibility views.
- Owner sees the revenue panel inside Payments; Staff see only the payment form and history.
- No migration, reset or data rewrite. Database hash remains `507254312d7188de1a564f1cac3a96eecb69050c076e39e8f15aa4f5d13d26c6`.
- Verification: syntax PASSED, 109/109 original, 63/63 enhancement, 118/118 full-system, Chromium sidebar/Payments hub PASSED with zero console errors.

## v13 tabbed Payments dashboard (2026-11-21)

- Added Receipts and Owner-only Refunds as tabs inside `/payments`, producing five sections: Record payment, Receipts, Revenue dashboard, Refunds and Payment history.
- Replaced the previous anchor buttons with in-place tab buttons. Clicking a tab switches the visible panel and updates `?tab=<name>` via `history.replaceState`; it does not scroll, reload or jump to an anchor.
- Added `receipts_context()` and `refund_context()` helpers plus a hub-aware refund redirect, so refund submissions from the dashboard return to `/payments?tab=refunds`.
- Added `templates/_payments_receipts.html` and `templates/_payments_refunds.html`; focused `/receipts` and `/refunds` routes still work with their original URLs.
- No migration, reset or data rewrite. Database hash remains `507254312d7188de1a564f1cac3a96eecb69050c076e39e8f15aa4f5d13d26c6`.
- Verification: syntax PASSED, 109/109 original, 63/63 enhancement, 118/118 full-system; Chromium confirmed all five tabs, correct panel switching, `scrollY = 0` after every tab click, refund hub marker, and zero console errors.

## v14 sample rooms, print action and guest nav (2026-11-21)

- Added six sample `Available` accommodations with individual prices: Garden Suite ₱3,200/night (4 guests), Family Room ₱4,500/night (6), Poolside Villa ₱6,500/night (8), Barkada Room ₱2,800/night (10), Honeymoon Suite ₱7,200/night (2) and Executive Cottage ₱5,500/night (6). All appear on `/rooms` with working detail/booking buttons. This was an additive INSERT after a byte-identical backup; no schema, account, password, existing price or status was rewritten.
- Fixed the receipt print action: the receipt page now has a real `window.print()` button, a printable-view link and an auto-print hook on the printable route. Receipt action cells in both the Receipts tab and Payment history include an inline Print control.
- Removed **My Bookings** from the public guest nav bar. The focused `/my-bookings` route and its compact/history behavior remain for direct links and regression tests.
- Fixed `payment_history_context(hub=True)` so the Payments dashboard always loads ledger rows; previously rows were built only when `?show=1` was present.
- Tab switching now captures and restores `window.scrollY` (immediately and in `requestAnimationFrame`), so changing panels never scrolls even when panel heights differ.
- Added `tests/run_ui_button_checks.py` — 17 checks covering guest nav, room cards/prices/detail links, print actions, tab buttons, focused routes and a dead-control scan across 15 pages.
- Verification: syntax PASSED, 109/109 original, 63/63 enhancement, 118/118 full-system, 17/17 UI/button; Chromium confirmed theme/Contact/room buttons, six rooms/prices, `scrollY = 300` held through all five tabs, `window.print()` called, and zero console errors.
- Final DB SHA-256: `51b437320aeb65e847fd969f41951d509cf4affb446aea5f641561c6cf2fb236` (pre-v14: `507254312d7188de1a564f1cac3a96eecb69050c076e39e8f15aa4f5d13d26c6`).

## v15 richer analytics dashboard (2026-11-21)

- Added a presentation-only `insights` rollup in `analytics()` (active booking rate, busiest month, most reserved accommodation, pending count, in-house count and the existing occupancy dict). No query was changed and nothing is written to the database.
- Redesigned `templates/analytics.html` with a seven-card Owner KPI strip (five for Staff), an *At a glance* insight grid, a status-mix bar beside the preserved doughnut, an occupancy badge showing room-nights, ranked accommodation bars and footer totals on all three summary tables.
- Added a working *Print report* control (`onclick="window.print()"`) plus scoped print CSS so the dashboard prints legibly instead of inheriting the receipt-only print rule.
- Kept every legacy hook intact: `#donutChart`, `#chartData`, `#lineChart`, `#occChart`, `#payChart`, `#methChart`, the period tabs, the date filter, Rejected/Completed chart labels and the exact overnight-occupancy wording asserted by the regression suite. The new KPI cards use `.an-kpi`, not the removed legacy `.metric` cards.
- Added `tests/run_analytics_checks.py` (16 checks: KPI reconciliation, role gating, insights, status mix, ranks, totals, print hook, chart JSON, custom range, dead controls) and extended `tests/run_ui_button_checks.py` to 18 checks by including `/analytics`.
- Verification: syntax PASSED, 109/109 original, 63/63 enhancement, 118/118 full-system, 18/18 UI/button, 16/16 analytics; Chromium confirmed KPI values, all five charts, `printCalled = true`, weekly tab switching and zero console errors.

## v16 combined history hub and sidebar cleanup (2026-11-21)

- Rebuilt `templates/booking_history.html` as a history hub with two in-place buttons, **Booking History** and **Activity Log**. Each button is a real `<button type="button">` with `data-history-tab`; no anchor scroll is used. The tab switch captures and restores `window.scrollY` immediately and in `requestAnimationFrame`, and mirrors the active section to `?tab=`.
- Added `activity_context()` to `lazaro_enhancements.py` so the combined hub reuses the same activity-log query, summary, filters and pagination as the focused `/activity` view. The hub uses `ashow`, `tab` and its own filter IDs so the two sections stay independent. No writes, schema changes or data rewrites.
- `/booking-history` now passes the full activity context to Owners; Staff get Booking History only and never see the Activity Log button, records or summary. Invalid `?tab=` values fall back to Booking History.
- `/activity` is now a thin compatibility view over the shared context, so the focused route and its permissions remain unchanged.
- Removed **Activity Logs**, **Receipts** and **Refunds** from `templates/base.html`. `/activity`, `/receipts` and `/refunds` still render focused views, and Receipts/Refunds remain in the Payments hub.
- Added scoped `.hist-tabbar`, `.hist-tab` and `.hist-panel` styles (plus a shared `--grad` active state) to `static/enhancements.css`.
- Added `tests/run_history_hub_checks.py` (13 checks: both tabs/panels, compact reveals, server-side tab state, record rendering, role gating, invalid-tab fallback, sidebar cleanup, focused routes, scroll restoration, form tab carry-through and dead-control scan), all on a throwaway DB copy.
- Verification: syntax PASSED, 13/13 history hub, 109/109 original, 63/63 enhancement, 118/118 full-system, 18/18 UI/button and 16/16 analytics; Chromium confirmed both tabs switch in place with `scrollY = 0`, the sidebar has no Receipts/Refunds/Activity Logs links, `?tab=activity` opens the correct panel, and zero console errors.

## v17 compact month-scoped activity and no-scroll availability (2026-11-22)

- Activity Log (both the History Hub tab and the focused `/activity` view) is now scoped to **one month at a time** with a month dropdown that includes record counts, plus a 25-row page cap. The default is the current month when it has records, otherwise the newest month that does; `?month=YYYY-MM` deep-links any month. Date filters still work and resolve to the matching month.
- Guest home availability is now completely **in place**: *Check Availability* and calendar-day clicks no longer call `scrollIntoView`/`scrollTo`, so `scrollY` never changes. Results render as a compact grid that lists only open/pending rooms first, with an optional *Show all N accommodations* toggle instead of one very long list.
- No database writes, schema changes or route removals. Owner-only activity gating and every focused legacy route remain unchanged.
- Added `tzdata>=2024.1` to `requirements.txt` plus a fixed UTC+8 fallback for `ZoneInfo('Asia/Manila')`, so a fresh Windows virtual environment starts without `ZoneInfoNotFoundError`.
- Added `tests/run_compact_views_checks.py` (12 checks on a throwaway DB copy): month selector/default/switching, focused-view parity, Staff gating, page cap, no-scroll JS, in-place fetch/render and compact grid.
- Verification: syntax PASSED, 12/12 compact views, 130/130 original, 63/63 enhancement, 18/18 UI/button, 15/15 analytics, 13/13 history hub and 118/118 full-system; Chromium confirmed `scrollCalls = []`, `scrollY = 0` after both Check Availability and a second date click, 8 available rooms rendered in place, and zero console errors.

### v17 sidebar and hash cleanup (2026-11-22)

- Removed **Activity Logs** from the Owner sidebar in `templates/base.html`. The Activity Log now lives only inside the Booking History hub; `/activity` stays as a working focused/legacy route.
- Guest home no longer emits `#availability` anywhere: *Check Availability* is a real `<button>`, the accommodation filter form and the calendar month links use plain URLs, and room-detail month links do the same. Guest pages also disable `scroll-behavior: smooth`, and stale `#availability` hashes are stripped without navigation.
- Calendar-day clicks now explicitly `preventDefault()` before the in-place fetch, so no browser focus/native scroll can move the page.
- Extended `tests/run_compact_views_checks.py` to 14 checks and flipped the history-hub sidebar assertion to require all three links (Activity Logs, Receipts, Refunds) to be hidden.
- Verification: 14/14 compact views, 13/13 history hub, 130/130 original, 63/63 enhancement, 18/18 UI/button, 15/15 analytics and 118/118 full-system; Chromium confirmed `scrollY = 0`, no scroll calls, no hash in the URL, 8 available rooms and zero console errors after both Check Availability and a date click.

## v18 real room catalog (2026-11-25)

- Removed the six v14 sample accommodations (Garden Suite, Family Room, Poolside Villa, Barkada Room, Honeymoon Suite, Executive Cottage) and installed the three real guest options: **Whole Resort ₱20,000**, **Ground floor ₱8,000** and **2nd floor ₱10,000**, all flat `per booking` rates.
- **Whole Resort** is the whole house with **no guest limit**. `capacity = 0` is now a first-class value: booking validation, availability checks, `api_availability`, `api_day`, guest cards, booking form, room detail, admin capacity column and reservation detail all show **No guest limit** instead of rejecting large groups.
- Full amenity lists from the owner are stored verbatim and surfaced in the admin **Rooms & Cottages** table plus guest room detail pages. Admin amenity shortcut chips were expanded to cover every requested amenity, and the textarea now accepts up to 1,000 characters.
- Added `lazaro_rooms.py` as the single source of truth for the catalog, `tools/update_rooms_20261125.py` for a safe idempotent live update, and updated fresh-database seeding so a new clone starts with the real options instead of the old demo cottage.
- Data safety: timestamped backup made before every write; the one reservation attached to the removed *Barkada Room* was re-pointed to *Ground floor* with an internal note and its original amount preserved. Accounts, passwords and legacy routes were untouched.
- Follow-up cleanup: the older `Demo Family Cottage`, `Day Tour` and `Overnight` accommodation rows had survived because the first script only targeted the six sample names. `tools/remove_legacy_rooms_20261125.py` removes them, keeps their three reservations by re-pointing to *Ground floor* / *2nd floor* with notes and unchanged amounts, and preserves the append-only audit log. Fresh databases already seed only the three real options.
- Verification: syntax PASSED, 38/38 UI/button, 14/14 compact views, 13/13 history hub, 130/130 original, 63/63 enhancement and 15/15 analytics. Live DB integrity `ok`, foreign-key check empty.

## v18 guest room-detail redesign + blue theme (2026-11-25)

- The room detail page is now a strict 50/50 grid: gallery on the left, room facts, **About this floor**, description and amenities on the right. The booking form moved below both columns as an expanded table with Rate, Stay type, Check-in, Check-out, Guests and a live Estimated total.
- Gallery slides are ordered house first, then amenities. Only the left/right arrows change slides; thumbnails, counter/caption labels, auto-advance and the lightbox were removed. The availability calendar, *Questions about this floor?* and *Good to know* blocks are gone from the detail page.
- The *Day-use visit (no overnight stay)* checkbox was replaced by an **Overnight / Day-use** select. Day-use clears and hides check-out, and the booking table shows `—` for it.
- Amenities are now sorted alphabetically through `lazaro_rooms.amenity_list()` on guest cards, room detail, the admin **Rooms & Cottages** table and its shortcut chips.
- **Track your booking** opens from a Contact-style modal with booking reference + email/number; `/track` remains a working full-page fallback and no longer uses the *Find my reservation* heading.
- Guest menu, welcome banner overlay and guest page background are blue in light and dark themes (`azure.css`, section 14). Guest home availability still renders in place with no scrolling.
- Verification: syntax PASSED, 38/38 UI/button, 14/14 compact views, 13/13 history hub, 130/130 original, 63/63 enhancement and 15/15 analytics. Chromium DOM checks confirmed equal 469px/469px columns, two arrows, zero thumbnails, no calendar, working Day-use select and an open track modal with fields `ref` + `contact`.

## Windows auto-start for the public Tailscale URL (2026-11-25)

- `scripts/start_lazaro_tailscale.ps1` starts Flask only when port 5000 is free, waits for Tailscale, and re-applies `tailscale funnel --bg 5000` if the public proxy is missing. It also restarts Flask when `.env` is newer than the running process, so new email credentials take effect.
- A shortcut named **Lazaro Tailscale Funnel** was installed in the Windows Startup folder, so the public URL is restored at every logon. `scripts/start_lazaro_tailscale.bat` runs the same helper manually.
- Logs: `logs/tailscale_funnel_startup.log`, `logs/flask.out.log`, `logs/flask.err.log` (ignored by Git). Verified externally: `https://lazaroprivateresort.tailf0af98.ts.net/healthz` → `{"ok":true}`.
- Email fix: created `.env` with Gmail SMTP; direct `smtp.gmail.com:587` login + send passed, and `app.send_email()` returned `True`. The original failure was a Flask process started before `.env` existed, not Tailscale.

## Whole Resort photo gallery (2026-11-25)

- Added the eight supplied photos to `accommodation_photos` for **Whole Resort**. Each was normalized to a padded **1200×900** JPEG (`whole-resort-01.jpg` … `whole-resort-08.jpg`), preserving the entire image without stretching.
- Normalized the bundled house view to `whole-resort-house.jpg` (also 1200×900) and stored it as the accommodation's main image, so the slider always opens with the house. `app.py` keeps this main image first even when extra photos exist.
- `azure.css` forces `html .rd-gallery .rd-stage { aspect-ratio: 4 / 3 }` and `html .rd-img { object-fit: cover }`; all nine slides render at the same 1200×900 size with no crop distortion.
- Backups: `backups/lazaro_resort_before_whole_resort_photos_20261125_20261125_223026.db` and `backups/lazaro_resort_before_whole_resort_house_20261125_20261125_223349.db`. Integrity `ok`.
- Verification: public `/rooms/10` shows 9 slides in order (house → 8 photos), all image URLs return 200, Chromium reports one unique natural size `1200x900`, computed `object-fit: cover`, stage `4 / 3`, and all 38/38 UI checks pass.

## v19 self-service password reset and payment details (2026-11-27)

- `/forgot-password` accepts an active staff email and emails a six digit code (15 minutes, five wrong guesses, `password_reset_codes` table) instead of a link; a local-only account such as `owner@lazaro.local` has its code delivered to the resort inbox and the email names the account. `/reset-password` asks for the code first, then the same new-password/confirm fields as Account Settings, and a successful reset invalidates the code and any open reset. Old emailed links now redirect to `/forgot-password`.
- Both **Reset** controls in the Booking History hub clear every active filter, stay on the selected tab and preserve the other panel's revealed state.
- **Rooms & Cottages** has a confirmed **Delete** action that soft-deletes (`active = 0`) so reservations, photos, receipts and history survive; the edit form can restore it.
- **Pay through** details are owner-configurable in Profile → Resort information: bank name/number, bank QR image, GCash number, plus always-available Cash. The same plain-text block is now asserted inside the automatic booking email body.
- Booking, room-detail and availability validation enforce the per-room guest limit, with `capacity = 0` meaning **No guest limit** and a safety ceiling of 500 guests.
- `SCHEMA_VERSION` is 5. Existing databases are backed up before the additive `resort` payment columns are installed; the live database was upgraded from 4 to 5 with a backup and remains `integrity_check = ok`, foreign keys `[]`.

## v20 single-screen guest welcome (2026-11-27)

- `html.home-fixed` locks the guest home to one viewport. Gallery and long About blocks were removed from this route, and hero/calendar are a permanent 50/50 grid that never stacks.
- **Check Availability** and any open date open a modal with the rooms requestable on that date; each open room links straight to its detail page with `?checkin=<date>`. No `scrollIntoView`, `scrollTo` or `#availability` navigation remains.
- The whole six-row month grid is visible at once; legend and hint lines are hidden only on this route.

## v21 Book Now calendar, one-group bookings and compact rooms (2026-11-27)

- The calendar heading now reads **Book Now** on one line in the resort's Playfair Display heading face, uppercase with light tracking, the theme-aware `--primary-deep` accent and a short gold underline. The calendar card is a theme-aware frosted glass panel: `--glass` / `--glass-strong` gradients, `--glass-border`, `--glass-hi` and a 16px backdrop blur/saturation, so it stays white in light mode and deep blue in dark mode. The guest nav no longer overrides the shared menu sizing, so its 44px links and 44px logo match `/rooms`. The `.gcal` container starts directly below the heading (card-head margin removed), and `.cal-grid` grows up to 440px, capped at 340px on shorter viewports, so all 42 cells stay on screen without scrolling. The login auth footer now puts **Forgot password?** on the right.
- Adjacent-month cells are no longer dead: December 1–6 shown in the November grid are real `<button class="cal-day out">` elements with `data-date`, so the popup and **Book this room** links work for them too.
- The resort is treated as **single occupancy**. A new `find_resort_conflicts()` helper is used by `/api/day`, `/api/availability`, `/rooms`, `/book` (including the write-time recheck), staff confirmation, reservation conflicts and guest confirmation. One confirmed booking on a date now closes every remaining room for those dates.
- Staff dashboard calendars can still focus on one accommodation via `?acc=`; guest calendars always show resort-wide state.
- The rooms page dropped **Rooms, cottages & packages**. Its filter card and room cards were compacted (smaller images, two-line descriptions, two tags, smaller buttons) and kept in three columns down to 560px so all three rooms fit one viewport at normal desktop sizes.
- Corrected live rates: **Ground floor ₱8,000**, **2nd floor ₱10,000**, **Whole Resort ₱20,000**. `lazaro_rooms.py`, admin quick-rate chips and the MySQL seed shortcuts were updated; the live catalog was changed after the timestamped backup `backups/lazaro_resort_before_price_update_20261127_20261127_091757.db`.
- Verification: syntax and `git diff --check` PASSED; 161/161 original (including the new pay-through booking-email body assertion), 63/63 enhancement, 24/24 compact views, 17/17 history hub, 15/15 analytics and 39/39 UI/button. Chromium: home 1000×700 page/viewport, 42/42 cells visible, December 1 popup with three bookable rooms, booked date returns `open: 0`, `/rooms` page height 700px, zero console errors.
- Current external blockers are unchanged: the public Tailscale funnel is logged out (`unexpected state: NoState`) and outbound SMTP connections are refused (`WinError 10061`), so real email delivery and the public URL are unavailable until the provider/network is fixed. The Gmail App Password also remains in Git history and must be rotated before sharing.

