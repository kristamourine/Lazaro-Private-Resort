# Deploy to Render + Mobile Optimization Guide
**Lazaro Private Resort — Flask + SQLite**

## Read this first (two things that change the plan)

1. **Render Free has no persistent disk.** Every redeploy *and* every 15-minute idle spin-down wipes the local filesystem — including `lazaro_resort.db` and `static/uploads/`. Free is fine for a demo/client preview; it is **not** safe for real bookings. The paid **$7/mo** plan is the first one that supports a disk.
2. **Render Free blocks outbound SMTP ports 25, 465 and 587.** Gmail SMTP will silently fail there. This project now supports **Resend over HTTPS (port 443)** so booking emails still work on the free plan. Free Resend = 100 emails/day, 3,000/month.

---

## What was already prepared in this repo

| File | Purpose |
|---|---|
| `render.yaml` | Render Blueprint: Python 3.11, free web service, Singapore region, health check, Resend env vars |
| `Procfile` | `gunicorn` start command bound to Render's `$PORT` |
| `requirements.txt` | Adds `gunicorn` (production WSGI server) |
| `runtime.txt` | Pins Python 3.11.9 |
| `app.py` | Adds `EMAIL_PROVIDER=resend` (HTTPS email), `/healthz` probe, 1-hour static cache |
| `tools/test_email.py` | Tests either SMTP or Resend |
| `.env.example` | Documents both email options |
| `static/mobile.css` + 5 templates | Touch targets, 16px inputs, safe areas, lighter effects on phones |
| `DEPLOY_RENDER.md` | This guide |

---

# PART 1 — Deploy on Render (Free plan, email included)

### Step 1 — Create the email sender (Resend)
1. Go to https://resend.com and sign up (free).
2. **API Keys → Create API Key** → name it `lazaro-render`, permission **Sending access**. Copy the key (`re_...`).
3. **Domains → Add Domain** → add the domain you want mail to come from (e.g. `yourdomain.com`). Resend shows DNS records (DKIM/SPF); add them in your DNS provider and wait for **Verified**.
   - No domain yet? You can test with `onboarding@resend.dev`, but Resend will only deliver to **your own account email**. Use a verified domain before giving the site to guests.
4. Decide the exact From value, e.g. `Lazaro Private Resort <bookings@yourdomain.com>`. It must use the verified domain.

### Step 2 — Get the code onto GitHub
The changes above were pushed to `origin` for you in this session. If you are deploying from your own fork/copy, push them yourself:

```bash
git add .
git commit -m "Render deployment and mobile optimizations"
git push origin HEAD
```

Do **not** commit `.env` (it holds secrets). Render's environment variables replace it.

### Step 3 — Deploy from the Blueprint
Fastest path — open this one-click link while logged into Render:

**https://render.com/deploy?repo=https://github.com/miguel-em17/lazaro-private-resort**

Or manually: Render Dashboard → **New → Blueprint** → connect the GitHub repo → pick the branch → Render reads `render.yaml` → **Apply**.

### Step 4 — Fill the two prompted values
The Blueprint asks for:

| Variable | Value |
|---|---|
| `RESEND_API_KEY` | the `re_...` key from Step 1 |
| `RESEND_FROM` | `Lazaro Private Resort <bookings@yourdomain.com>` (must be a sender/domain verified in Resend) |

Everything else is already set (`EMAIL_PROVIDER=resend`, generated `SECRET_KEY`, Singapore region, `/healthz`). Booking, status-update, report and maintenance emails are delivered to the resort inbox (**lazaroprivresort@gmail.com**) as well as active Owner/bookings Staff addresses.

### Step 5 — Wait for the first deploy
The build installs `Flask`, `Werkzeug` and `gunicorn`. First deploys typically take 2–5 minutes. Watch **Logs** if it fails.

### Step 6 — Verify it works
1. Open the `onrender.com` URL — guest home should load.
2. Visit `/healthz` — you should see `{"ok":true}`.
3. Open `/admin-access` — log in with the Owner account in your database (`owner@lazaro.local` / `Owner123!` on a fresh install). The database is no longer committed; change the password immediately in Account Settings.
4. Submit a **test booking** with your own email → you should receive the guest confirmation and the Owner alert. If not, check **Logs** for `Resend rejected email` (usually an unverified From domain).
5. Optional local check before deploying:

```bash
cp .env.example .env      # then set EMAIL_PROVIDER=resend, RESEND_API_KEY, RESEND_FROM
python tools/test_email.py you@example.com
```

### Free-plan limits you must explain to the client
- **Sleeps after 15 minutes idle**; next visit takes about 1 minute to wake (Render shows a loading screen). Mitigate with an external uptime monitor pinging `/healthz` every 5–10 minutes (see Part 2).
- **Data resets** on redeploy/spin-down: bookings, payments, uploaded photos, and DB changes are temporary.
- 750 free instance hours/month for the whole workspace; shared monthly bandwidth.
- Emails are limited by Resend's free quota (100/day).

---

# PART 2 — Optimize for mobile, step by step

## A. Server / Render-side (already applied)
1. **Region = Singapore** (`render.yaml`): closest Render region to the Philippines, so lower latency on mobile data. Region cannot be changed later — recreate the service if you need a different one.
2. **HTTPS email** via Resend: no blocking SMTP connection on a slow mobile network; API call returns fast.
3. **Static caching** (`SEND_FILE_MAX_AGE_DEFAULT=3600`): CSS/JS/images are cached for 1 hour. Filenames use an mtime cache-buster via `static_v()`, so edits still show up immediately.
4. **Gunicorn with 1 worker × 4 threads**: fits the 512 MB free instance and handles concurrent guest requests without running out of memory.
5. **`/healthz` endpoint**: tiny, database-free response for uptime monitors.

**Optional keep-awake (reduces the 1-minute cold start on phones):**
Create a free monitor at UptimeRobot / Better Uptime / Cronitor that GETs:

```
https://YOUR-SERVICE.onrender.com/healthz
```

every 5–10 minutes. This is an *external* service pinging Render; Render itself does not self-ping, so it stays within the platform's rules. It will not stop data loss on redeploy, and it uses some of your monthly bandwidth.

## B. Front-end changes (already applied)
`static/mobile.css` is loaded last in all five page layouts (`base.html`, `guest_base.html`, `login.html`, `error.html`, `receipt.html`):

- **No iOS input zoom**: all form fields are `font-size: 16px` on touch devices.
- **44px minimum tap targets** for buttons, icon buttons, selects, nav links and calendar days.
- **`-webkit-text-size-adjust: 100%`** prevents text resizing when the phone rotates.
- **Safe-area padding** respects the iPhone home indicator (`env(safe-area-inset-bottom)`).
- **Tables scroll horizontally** with momentum (`-webkit-overflow-scrolling: touch`) instead of squeezing columns.
- **Lighter effects on phones ≤640px**: jungle particles are hidden, aurora animation stops — less battery drain and jank.
- **Dialogs fit the viewport** using `100dvh`, so the Contact and confirmation pop-ups remain scrollable.
- **`<meta name="theme-color">`** styles the mobile browser toolbar to match the resort theme.

The existing responsive breakpoints in `style.css`, `lazaro.css`, `theme.css`, `jungle.css` and `enhancements.css` (960/820/720/680/640/560px) still handle the layouts.

## C. How to verify on a real phone (10-minute checklist)
1. **DevTools device mode** (fast first pass): Chrome/Edge → F12 → toggle device toolbar → choose iPhone 13 / Pixel 7 → reload. Check Home, Rooms, room detail, Booking form, Track Booking, and the admin login/dashboard.
2. **Throttling**: in DevTools Network tab set **Fast 3G**, reload, and confirm the page becomes usable in a few seconds. Note which image is largest.
3. **Lighthouse** (DevTools → Lighthouse → Mobile → Analyze): aim for Performance >80 and Accessibility >90. Fix the top 1–2 suggestions it lists.
4. **Real device**: open the `onrender.com` URL in Safari/Chrome on your phone.
   - Tap every calendar date and button — nothing should be smaller than a fingertip.
   - Focus an input — the page must not zoom.
   - Rotate to landscape — no horizontal page scroll.
   - Submit a test booking — check the email arrives on the phone.
5. **Cold start test**: leave the site untouched for 20 minutes, then open it on mobile and time the wake-up. If it is too slow, use the uptime monitor above or upgrade the plan.

## D. Extra wins you can do later (not yet applied)
- Convert `static/*.jpg` (hero, background, intro) and `static/uploads/*` to **WebP** and resize to ~1600px wide; photos are the biggest mobile payload.
- Add `loading="lazy"` to below-the-fold `<img>` tags in `guest_home.html` and `guest_rooms.html`.
- Keep opening animation off for returning visitors (already session-based) and for `prefers-reduced-motion` (already handled).
- Combine the nine CSS files into one minified bundle if Lighthouse still flags render-blocking CSS.
- Replace Google Fonts with system fonts if the first paint is slow on mobile data.

---

# PART 3 — When you are ready for real bookings (Paid, $7/mo)

1. Render Dashboard → your service → **Settings → Upgrade plan → 0.5c-512mb ($7/mo)**.
2. **Disk → Add disk**: name `lazaro-data`, mount path `/opt/render/project/src/data`, size 1 GB.
3. **Environment → add**:
   ```
   LAZARO_DB=/opt/render/project/src/data/lazaro_resort.db
   ```
   `app.py` already reads `LAZARO_DB`. On first start it creates/upgrades the schema automatically.
4. **Uploaded photos**: `app.py` writes to `static/uploads/`. Either add a second disk mounted at `/opt/render/project/src/static/uploads`, or change `UPLOAD_DIR` in `app.py` to a subdirectory of the data disk.
5. **Copy your current database up** (one-time) via a paid service's shell/one-off job, or let the app start from the committed DB and re-enter settings through the dashboard. Always back up first — `Account Settings → Create backup now`.
6. Now Gmail SMTP works again if you prefer it: set `EMAIL_PROVIDER=smtp` with the Gmail App Password values. Keep Resend if you already like it.
7. Add a custom domain and managed TLS in Render → **Settings → Custom Domain**.

---

# Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Site shows Render loading page for ~1 min | Free service slept | Normal; add the `/healthz` uptime monitor |
| Booking succeeds but no email | SMTP on free plan, or bad From domain | Use `EMAIL_PROVIDER=resend`; verify the domain; check Logs |
| `403 ... only send testing emails to your own email` | From is `onboarding@resend.dev` | Verify a domain and use an address on it |
| `429 daily_quota_exceeded` | Resend free quota used up | Wait until midnight UTC or upgrade Resend |
| Data disappears after a few minutes | Free ephemeral filesystem | Expected; upgrade + persistent disk (Part 3) |
| `502` right after deploy | Build finished but app failed to bind | Confirm Start Command uses `--bind 0.0.0.0:$PORT` |
| Forms reject submit with "session form expired" | CSRF token lost when the free service sleeps | Refresh the page and resubmit |
| Phone layout cramped | 16px font / 44px rules not loaded | Hard-refresh (static cache 1h) and confirm `mobile.css` in Network tab |
