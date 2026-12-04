# v7 — Jungle Luxury (gold + forest green)
- static/jungle.css (new, loaded last in base.html, guest_base.html, login.html): forest-green/gold tokens, jungle light/firefly backdrop, luxury gold buttons, Chart.js containers.
- lazaro.css / theme.css / style.css: all teal/cyan/mint colours re-mapped to gold and forest green (status colours kept). Originals: none kept in zip.
- Analytics: Chart.js 4.4.1 (cdnjs) animated line (reservations), bar (revenue), doughnuts (status, payment methods) and NEW monthly occupancy chart. If Chart.js cannot load, the original offline SVG charts are used automatically.
- app.py: /analytics now also returns chart['occupancy'] (monthly %).
- Not changed: database engine (still SQLite), routes, login/logout, permissions.
- Tests: python tests/run_checks.py -> 109/109.

## v7.1
- Removed the KPI stat cards from Analytics and the summary cards from Reports.
- Contact pop-up and room page now show example phone (0917 123 4567) and Facebook page until the owner sets real ones in Profile -> Resort information.
- Real light-mode theme (ivory/sage, forest-green text, gold accents) and logo glow that works on both light and dark.
- Guest hero logo removed; guest nav uses the same deep-forest glass in light and dark mode.
- Removed the top-bar logout icon (Log out stays in the sidebar and profile menu); guest nav links now high-contrast in both modes.
- Light mode: lagoon-blue accent (sky gradient backdrop, blue hairlines/eyebrows/tables/inputs, blue-green nav) alongside gold + forest green.
- v7.5: single Log out (sidebar), contact pop-up without lines, no card tilt, room photos fully visible, leftover dark panels fixed in light mode, more blue + banner page headers + entrance animation, clearer 'Charge the rate' options.

## v8 (polish)
- Light mode: booked calendar days no longer dark grey (theme token `--cal-base`); dropdowns have readable text and a visible arrow; sidebar/topbar/guest nav no longer gold-tan.
- Sidebar toggle is icon-only with a tooltip (Hide/Show sidebar).
- "Choose File" buttons are themed (gold) in Rooms & Cottages and Profile.
- Guest menu on mobile: logo + theme button on top, links in one row below; no horizontal overflow.
- Reservations table: Actions column is no longer cut off.
- New `static/polish.css` (loaded last). Test 7 updated for the icon-only toggle. Tests: 109/109.

## v9 (UI refine + notifications)
- Guest site: **Staff Login link removed** from the navigation. Staff/Owner open `/login` directly, press **Alt+Shift+L**, or tap the © in the footer 5 times. The login page is `noindex`.
- Notification bell rebuilt: clean badge (was clipped after every click because the ripple effect set `overflow:hidden`; `fx.js` now skips the bell), solid readable panel with category icons, "x min ago" times, unread dot, **Mark all read** and "View all". The badge refreshes itself every 45 s (`static/notify.js`, `/notifications/summary`).
- Notifications page: filter tabs (All / Unread / Bookings / Payments / Maintenance / Arrivals) with counts, grouped by Today / Yesterday / Earlier, per-item Open / Read buttons, friendly empty state. Newest first.
- New `static/refine.css` (loaded last): Playfair Display headings + Inter body fonts, single gold accent in dark mode, calmer buttons/inputs/tables/top bar, guest calendar legend colours now match the cells (Booked vs Some booked), guest nav bar colour fix.
- Tests: `python tests/run_checks.py` -> 109/109.

## Email booking notifications
- .env loading added (KEY=VALUE, existing env vars win); .env.example + .gitignore added.
- New email section in app.py: mail_config()/mail_configured()/send_email()/send_booking_emails().
- On every guest booking (/book success): guest gets a confirmation email (reference, accommodation, dates, guests, estimated total, tracking instructions, resort contact); Owner + Staff with can_bookings get a new-booking alert.
- Emails never block a booking; SMTP errors are logged, bookings still succeed. Placeholder .env = emails silently skipped.
- tools/test_email.py sends a test message from the same .env settings.
- Tests: python tests/run_checks.py -> 109/109.

## Real resort contact + Activity Logs restored
- Activity Logs is back in the Owner sidebar; the focused `/activity` view still works alongside the Booking History hub.
- Real guest-facing contact details: `lazaroprivresort@gmail.com`, 09228141255, https://www.facebook.com/share/1Ci8Sp4JdK/ (also saved in the resort record; still overridable in Profile -> Resort information).
- Automatic emails now always include the resort Gmail: new bookings, booking status updates, exported reports and maintenance reports/updates.
