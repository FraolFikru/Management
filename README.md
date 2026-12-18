# SEER

Restaurant operations software for multi-branch restaurants in Ethiopia: nine apps that work on one shared
database and API. It covers the till, table service, the kitchen, stock buying, branch approvals, finance,
HR and payroll, system administration and an owner's view of the whole business. Every app runs in
English, Amharic and Afaan Oromoo.

```
              ┌──────────── Service ────────────┐   ┌──── Stock ────┐   ┌── Money & people ──┐   ┌──── Control ────┐
  frontends   Cashier    Waiter    Kitchen (KDS)      Purchases          Finance    HR            Manager  Admin  Owner
                 │          │           │                │                  │        │               │       │      │
                 └──────────┴───────────┴────────────────┴──── HTTPS + WebSocket ────┴───────────────┴───────┴──────┘
                                                              │
  backend                                      FastAPI  (api/eirsha_api)
                                                              │
  database                                     PostgreSQL (Neon)  ·  SQLite for local work and tests
```

## The apps

| App | Folder | For | What it does |
|---|---|---|---|
| Cashier | `apps/cashier` | Cashiers | Takes orders and payments (Cash, Telebirr, CBE Birr), sends them to the kitchen, pays table bills |
| Waiter | `apps/waiter` | Waiters | Phone-first table service: open tables, order by course, send to the kitchen, ask for the bill; works offline |
| Kitchen (KDS) | `apps/kds` | Kitchen staff | Live tickets by station: Start → Ready → Picked up; records the ingredients actually used |
| Purchases | `apps/sales` | Purchasing team | Records purchases, sends stock out, reports waste, logs expenses; answers managers' restock requests |
| Branch Manager | `apps/manager` | Branch managers | Today's sales, approves dispatches, purchases and waste; stock levels and restock requests |
| Finance | `apps/finance` | Accountants | P&L, supplier bills with withholding, VAT returns, cash and reconciliation |
| HR & Staff | `apps/hr` | HR, managers | Staff, shift planner, attendance, payroll (PAYE, pension, overtime), performance |
| System Admin | `apps/admin` | System Admins | Store and tax settings, branches and prices, users and permissions, receipts, activity log |
| Owner | `apps/owner` | Owner | Balances, revenue and costs, budgets, goals, reports; creates the System Admins |

Each app has its own README with its pages and structure. Every app is live on the backend; each one also
has a built-in demo mode, used when no backend address is set, except the Waiter, which always needs the
server.

The apps are also packaged as one **Windows program** (`desktop/`, one sign-in for all apps) and as
**Android apps** for the Waiter and Owner, both built by GitHub Actions (`.github/workflows/`).

## How the pieces connect

- **Orders.** Cashier and Waiter create orders → the kitchen screen gets them over WebSocket → paid orders
  feed the day's sales, the Manager dashboard, Finance and the Owner app.
- **Stock.** Sales use up stock through recipes (the kitchen confirms actual amounts) → a branch manager
  sends a restock request → Purchases buys it → the manager approves the purchase and stock goes up.
  Dispatches and waste lower stock after a manager's approval.
- **Money.** Purchases become supplier bills in Finance; paying a bill applies withholding; expenses, payroll
  and sales flow into the P&L and VAT returns.
- **People.** HR attendance drives payroll; paying an approved payroll moves the money and opens the PAYE and
  pension filings in Finance.

The full flow list is at the top of `api/eirsha_api/services.py`, and the design in
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Who can do what

Access runs in one chain: the **Owner** creates the **System Admins** (Owner app → System Admins), and the
System Admins create everyone else (Admin app → Users & roles). Adding another Owner needs a second Owner's
approval. The server enforces every permission on each request; the apps only hide what the server would
refuse. Branch roles (managers, cashiers, waiters, kitchen) see their own branch only.

## Repository layout

```
apps/                     the nine frontends (Vite + strict TypeScript, no UI framework)
  shared/                 master copies of refresh.ts and support.ts, copied into each app
api/eirsha_api/           the backend (FastAPI)
  main.py                 app setup, startup steps, CORS
  services.py             the cross-module flows (orders → kitchen → finance, stock, payroll …)
  routes/                 one router per area: pos, floor, kds, sales, manager, finance, hr, admin, owner, auth
  auth.py                 sign-in, sessions, permission checks
  migrate.py              schema additions since the first release (safe to repeat)
  realtime.py             WebSocket live updates (outbox relay)
db/
  postgres/               001_schema.sql (source of truth) · 002_views.sql (read models)
  sqlite/                 SQLite build, generated from the PostgreSQL files
  seed/                   010_reference.sql (every install) · 020_demo.sql (demo history only)
  tools/                  pg_to_sqlite.py, sqlite_load.py
seed/                     rebuilds the seed SQL from the frontends' demo data
tests/                    test_flows.py (end-to-end flows) · pg_checks.sql (PostgreSQL triggers, RLS)
desktop/                  the Windows program (Electron shell around the nine apps)
docs/ARCHITECTURE.md      schema by module, flows, API surface, auth model, design decisions
render.yaml               Render blueprint for the API
```

## Run it locally

Requirements: Python 3.10+, Node 22+.

```bash
# 1. Database (SQLite, no server needed)
make sqlite-load                       # → eirsha.db with schema, views, reference and demo data

# 2. API
pip install -r api/requirements.txt
EIRSHA_SQLITE=eirsha.db EIRSHA_JWT_SECRET=$(openssl rand -hex 32) \
  uvicorn eirsha_api.main:app --app-dir api --reload
# → http://localhost:8000/docs

# 3. An app, pointed at the local API
cd apps/cashier
npm install
VITE_API_URL=http://localhost:8000 npm run dev
```

With the demo data, any seeded username (for example `hanna.t`, branch manager, or `selam.g`, owner)
signs in with the password `eirsha-demo`; terminal PINs are `1111`/`2222`/`3333` for the three main sales
accounts and `1234` for everyone else. These exist only in `020_demo.sql`, which must never be loaded on a
real installation.

PostgreSQL instead of SQLite:

```bash
createdb eirsha
make pg-load PG=postgresql:///eirsha
EIRSHA_DATABASE_URL=postgresql:///eirsha uvicorn eirsha_api.main:app --app-dir api
```

## Tests

```bash
make test                              # end-to-end flow tests on SQLite
make test-pg PG=postgresql:///eirsha   # the same on PostgreSQL, plus trigger / RLS / NOTIFY checks
```

The flow tests cover, among others: POS → kitchen → Z-report, purchase review and bill payment with
withholding, waste and dispatch, HR attendance → payroll → finance, restock requests, branch stock choice,
sign-in rules (no master password, PIN lockout), concurrent payments and stock updates, and the HR branch
limits for managers.

## Deployment

| Part | Where | Notes |
|---|---|---|
| API | Render (`render.yaml`, Frankfurt) | Start: `uvicorn eirsha_api.main:app --app-dir api`; health check `/health` |
| Database | Neon PostgreSQL | Connection string in `EIRSHA_DATABASE_URL` |
| Apps | Vercel, one project per app (root directory `apps/<app>`) | `VITE_API_URL` is read at build time, so redeploy after changing it |
| Windows / Android | GitHub releases | Built by `.github/workflows/windows-app.yml` and `android-apps.yml` |

On first start against an empty database, the API creates the schema and loads the reference data (and the
demo data only when `EIRSHA_LOAD_DEMO=true`); later starts apply `migrate.py` and leave the data alone.

### API settings

| Variable | Purpose |
|---|---|
| `EIRSHA_DATABASE_URL` | PostgreSQL connection string (Neon) |
| `EIRSHA_SQLITE` | Path to a SQLite file instead, for local work |
| `EIRSHA_JWT_SECRET` | Signs sign-in tokens (Render generates it) |
| `EIRSHA_LOAD_DEMO` | `true` loads the demo history and demo logins, on an empty database only |
| `EIRSHA_CORS`, `EIRSHA_CORS_REGEX` | Which app addresses may call the API |
| `EIRSHA_ERASE_DEMO_KEEP` | One-time "start from scratch": erase demo data, keep this one username |

### App settings

| App | Variables |
|---|---|
| All except the Kitchen | `VITE_API_URL` |
| Kitchen | `VITE_KDS_API_URL`, `VITE_KDS_WS_URL` (`VITE_BRANCH_ID` before sign-in / demo only) |

## A note on names

The project started as *Eirsha Ops*. The product is now SEER, but the backend package (`eirsha_api`), the
`EIRSHA_*` settings, the Render service (`eirsha-api`) and the demo password keep the old name, because
renaming them would break the running deployment. Likewise the Purchases app still lives in `apps/sales`.

## Rebuilding the seed from the frontends

```bash
make seed        # runs each app's own catalogue / seed code → seed/data/*.json → db/seed/*.sql
```

`db/seed/IMPORT_REPORT.md` lists where the original demo modules disagreed and how each conflict was resolved.
