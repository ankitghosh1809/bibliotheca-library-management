# 📚 Bibliotheca — Library Management System

A library system for a college or institution: member accounts, barcoded book copies, issue and return at a desk, reservations, fines and payments. Python (Flask + SQLAlchemy) on the back, plain HTML, CSS and JavaScript on the front, no build step.

**Live demo:** <https://bibliotheca-library-management.vercel.app>

---

## What it does

| Who | Can do |
|-----|--------|
| Visitor | Search the catalogue and see what is on the shelf |
| Member | See loans, due dates, charges and receipts; renew; reserve books that are out |
| Librarian | Issue and return with a barcode scanner; undo a return scanned by mistake; change a due date; add members and books (one at a time or CSV, with ISBN lookup); take payments; reports and CSV exports |
| Admin | All of that, plus staff accounts, waiving charges, voiding receipts, closed days (holidays), sending reminders and the activity log |

Email reminders (due soon, overdue, reserved book ready) are optional.

---

## Run it on your computer

Needs Python 3.11 or newer.

```bash
git clone https://github.com/ankitghosh1809/bibliotheca-library-management.git
cd bibliotheca-library-management
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env              # Windows: copy .env.example .env
```

Open `.env` and set `ADMIN_PASSWORD` (add `SEED_SAMPLE_BOOKS=1` if you want 8 sample books), then:

```bash
python app.py
```

Visit <http://localhost:5000> and sign in as `admin`. You will be asked to choose a new password. Data is kept in `instance/library.db`.

---

## Put it online (Vercel)

A hosted app has no permanent disk, so it needs a PostgreSQL database. Neon and Supabase both work.

1. Create the database and copy its **pooled** connection string.
2. In Vercel, open **Project → Settings → Environment Variables** and add:

   | Name | Value |
   |------|-------|
   | `DATABASE_URL` | the connection string |
   | `SECRET_KEY` | output of `python -c "import secrets; print(secrets.token_hex(32))"` |
   | `ADMIN_USERNAME` | for example `admin` |
   | `ADMIN_PASSWORD` | a temporary password, 8 characters or more |

3. Deploy. The tables are created on the first start, and brought up to date whenever a newer version starts (see [Updating the database](#updating-the-database)).

Until `DATABASE_URL` and `SECRET_KEY` are set, the site only says *Not set up yet*.

**Email reminders:** add `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` and a random `CRON_SECRET`. `vercel.json` runs the daily job at 03:30 UTC (09:00 IST).

**Other hosts:** run it with any WSGI server (for example `gunicorn app:app`), set the same variables plus `SESSION_COOKIE_SECURE=1`, and call `/api/cron/daily` once a day with the header `Authorization: Bearer <CRON_SECRET>`.

---

## Setting up your library

1. Sign in as the admin and add librarian accounts under **Staff**.
2. **Books → Import CSV**, one row per physical copy: `barcode,title,author,genre,price,isbn`. There is a template button. You can also add books one at a time: scan the ISBN and the title and author are filled in from Open Library.
3. Label each copy with its barcode. A USB scanner that behaves like a keyboard and sends Enter needs no setup.
4. **Members → Import CSV**: `member_id,name,email`, up to 200 rows at a time. Download the temporary passwords and hand them out. Each one must be changed at first sign-in.
5. If the library has a weekly day off, set `CLOSED_WEEKDAYS` (for example `sun`). Add holidays as they come up under **Closed days** (see below).

**Moving data from the first version** (only into an empty catalogue):

```bash
flask --app app import-legacy data/books.json data/transactions.json
```

Old charges are recorded as paid. Give imported members a password with **Reset password** on their page.

**Locked out of the admin account?** Create another one: `flask --app app create-admin rescue`.

---

## Lending rules

| Rule | Default | Setting |
|------|---------|---------|
| Loan period | 14 days | `LOAN_DAYS` |
| Books at once | 3 | `MAX_LOANS` |
| Renewals | 2, unless someone is waiting | `MAX_RENEWALS` |
| Late return | ₹5 a day, never more than the book's price | `FINE_PER_DAY` |
| Damaged book | late fine + ₹150 | `DAMAGE_FEE` |
| Lost book | 2 × price | `LOST_MULTIPLIER` |
| Reserved copy | kept for 3 days (to the next open day if that is a closed one) | `HOLD_DAYS` |
| Weekly day off | none | `CLOSED_WEEKDAYS` |
| Undoing a return | librarians for 24 hours, administrators any time | `UNDO_HOURS` |

A member cannot borrow while they have an overdue book or an unpaid charge. Unpaid charges also block renewals and reservations.

### Closed days

The library can have a weekly day off (`CLOSED_WEEKDAYS`, for example `sun` or `saturday,sunday`) and holidays. An administrator adds holidays under **Closed days**: one day or a range, with a reason, up to two years ahead (and as far back as 30 days, to fix a late entry). Librarians can see the list.

- A book that would fall due on a closed day is due on the next open day. So is the pick-up deadline of a reserved copy.
- Fines count only the days the library is open, and a book is overdue only once an open day has passed.
- Dates are worked out when they are shown, and the stored dates are never rewritten. Adding a holiday therefore also moves the dates of books that are already out, and reopening that day moves them back.

### Fixing mistakes

| Mistake | How to fix it | Who |
|---------|---------------|-----|
| Scanned the wrong book as returned | **Undo this return** on the desk right after, or **Undo return** under *Past loans* on the member's page | Librarians for `UNDO_HOURS` hours after the return, administrators any time |
| A payment entered by mistake | **Void** beside the receipt on the member's page, with a reason | Administrators |
| A due date that needs to change | **Change due date** beside the loan on the member's page, with a reason | Staff |

- **Undo a return.** The book goes back on loan to the same member, and any charges the return raised are cancelled. It is refused if the copy has been lent again since, if its status was changed afterwards (marked lost, for example), or if money was taken for the return: void that receipt first. If the copy had been set aside for the next person in the queue, that person goes back to waiting and keeps their place.
- **Void a receipt.** The receipt stays on record, marked VOID, and no longer counts in the money totals (**Reports** shows it separately as *voided*). The charges it covered are owed again.
- **Change a due date.** The new date must be between the day the book was issued and a year from today. A librarian can only move a loan that is not overdue, and not to a day in the past; an administrator can do both. A date on a closed day moves to the next open day.

Each of these, and every change to the closed days, is written to the activity log with who did it and the reason.

---

## Updating the database

The tables are managed with migrations (Alembic, through Flask-Migrate), kept in `migrations/`. You normally do nothing: when a newer version starts, it brings its database up to date by itself, once, even if several servers start at the same moment. A database made by the first release, before migrations existed, is recognised and updated without losing anything. **Take a backup before updating a library that holds real data.**

To do it yourself, set `AUTO_MIGRATE=0` and run this before starting the new version, using the same `DATABASE_URL` as the app:

```bash
flask --app app db upgrade
```

Also useful: `flask --app app db current` (which version the database is on) and `flask --app app db downgrade` (undo the newest step). After you change `library/models.py`, write the migration with `flask --app app db migrate -m "what changed"` and read it before you commit it. The tests fail if the models and the migrations disagree.

---

## Security and data

- Passwords are hashed. Five wrong tries lock an account for 15 minutes. Sessions last 8 hours.
- Every change needs a CSRF token. The page runs under a strict Content-Security-Policy and never inserts data as HTML.
- Names, IDs, emails and loans are visible only to staff and to the member concerned.
- Money is stored as whole paise, and simultaneous requests cannot issue one copy twice or collect one charge twice.
- CSV exports are protected against spreadsheet formula injection.
- **Back up your data:** turn on your database provider's backups and download the CSV files from **Reports** now and then.

---

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

This uses a temporary SQLite file. To run against PostgreSQL:

```bash
TEST_DATABASE_URL=postgresql://user:password@localhost:5432/throwaway pytest
```

> ⚠️ That **deletes everything** in the database's `public` schema. Never point it at real data.

---

## Project layout

```
app.py                  entry point
library/
  __init__.py           app setup, security headers, error replies
  config.py             settings from environment variables
  models.py             database tables
  schema.py             keeps the tables up to date, using migrations/
  auth.py               sign-in, sessions, CSRF, lockout
  services/             lending rules, closed days, imports, ISBN lookup, reminders
  routes/               the JSON API
migrations/             database migrations (Alembic)
templates/index.html    page shell
public/static/          style.css and the JavaScript modules
tests/                  pytest suite
data/                   sample books, and the first version's data
```

## API

All replies are JSON; errors look like `{"error": "..."}`. `GET /api/auth/session` returns a `csrf` value: send it as `X-CSRF-Token` on every `POST`, `PATCH` and `DELETE`.

| Who | Endpoints |
|-----|-----------|
| Anyone | `GET /api/books`, `/api/auth/*` |
| Member | `GET /api/me`, `POST /api/loans/<id>/renew`, `POST /api/holds`, `DELETE /api/holds/<id>`, `GET /api/closed-days` |
| Staff | `/api/issue`, `/api/loans`, `POST /api/loans/<id>/undo-return`, `PATCH /api/loans/<id>/due`, `/api/members`, `/api/books` (changes), `/api/copies/<id>`, `/api/isbn/<isbn>`, `/api/report`, `/api/export/<name>.csv` |
| Admin | `/api/staff`, `/api/charges/<id>/waive`, `POST /api/payments/<id>/void`, `POST /api/closed-days`, `DELETE /api/closed-days/<id>`, `/api/reminders`, `/api/audit` |

---

## License

MIT. See [LICENSE](LICENSE).
