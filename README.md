# UniLift

> **Your community. Your people. Your ride.**

**Live App:** https://unilift-pk.vercel.app

UniLift is a community ride-sharing platform built with **FastAPI**, **SQLite / Turso (libSQL)**, and a responsive **vanilla JavaScript** frontend. It supports one-off Instant rides, route-stop segment pricing, and timetable-matched recurring Permanent carpools for FAST-NUCES students alongside general community commuters.

---

## Tech Stack

- **Backend:** Python 3.10+, FastAPI, Uvicorn, Argon2id (`argon2-cffi`)
- **Database:** Local SQLite (`unilift.db`) for development; **Turso (libSQL)** via [`turso_db.py`](turso_db.py) for serverless production
- **Frontend:** Vanilla JavaScript (`static/js/app.js`), custom responsive CSS (`static/css/style.css`), SVG/PNG/ICO brand icons
- **Email Notifications:** SMTP (`emailer.py`) with HTML + plain-text fallback and signed one-click approve/decline confirmation tokens
- **Deployment:** Vercel Serverless Python (`vercel.json`) + Turso (`aws-ap-south-1` / `bom1`)

---

## Features

- **Account Modes:** Verified FAST student registration/upgrade (via Fall 2026 roll-number timetable lookup) and Quick/Guest community accounts for other universities and commuters
- **Instant & Permanent Rides:** Offer or request one-time trips or recurring weekly carpools
- **Route Stops & Segment Fares:** Add intermediate stops with per-stop pricing, pickup/drop-off order validation, and locked route protection once requests exist
- **Smart Search & Filters:** Fuzzy location matching with strict date, exact 24-hour departure time, and ride-type filters
- **Timetable Matching:** Compatibility scoring based on shared days and class start/end windows, plus full weekly schedule review before accepting permanent requests
- **Privacy & Security:** Argon2id password hashing (with automatic PBKDF2 upgrade on login), expiring server-side sessions, `HttpOnly` cookies, CSRF protection, strict CSP/HSTS headers, and phone numbers revealed only to confirmed ride/partner connections
- **Notifications:** Live unread badge & foreground alerts (5-second visible-tab polling) plus optional email alerts with signed action links

---

## Project Structure

```text
UniLift/
├── app.py                  # FastAPI application, auth, rides, matching, migrations
├── turso_db.py             # sqlite3-compatible Turso HTTP v2 pipeline adapter
├── emailer.py              # Async/serverless SMTP email formatter and sender
├── vercel.json             # Vercel serverless config (bom1 region + asset bundling)
├── requirements.txt        # Production Python dependencies
├── .env.example            # Environment variable template
├── data/
│   └── fast_student_timetables.json
└── static/
    ├── index.html
    ├── css/style.css
    ├── js/app.js
    └── favicon.* / apple-touch-icon.png
```

---

## Run Locally

1. **Clone and create a virtual environment:**
   ```bash
   git clone https://github.com/tasawarmemon08-cell/unilift.git
   cd unilift
   python -m venv .venv
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1
   # macOS / Linux:
   # source .venv/bin/activate
   ```

2. **Install dependencies:**
   ```bash
   python -m pip install -r requirements.txt
   ```

3. **Configure environment (optional for local dev):**
   Copy `.env.example` to `.env` if you want SMTP email notifications or Turso locally:
   ```bash
   cp .env.example .env
   ```

4. **Start the server:**
   ```bash
   python app.py
   ```
   Open `http://127.0.0.1:8000`. Without `TURSO_DATABASE_URL`, the app automatically initializes and uses a local `unilift.db` SQLite file.

---

## Environment Variables (Production)

When `UNILIFT_ENV=production`, `app.py` refuses to start unless HTTPS origins and `EMAIL_ACTION_SECRET` are configured:

| Variable | Description |
| --- | --- |
| `UNILIFT_ENV` | `development` or `production` |
| `APP_BASE_URL` | Exact HTTPS site origin (e.g. `https://unilift-pk.vercel.app`) |
| `CORS_ORIGINS` | Comma-separated allowed HTTPS origins |
| `EMAIL_ACTION_SECRET` | 32+ byte secret (`python -c "import secrets; print(secrets.token_urlsafe(32))"`) |
| `TURSO_DATABASE_URL` | Turso database URL (`libsql://...turso.io`) for serverless deployments |
| `TURSO_AUTH_TOKEN` | Turso read/write auth token |
| `SMTP_USER` / `SMTP_PASS` | SMTP username and app password (optional; email is skipped if unset) |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_TIMEOUT` | Defaults to `smtp.gmail.com`, `587`, `20` |

---

## Deploying to Vercel + Turso

1. Create a free database on [Turso](https://turso.tech) (e.g. in `aws-ap-south-1` / Mumbai to match `bom1` in `vercel.json`) and copy the database URL and auth token.
2. Connect the GitHub repository to Vercel (or run `vercel deploy --prod`).
3. Add the production environment variables above in **Vercel Project Settings → Environment Variables**.

---

## License

Released under the [MIT License](LICENSE).
