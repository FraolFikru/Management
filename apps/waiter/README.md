# SEER · Waiter

Phone-first table service for floor staff. Waiters take orders at the table and send them to the kitchen;
the cashier takes the final payment.

**Used by:** waiters, cashiers (Bill filter), managers and admins. **Talks to:** `/floor`, `/auth` and the
live-update socket `/ws?topics=floor`.

## Run

```bash
cp .env.example .env      # VITE_API_URL=https://eirsha-api.onrender.com
npm install
npm run dev
```

The Waiter app has no offline demo: it always needs `VITE_API_URL`.

## Screens

| Screen | What it is for |
|---|---|
| Sign in | Staff code + PIN (floor roles), or username + password |
| Floor (home) | Every table: status, guests, time open, total, waiter. Filters: My tables · All · Free · Bill. Search by table or order number |
| Check → Menu | Categories, search, fasting filter, course picker; tap a dish to add it |
| Check → Check | Items grouped: New · Sending · Ready to serve · Held · In kitchen · Served · Voided, with totals |
| Sheets | Guests, item options (quantity, course, options, kitchen note), send choices, void reason, transfer, move table, table note, payment, manage tables, profile |

## Who does what

- **Waiter** owns the table: opens it, orders, sends courses, marks served, asks for the bill. May take
  Telebirr / CBE Birr at the table, never cash.
- **Cashier** (sales staff) opens the **Bill** filter and takes the payment, cash included, but cannot change the order.
- **Manager / Admin** sees every table, can act on any of them, and sets up and renames tables.

## Table and item states (worked out by the backend)

Table, most urgent first: `BILL` → `READY` (food waiting) → `IN_KITCHEN` → `SERVED` → `SEATED` → `FREE`.
Item: `HELD` (on the check, not fired) → `SENT` → `PREPARING` → `READY` → `SERVED`, or `VOIDED`.

## Poor network

Dishes are picked on the phone first, so taking an order never waits. Every write goes through a queue kept
on the phone and is retried with the same idempotency key until the server answers; the menu and the last
floor are cached. The floor updates live over the WebSocket, with polling underneath.

## API (all under `/floor`, see `api/eirsha_api/routes/floor.py`)

`GET /floor` · `GET /floor/menu` · `POST /floor/tables/{id}/open` · `GET /floor/orders/{id}` ·
`POST /floor/orders/{id}/items|fire|served|bill|transfer|payments|close` · `PUT /floor/orders/{id}` ·
`POST /floor/lines/{id}/remove` · `POST /floor/tables` · `PUT /floor/tables/{id}` · `POST /auth/staff-pin`

## Install on a phone

The app is an installable web app (PWA). In Chrome on Android, choose **Install on this phone** on the
sign-in screen (or Chrome menu → Install app). On iPhone, open it in Safari, tap Share, then **Add to Home
Screen**. It opens full screen and starts without a signal; orders taken offline are sent when the
connection returns. It needs HTTPS (Vercel provides it).

## Android build

`.github/workflows/android-apps.yml` packages the app with Capacitor and builds an APK whenever `apps/waiter`
changes on `main` (or by hand from the Actions tab, where the server address can be changed). The APK is
published as the **waiter-android** release (`SEER-Waiter.apk`). It carries its own screens and talks to
the SEER server directly. Each build is signed with a fresh key, so remove the old app before installing a
newer one; a Play Store release needs a permanent signing key.

## Structure

```
src/
  main.ts      sign-in, rendering, inputs and taps
  store.ts     floor, orders, drafts and the offline write queue
  ui.ts        screens and sheets
  api.ts       /floor and /auth calls
  types.ts     tables, orders, menu, drafts
  i18n.ts      English / Amharic / Afaan Oromoo text
  install.ts   "Install on this phone"
  help.ts, refresh.ts, support.ts, wake.ts, style.css
```
