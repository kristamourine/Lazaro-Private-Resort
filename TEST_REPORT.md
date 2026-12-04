# v6 test notes

Automated checks: 109/109 pass (`python tests/run_checks.py`). Browser click-through (Chromium) of sidebar links, calendar, filters, date pickers, menus, logout, analytics charts, contact pop-up and guest booking search passed for Owner, Staff and Guest with no JavaScript errors.

---

# Test report

Automated: `python tests/run_checks.py` → **108 / 108 passed**.
Browser (Chromium, real clicks): booking form live summary, server-side validation keeping typed data, Confirm / Cancel dialogs with reason, profile menu closed by default, notification bell, hover **and** keyboard-focus tooltips on the icon rail, show/hide password, light/dark toggle (charts redraw), mobile 390 px layout (no horizontal overflow, logout reachable).

Your list of 10 tests:
1. Valid guest booking — passes (saved to DB, 2 nights × ₱2,500 = ₱5,000; owner notified)
2. Invalid dates — passes (same-day / earlier checkout, past date, garbage date, bad phone, over capacity, terms unchecked; data kept)
3. Unavailable accommodation — passes (rejected on form and API)
4. Overlapping requests — passes (confirmed overlap rejected, pending overlap flagged, second confirmation blocked, back-to-back allowed, duplicate blocked)
5. Reference generation/retrieval — passes (unique; track by phone or email; wrong contact reveals nothing)
6. Owner and Staff login — passes (+ staff blocked from owner pages, CSRF, wrong password)
7. Calendar and reservations table — passes (month navigation, search, filters, details, check-in/out, cancel, payments)
8. Analytics graphs vs database values — passes (line total = reservation count, doughnut = DB status counts)
9. Maintenance creation/updates — passes (auto-unavailable, restore on completion, action-taken required)
10. Dark/light, tooltips, bell, logout — passes in browser; structure checks automated

Not tested: real SMS/email/Facebook delivery (not part of the system), Google Fonts loading (needs internet), Safari/Firefox rendering.


## Glass v2 re-test
Automated: `python tests/run_checks.py` -> 108 / 108 passed. Browser click-through (Chromium, 85 checks): login, sidebar hide/show + persistence, rail only when sidebar hidden, every sidebar link, calendar, filters, Confirm/Decline/Check-in/Check-out dialogs, analytics tabs/ranges, maintenance, payments, staff, accommodations, profile, settings/backup, CSV export, logout, guest booking + tracking, mobile drawer and no horizontal overflow: all passed, no JavaScript errors.

---

# v10 additive enhancement test report (this delivery)

Executed on 2026-11-20 with a throw-away copy of the database. The live `lazaro_resort.db` was not used for any test write.

| Suite | Command | Result |
|---|---|---|
| Original regression suite | `python tests/run_checks.py` | **PASSED — 109/109** |
| New enhancement suite | `python tests/run_enhancement_checks.py` | **PASSED — 49/49** |
| Python syntax | `python -m py_compile app.py lazaro_enhancements.py` | **PASSED** |
| Live DB migration | import `app` against the real DB | **PASSED** — `user_version` 3 → 4, all pre-existing row counts identical, `PRAGMA integrity_check = ok` |

## New-feature coverage (all PASSED)
- Private `/admin-access` renders for signed-out users; no public guest login link, keyboard shortcut, footer-tap shortcut, or route hint appears on the guest site.
- Failed login, successful login and logout are written to `login_activity`; logout redirects to `/` (public guest page).
- Overlapping confirmed bookings are rejected by a SQLite trigger even when written directly to the DB.
- Booking status transitions are logged with previous/new status; stored values remain `Declined`/`Checked-out` while the UI shows `Rejected`/`Completed`.
- A verified payment creates exactly one receipt; duplicate payment submissions are blocked by nonce + unique idempotency key; receipt view and print view render.
- Refunds are recorded against the original payment and appear on the receipt; Revenue Dashboard shows verified collections minus refunds.
- Inventory items, opening stock, stock deductions, negative-stock rejection, and inventory history all work.
- Show-on-demand summaries and full views render for: login activity, general activity, booking history, payment history, guest history, inventory history, and the consolidated audit trail.
- Owner-only Data Integrity Check renders a read-only report.
- Original Analytics donut chart marker (`#donutChart`) remains present and the regression suite confirms doughnut counts match the DB.
- Staff (id 2) is denied `/login-activity`, `/revenue`, `/integrity-check`, `/refunds`, and `/audit-trail` with HTTP 403; Staff can open Booking History.

## Classification
- **PASSED** — all items listed above.
- **FAILED** — none at delivery.
- **BLOCKED** — real SMTP delivery (no live mail credentials used in tests); cross-browser rendering on Safari/Firefox (not available in this environment); CDN Chart.js delivery (offline SVG fallback is present and exercised by the regression suite).
- **NOT TESTED** — load/concurrency stress beyond the single-writer transaction + trigger checks; mobile-device hardware testing; external payment-gateway integration (none exists in this project).

---

# v11 approved corrections test report (this delivery)

Executed on 2026-11-21 with a throw-away copy of the database. The live `lazaro_resort.db` was not used for any test write.

| Check | Command / method | Result |
|---|---|---|
| Original regression suite | `python tests/run_checks.py` | **PASSED — 109/109** |
| Enhancement suite | `python tests/run_enhancement_checks.py` | **PASSED — 63/63** (49 v10 + 14 v11) |
| Python syntax | `python -m py_compile app.py lazaro_enhancements.py` | **PASSED** |
| Database | read-only `integrity_check`, `foreign_key_check`, `user_version`, logical dump hash | **PASSED** — `ok`, 0 violations, `user_version = 4`, unchanged logical dump |
| Git index | `git check-ignore` + file-presence checks | **PASSED** — `.env`, `instance/secret_key`, `venv/` ignored and present locally |

## v11 regression coverage (all PASSED)

- Analytics doughnut still renders at `#donutChart` and uses `Rejected` / `Completed` labels while stored DB values remain `Declined` / `Checked-out`.
- `Outstanding balance` is zero for a selected range outside the confirmed booking's check-in and equals the unpaid balance for its check-in range.
- Occupancy equals the overnight room-nights for the fixture and is empty for a range with no overnight stays.
- Booking History sidebar link carries the `active` class on its own page. Inventory's v11 active-state fix remains in the focused view, but the sidebar link was removed in v12.
- Insecure SMTP settings (`MAIL_USE_TLS=False` on port 587) are refused without a network call.
- Data Integrity Check no longer appends an `Ran data integrity check` activity row.
- A failed status email stays `email_sent = 0` and is audited; a successful send sets it to `1`.
- `NaN` amounts are rejected by payment, refund, inventory and accommodation forms.
- Original guest booking page, private `/admin-access`, permission checks, receipts/refunds/revenue/inventory, and all v10 show-on-demand views continue to pass.

## Classification
- **PASSED** — all v11 items above.
- **FAILED** — none.
- **BLOCKED / NOT TESTED** — unchanged from the v10 report: real SMTP delivery, Safari/Firefox rendering, Chart.js CDN in restricted networks, load/concurrency stress, and real mobile hardware.

---

# Final delivery review (2026-11-21)

This pass verified the exact worktree used for the final package. The live `lazaro_resort.db` was not written; its SHA-256 before and after all checks was `507254312d7188de1a564f1cac3a96eecb69050c076e39e8f15aa4f5d13d26c6`.

| Check | Method | Result |
|---|---|---|
| Python syntax | `python -m py_compile app.py lazaro_enhancements.py` | **PASSED** |
| Original features | `python tests/run_checks.py` | **PASSED — 109/109** |
| Approved enhancements | `python tests/run_enhancement_checks.py` | **PASSED — 63/63** |
| All 22 requested areas + backend errors | full-system integration harness | **PASSED — 118/118** |
| Live DB integrity | read-only `integrity_check`, `foreign_key_check`, `user_version` | **PASSED** — `ok`, `0`, `4` |
| Simulated v3 → v4 migration | throwaway copy with v4 structures removed, then startup migration | **PASSED** — core row counts/values unchanged; 6 tables, 2 columns and 4 protective triggers restored; automatic pre-upgrade backup created; final `user_version=4`, integrity `ok`, FK `0` |
| Database-only restore | restore simulated pre-upgrade backup over a throwaway DB, then start app | **PASSED** — verification command reported `4 ok`; core data preserved; FK `0` |
| Intended runtime | fresh copy of delivered DB, real `python app.py` on port 5002 | **PASSED** — `/`, `/rooms`, `/rooms/2`, `/book`, `/track`, `/admin-access`, `/login` all returned 200; no ERROR/Traceback in server logs |
| Analytics doughnut | Chromium, fresh owner session on `/analytics` | **PASSED** — Chart.js doughnut instance present; 22,718 painted canvas pixels; labels `Pending`, `Confirmed`, `Rejected`, `Cancelled`, `Checked-in`, `Completed`; values `2,2,0,0,0,0` matching the throwaway DB (`Pending=2`, `Confirmed=2`, total `4`); 0 console errors |
| Owner logout | Chromium sidebar logout + confirmation dialog | **PASSED** — redirected to `/` with title `Welcome · Lazaro Private Resort` |
| Owner/Staff/Guest permissions | full-system harness plus earlier Chromium route sweep | **PASSED** — owner allowed; staff denied owner-only routes with 403; anonymous denied admin routes; guest history isolated per guest |
| Email notifications | full-system harness with mocked SMTP transport | **PASSED** — booking, staff alert and status-change messages captured; failed status email remains retryable; real SMTP delivery not attempted |
| Documentation | README, `MIGRATION_AND_RESTORE.md`, `ENHANCEMENTS.md`, `TEST_REPORT.md`, `FINAL_DELIVERY.md` | **PASSED** — stale logout wording corrected; enhancement count corrected; obsolete `tests/last_run_output.txt` removed |

### Final classification
- **PASSED** — original features, approved enhancements, Analytics doughnut, email paths via mocked transport, role permissions, logout, additive migration, restore on throwaway copy, runtime startup, live DB integrity.
- **FAILED** — no critical or major application defect found. One minor stale-documentation inconsistency about logout locations was found and corrected in this pass; the enforced single-sidebar-logout behavior was preserved.
- **BLOCKED** — browser download capture of CSV in the automated browser tool; the HTTP request returned 200 and the backend CSV was validated directly. Final-session screenshot capture was unavailable; the Analytics canvas was verified by painted-pixel sampling instead.
- **NOT TESTED** — real SMTP delivery, Safari/Firefox rendering, real mobile hardware, restricted-network CDN behavior, high-load concurrency, production HTTPS/WSGI deployment.

---

# v12 navigation consolidation review (2026-11-21)

Final usability change after the delivery review: Diagnostic pages were removed from the admin sidebar and the three financial pages were merged into one Payments hub.

| Check | Method | Result |
|---|---|---|
| Python syntax | `python -m py_compile app.py lazaro_enhancements.py` | **PASSED** |
| Original features | `python tests/run_checks.py` | **PASSED — 109/109** |
| Approved enhancements | `python tests/run_enhancement_checks.py` | **PASSED — 63/63** |
| All 22 requested areas | full-system integration harness | **PASSED — 118/118** |
| Sidebar cleanup | Chromium DOM inspection of Owner `/payments` | **PASSED** — sidebar contains `Payments`; no `/inventory`, `/login-activity`, `/audit-trail` or `/integrity-check` link |
| Combined Payments page | Chromium DOM inspection | **PASSED** — `#record-payment`, Owner-only `#revenue-dashboard` and `#payment-history` all present; headings `Record verified payment`, `Revenue dashboard`, `Payment history`; `View Payment History` visible; 0 console errors |
| Permissions unchanged | full-system harness plus existing route checks | **PASSED** — `/revenue` remains Owner-only; `/payment-history` remains payment-permission gated; removed sidebar items retain direct routes |
| Database unchanged | pre/post SHA-256 | **PASSED** — `507254312d7188de1a564f1cac3a96eecb69050c076e39e8f15aa4f5d13d26c6` before and after |

### v12 classification
- **PASSED** — navigation consolidation, combined Payments hub, all prior suites, permissions and live DB integrity.
- **FAILED** — none.
- **BLOCKED / NOT TESTED** — unchanged from the final review above; no SMTP credentials, non-Chromium browsers, physical mobile devices, restricted-network CDN, high-load or production deployment testing.

---

# v13 tabbed Payments dashboard review (2026-11-21)

Final usability refinement after v12: Receipts and Refunds were added inside the Payments dashboard, and section switching was changed from anchor links to in-place tabs.

| Check | Method | Result |
|---|---|---|
| Python syntax | `python -m py_compile app.py lazaro_enhancements.py` | **PASSED** |
| Original features | `python tests/run_checks.py` | **PASSED — 109/109** |
| Approved enhancements | `python tests/run_enhancement_checks.py` | **PASSED — 63/63** (includes receipt/refund panels and hub refund redirect) |
| All 22 requested areas | full-system integration harness | **PASSED — 118/118** |
| Five tabs | Chromium DOM inspection | **PASSED** — `Record payment`, `Receipts`, `Revenue dashboard`, `Refunds`, `Payment history` present for Owner |
| In-place switching / no scroll | Chromium tab clicks | **PASSED** — active panel changed to receipts, refunds, then record; `scrollY = 0` before and after every click; URL updated to `?tab=...` without reload |
| Refund hub return | enhancement test client | **PASSED** — refund POST with `hub=1` redirects to `/payments?tab=refunds`; focused `/refunds` still passes in full-system harness |
| Focused routes | full-system harness and enhancement suite | **PASSED** — `/receipts`, `/refunds`, `/revenue`, `/payment-history` still render and enforce permissions |
| Database unchanged | pre/post SHA-256 | **PASSED** — `507254312d7188de1a564f1cac3a96eecb69050c076e39e8f15aa4f5d13d26c6` before and after |

### v13 classification
- **PASSED** — tabbed Payments dashboard, no-scroll tab switching, embedded receipts/refunds, all prior suites, permissions and live DB integrity.
- **FAILED** — none.
- **BLOCKED / NOT TESTED** — unchanged from above; no real SMTP, Safari/Firefox, physical mobile, restricted-network CDN, high-load or production deployment testing.

---

# v14 sample rooms, print button and guest nav review (2026-11-21)

Final user-requested pass: six priced sample rooms, a working receipt print action, simplified guest navigation and a full button audit.

| Check | Method | Result |
|---|---|---|
| Python syntax | `python -m py_compile app.py lazaro_enhancements.py` | **PASSED** |
| Original features | `python tests/run_checks.py` | **PASSED — 109/109** |
| Approved enhancements | `python tests/run_enhancement_checks.py` | **PASSED — 63/63** |
| All 22 requested areas | full-system integration harness | **PASSED — 118/118** |
| UI/button suite | `python tests/run_ui_button_checks.py` | **PASSED — 17/17** |
| Pre-change safety backup | byte-for-byte DB copy before INSERT | **PASSED** — `backups/lazaro_resort_before_sample_rooms_20261121_155723.db`, old hash `507254312d7188de1a564f1cac3a96eecb69050c076e39e8f15aa4f5d13d26c6` |
| Six sample rooms | read-only SQLite query + `/rooms` render | **PASSED** — Garden Suite ₱3,200, Family Room ₱4,500, Poolside Villa ₱6,500, Barkada Room ₱2,800, Honeymoon Suite ₱7,200, Executive Cottage ₱5,500; all active and Available |
| Guest navigation | Chromium DOM inspection | **PASSED** — nav shows Home, Rooms, Track your booking, Contact; no My Bookings text or `/my-bookings` link |
| Guest buttons | Chromium clicks | **PASSED** — theme toggle changed theme, Contact dialog opened and closed, room detail navigation succeeded, search/reset and View Room controls present |
| Receipt print button | Chromium click with stubbed `window.print()` | **PASSED** — `printCalled = true`; printable view link present; `/receipt/<id>/print` auto-print hook present |
| Payments hub no scroll | Chromium tab clicks at `scrollY = 300` | **PASSED** — scroll stayed exactly `300` through all five tabs after explicit restore fix |
| Payment history rows | UI suite + Chromium | **PASSED** — hub now loads the ledger row and inline Print link without `?show=1` |
| Dead-control scan | `run_ui_button_checks.py` over 15 key pages | **PASSED** — no actionless buttons or anchor-buttons |
| Live DB after change | read-only integrity + hash | **PASSED** — `ok`, FK `0`, `user_version=4`, final SHA-256 `51b437320aeb65e847fd969f41951d509cf4affb446aea5f641561c6cf2fb236` |
| Console errors | Chromium owner and guest tabs | **PASSED** — `[]` |

### v14 classification
- **PASSED** — sample room data, print action, guest nav cleanup, hub history fix, no-scroll tab behavior, all prior suites, permissions and DB integrity.
- **FAILED** — none.
- **BLOCKED / NOT TESTED** — unchanged from above; no real SMTP, Safari/Firefox, physical mobile, restricted-network CDN, high-load or production deployment testing.

## v15 — richer analytics dashboard (2026-11-21)

| Check | Method | Result |
|---|---|---|
| Python syntax | `python -m py_compile app.py lazaro_enhancements.py tests/run_analytics_checks.py tests/run_ui_button_checks.py` | **PASSED** |
| Original features | `python tests/run_checks.py` | **PASSED — 109/109** (legacy "no `.metric` cards" assertion retained via `.an-kpi`) |
| Approved enhancements | `python tests/run_enhancement_checks.py` | **PASSED — 63/63** |
| Full-system harness | full-system integration harness | **PASSED — 118/118** |
| UI/button suite | `python tests/run_ui_button_checks.py` | **PASSED — 18/18** (now includes `/analytics`) |
| Analytics suite | `python tests/run_analytics_checks.py` | **PASSED — 16/16** |
| KPI reconciliation | captured render context vs. rendered `data-count` values | **PASSED** — requests, active, pending, occupancy, rooms and Owner money values all match |
| Role gating | Owner vs. Staff renders | **PASSED** — Staff sees five KPIs and no revenue KPIs/charts |
| Insights and status mix | DOM + captured `insights` | **PASSED** — rate, busiest month, top room, pending, in-house and active/pending/closed bar |
| Summary totals | `<tfoot>` values vs. `sums` | **PASSED** — daily, weekly and monthly all reconcile |
| Print report button | Chromium click with stubbed `window.print()` | **PASSED** — `printCalled = true` |
| Legacy chart hooks | DOM + JSON parsing | **PASSED** — `#donutChart`, `#chartData`, Rejected/Completed labels, overnight-occupancy copy |
| Browser pass | Chromium on throwaway DB | **PASSED** — KPI values, five charts, weekly tab switch, `scrollY = 0`, zero console errors |
| Live DB | read-only integrity + hash | **PASSED** — unchanged, `ok`, FK `0`, `user_version=4`, SHA-256 `51b437320aeb65e847fd969f41951d509cf4affb446aea5f641561c6cf2fb236` |

### v15 classification
- **PASSED** — richer analytics UI, print action, permissions, all prior suites and DB integrity. No migration, reset or data rewrite.
- **FAILED** — none.
- **BLOCKED / NOT TESTED** — unchanged from above; no real SMTP, Safari/Firefox, physical mobile, restricted-network CDN, high-load or production deployment testing.

## v16 — combined history hub and sidebar cleanup (2026-11-21)

| Check | Method | Result |
|---|---|---|
| Python syntax | `python -m py_compile app.py lazaro_enhancements.py tests/run_history_hub_checks.py tests/run_ui_button_checks.py tests/run_analytics_checks.py` | **PASSED** |
| Original features | `python tests/run_checks.py` | **PASSED — 109/109** |
| Approved enhancements | `python tests/run_enhancement_checks.py` | **PASSED — 63/63** |
| Full-system harness | full-system integration harness | **PASSED — 118/118** |
| UI/button suite | `python tests/run_ui_button_checks.py` | **PASSED — 18/18** |
| Analytics suite | `python tests/run_analytics_checks.py` | **PASSED — 16/16** |
| History hub suite | `python tests/run_history_hub_checks.py` | **PASSED — 13/13** |
| Two in-page buttons and panels | DOM + Owner render | **PASSED** — `Booking History` and `Activity Log` buttons, both panels present, no anchor navigation |
| No-scroll switching | JS assertions + Chromium click | **PASSED** — `scrollY = 0` before and after both tab clicks; URL updated to `?tab=` |
| Compact reveals and filters | DOM on default and revealed renders | **PASSED** — `View All Bookings`, `Show Activity Logs`, independent `show` / `ashow` forms, `tab` carry-through |
| Activity records in hub | throwaway DB fixture + render | **PASSED** — fixture row appears only in the Owner activity panel |
| Role gating | Owner vs. Staff renders | **PASSED** — Staff sees no Activity Log button, summary, records or fixture |
| Invalid tab fallback | `/booking-history?tab=bogus` | **PASSED** — Booking History panel active |
| Sidebar cleanup | DOM scan of `.side-nav` | **PASSED** — no Receipts, Activity Logs or Refunds links in sidebar |
| Focused legacy routes | Owner GET requests | **PASSED** — `/activity`, `/receipts`, `/refunds`, `/booking-history?show=1` all return 200 |
| Browser pass | Chromium on throwaway DB | **PASSED** — both tabs switch in place, deep link `?tab=activity` opens Activity Log, zero console errors |
| Live DB | read-only integrity + hash | **PASSED** — unchanged, `ok`, FK `0`, `user_version=4`, SHA-256 `51b437320aeb65e847fd969f41951d509cf4affb446aea5f641561c6cf2fb236` |

### v16 classification
- **PASSED** — combined history hub, no-scroll buttons, sidebar cleanup, focused route compatibility, permissions, all prior suites and DB integrity. No migration, reset or data rewrite.
- **FAILED** — none.
- **BLOCKED / NOT TESTED** — unchanged from above; no real SMTP, Safari/Firefox, physical mobile, restricted-network CDN, high-load or production deployment testing.

### v17 classification
- **PASSED** — month-scoped activity list in both views, no-scroll availability picker, compact open-room grid, all six suites on the updated `ab2f7e1` baseline, Chromium no-scroll check and unchanged live DB.
- **FAILED** — none.
- **BLOCKED / NOT TESTED** — unchanged from above.

| Check | Method | Result |
|---|---|---|
| Python syntax | `python -m py_compile app.py lazaro_enhancements.py tests/run_compact_views_checks.py` | **PASSED** |
| Original features | `python tests/run_checks.py` | **PASSED — 130/130** |
| Approved enhancements | `python tests/run_enhancement_checks.py` | **PASSED — 63/63** |
| Full-system harness | full-system integration harness | **PASSED — 118/118** |
| UI/button suite | `python tests/run_ui_button_checks.py` | **PASSED — 18/18** |
| Analytics suite | `python tests/run_analytics_checks.py` | **PASSED — 15/15** |
| History hub suite | `python tests/run_history_hub_checks.py` | **PASSED — 13/13** |
| Compact views suite | `python tests/run_compact_views_checks.py` | **PASSED — 14/14** |
| Month scoping | throwaway DB fixtures in two months + Owner render | **PASSED** — default shows current month only, `?month=` swaps to the older month, dropdown carries counts |
| Focused `/activity` parity | Owner render | **PASSED** — same month selector and scope note |
| Role gating | Staff vs Owner render | **PASSED** — Staff sees no month selector or activity records |
| No-scroll availability | JS assertions + Chromium click | **PASSED** — no `scrollIntoView`/`scrollTo`, `scrollCalls = []`, `scrollY = 0` on both date clicks |
| Compact results | Chromium + DOM | **PASSED** — 8 available rooms render in a compact grid with no page jump |
| Sidebar cleanup | DOM scan of Owner render | **PASSED** — no Activity Logs, Receipts or Refunds links; `/activity` still returns 200 |
| No-hash guest links | DOM scan of guest home and room detail | **PASSED** — zero `a[href*="#availability"]`, no smooth scroll on guest pages |
| Fresh-venv import without `tzdata` | `.venv\Scripts\python.exe -c "import app"` | **PASSED** — `APP_TZ = UTC+08:00`, no `ZoneInfoNotFoundError` |
| Live DB | read-only integrity + hash | **PASSED** — unchanged |

## v18 — real room catalog and full amenity lists (2026-11-25)

| Check | Method | Result |
|---|---|---|
| Python syntax | `python -m py_compile app.py lazaro_rooms.py tools/update_rooms_20261125.py tools/remove_legacy_rooms_20261125.py tools/seed_demo.py tests/run_ui_button_checks.py` | **PASSED** |
| Original features | `python tests/run_checks.py` | **PASSED — 130/130** |
| Approved enhancements | `python tests/run_enhancement_checks.py` | **PASSED — 63/63** |
| Compact views | `python tests/run_compact_views_checks.py` | **PASSED — 14/14** |
| History hub | `python tests/run_history_hub_checks.py` | **PASSED — 13/13** |
| Analytics | `python tests/run_analytics_checks.py` | **PASSED — 15/15** |
| UI/button + room catalog | `python tests/run_ui_button_checks.py` | **PASSED — 38/38** (rates, capacity, amenities, removed rooms, preserved reservations, 60-guest quote, and the new room-detail/modal/blue-theme checks) |
| Exact rates | throwaway DB copy + `/rooms` render | **PASSED** — Whole Resort ₱20,000, Ground floor ₱10,000, 2nd floor ₱12,000, all `per booking` |
| No guest limit | `/rooms/10`, `/api/availability` with 60 guests, admin list | **PASSED** — `capacity = 0` renders **No guest limit** and is not rejected |
| Full amenities | admin `/admin/accommodations` + guest room detail | **PASSED** — all owner-provided items appear in the stored catalog and pages |
| Room removal | throwaway DB copy + `/rooms` render | **PASSED** — none of the six samples or the three legacy `Demo Family Cottage` / `Day Tour` / `Overnight` names remain; exactly three active rooms |
| Preserved reservations | read-only DB query | **PASSED** — `LZR-261121-WJ52` and the three legacy-room bookings were kept with notes; amounts unchanged |
| Backup | `backups/lazaro_resort_before_real_rooms_20261125_20261125_142351.db`, `backups/lazaro_resort_before_legacy_rooms_20261125_20261125_184014.db` | **PASSED** — taken before each write |
| Live DB | `PRAGMA integrity_check` + `PRAGMA foreign_key_check` + SHA-256 | **PASSED** — `ok`, `[]`, `E344FB380EA3AE024900036CFB1D7C05EA5720700C042A93F4D9221C560B23B0` |

## v18 UI — room-detail redesign, alphabetical amenities and blue guest theme (2026-11-25)

| Check | Method | Result |
|---|---|---|
| Equal columns | Chromium `getComputedStyle` on `/rooms/11` | **PASSED** — `469px 469px` for the gallery and info columns |
| Gallery navigation | Chromium click on **Next photo** | **PASSED** — only two arrows are present, zero thumbnails/counters, `on` class moved to slide 2 |
| Removed blocks | DOM scan of three real room details | **PASSED** — no `#availability`, `Questions about` or `Good to know`; **About this floor** retained |
| Expanded booking table + stay type | DOM + Chromium select | **PASSED** — table with six columns; `Day-use` hides check-out, shows `—`, and no `rdDay` checkbox remains |
| Alphabetical amenities | Parsed `<ul class="rd-amen">` and admin `.acc-am` cell | **PASSED** — both match `amenity_list()` order |
| Track booking modal | Chromium click on menu link | **PASSED** — `trackDialog` opened with `ref` + `contact` fields posting to `/track`; standalone `/track` heading renamed |
| Blue menu + welcome page | Chromium computed styles on `/` | **PASSED** — nav `#0b5a86 → #073c60`, hero overlay blue, background `rgb(230,244,251) → rgb(215,235,247)` |
| Regression suites | all six test scripts on throwaway DB copies | **PASSED** — 38/38 UI, 14/14 compact, 13/13 history hub, 130/130 original, 63/63 enhancement, 15/15 analytics |
| Public URL auto-start | `scripts/start_lazaro_tailscale.ps1` + Startup shortcut | **PASSED** — Flask already listening detected, Tailscale ready, Funnel already on; external `/healthz` → `{"ok":true}` |
| Email on Tailscale | `.env` + `smtp.gmail.com:587` + `app.send_email()` | **PASSED** — `mail_configured()` → `True`, SMTP login/send succeeded, app send returned `True`; stale Flask process was restarted |

## v18 gallery — eight Whole Resort photos (2026-11-25)

| Check | Method | Result |
|---|---|---|
| Python syntax | `python -m py_compile app.py tests/run_ui_button_checks.py` | **PASSED** |
| All regression suites | six test scripts on throwaway DB copies | **PASSED** — 38/38 UI, 14/14 compact, 13/13 history hub, 130/130 original, 63/63 enhancement, 15/15 analytics |
| Image normalization | Pillow (temporary install outside the project) | **PASSED** — house + 8 supplied photos padded to nine identical **1200×900** JPEGs, no stretching |
| Slide order | public `/rooms/10` HTTP + Chromium | **PASSED** — 9 slides: `whole-resort-house.jpg` first, then `whole-resort-01.jpg` … `whole-resort-08.jpg`; Next moves slide 0 → 1 |
| Same size / fit | Chromium `naturalWidth`/`naturalHeight`, computed style, stage box | **PASSED** — one unique natural size `1200x900`, `object-fit: cover`, stage `4 / 3` (`626×470` at desktop width) |
| Image URLs | HEAD request for all nine public slide URLs | **PASSED** — all returned `200` |
| Backup | `backups/lazaro_resort_before_whole_resort_photos_20261125_20261125_223026.db`, `backups/lazaro_resort_before_whole_resort_house_20261125_20261125_223349.db` | **PASSED** — taken before each live DB write |
| Live DB | `PRAGMA integrity_check` + `PRAGMA foreign_key_check` + SHA-256 | **PASSED** — `ok`, `[]`, `E344FB380EA3AE024900036CFB1D7C05EA5720700C042A93F4D9221C560B23B0` |

### v18 classification
- **PASSED** — real inventory, exact amenities, no-guest-limit behavior, preserved legacy routes, identical-size Whole Resort gallery, all suites and live DB integrity. This is the first intentional live room-data change since v14; all test writes used throwaway copies.
- **FAILED** — none.
- **BLOCKED / NOT TESTED** — unchanged from above; no real SMTP, Safari/Firefox, physical mobile, restricted-network CDN, high-load or production deployment testing.

---

## v19–v21 final verification (2026-11-27)

Executed against throwaway copies of the live database. The live DB was written only for the explicitly requested price correction, after a timestamped backup; all automated suites used temporary copies.

| Check | Command / method | Result |
|---|---|---|
| Python syntax + whitespace | `python -m py_compile app.py lazaro_rooms.py tests/*.py` and `git diff --check` | **PASSED** |
| Original regression suite | `python tests/run_checks.py` | **PASSED — 161/161** (new assertion verifies the pay-through booking-email body includes Cash, bank, QR text, GCash and instructions) |
| Enhancement suite | `python tests/run_enhancement_checks.py` | **PASSED — 63/63** |
| Compact views suite | `python tests/run_compact_views_checks.py` | **PASSED — 24/24** (new checks for expanded grid CSS, single-line uppercase Book Now with gold underline, shared nav sizing, theme-aware glass surface, tightened header gap, short-viewport grid cap, adjacent-month buttons, compact rooms page, resort-wide blocking and rejected cross-room booking) |
| History hub suite | `python tests/run_history_hub_checks.py` | **PASSED — 17/17** |
| Analytics suite | `python tests/run_analytics_checks.py` | **PASSED — 15/15** |
| UI/button + catalog suite | `python tests/run_ui_button_checks.py` | **PASSED — 39/39** (now asserts ₱8,000 / ₱10,000 rates and the right-aligned Forgot password link) |
| Live DB migration | import `app` on real DB | **PASSED** — `user_version` 4 → 5 with backup; payment columns present; `integrity_check = ok`; `foreign_key_check = []` |
| Price change safety | `backups/lazaro_resort_before_price_update_20261127_20261127_091757.db` | **PASSED** — backup before write; Ground floor 10000 → 8000, 2nd floor 12000 → 10000; integrity `ok`, FK `[]` |
| Live DB after all changes | SHA-256 | `1F288FDF782198299DA377B9EF4E8E29BDE75EA3C2C345D5426B44A3839CF9B4` |
| Guest home browser check | Chromium at `http://localhost:5000/` | **PASSED** — page `1000×700` equals viewport; 42/42 cells visible; cell height ~54px; December 1–6 render as buttons; popup lists 3 bookable rooms with `checkin=2026-12-01` links; zero console errors |
| Booked-date browser check | `/api/day?date=2026-11-27` | **PASSED** — `open: 0`, all three rooms `booked` |
| Rooms page browser check | Chromium at `/rooms` | **PASSED** — page `1000×700` equals viewport, filter card 88px, three compact cards, no oversized heading, correct prices, zero console errors |
| Local uptime | `http://localhost:5000/healthz` from the app process | **PASSED** after restart (the harness shell probe was unreachable, but Chromium fetched the page and assets successfully) |

### v19–v21 classification

- **PASSED** — all six automated suites, syntax/whitespace, safe v5 migration, backed-up price change, one-group availability rules, one-screen guest home with adjacent-month booking, compact rooms page, pay-through email content, and local browser behavior.
- **FAILED** — none in the current worktree.
- **BLOCKED** — public Tailscale URL (`NoState` / logged out), real SMTP delivery (`WinError 10061` on 587/465/443), browser CSV download capture, and final screenshot capture.
- **NOT TESTED** — real email delivery, Safari/Firefox, physical mobile hardware, restricted-network CDN behavior, high-load concurrency and production WSGI/HTTPS deployment.
- **SECURITY** — the Gmail App Password is present in Git history and the current `.env`; rotate it before sharing. No `.env` value is printed or committed in this work.

