# SEER · Kitchen Display (KDS)

The kitchen screen. It shows live order tickets from the Cashier and Waiter apps, lets cooks move them
through **Pending → Preparing → Ready → Picked up**, and colours each ticket by how long it has waited.

**Used by:** kitchen staff. **Talks to:** `/kds/tickets` (REST) and `/ws` (WebSocket).

## Run

```bash
npm install
npm run dev        # demo feed: a realistic board plus a new order every 30–70 s
npm run build      # type-check, then build to dist/
```

To go live, copy `.env.example` to `.env.local` and set `VITE_KDS_WS_URL` and `VITE_KDS_API_URL`, then sign
in with a kitchen account; the branch comes from that account (`VITE_BRANCH_ID` is only used before
sign-in and in demo mode). With no URL set, the built-in demo feed runs.

## How the kitchen uses it

| Action | What happens |
|---|---|
| **Start** | Pending → Preparing. Tapping the first dish on a new ticket also starts it. |
| **Tap a dish** | Marks that dish done. The progress bar fills; "Mark ready" pulses when everything is done. |
| **Mark ready** | Preparing → Ready. All dishes are ticked and the timer freezes at the prep time. |
| **Picked up** | The ticket leaves the board. **Recall** in the top bar brings back the last 10. |
| **Back** | Moves a ticket one step back. Every change also gets an **Undo** toast. |

The kitchen also confirms the ingredients actually used per dish (recipe amounts pre-filled), so stock
follows real usage.

**Timers** count from when the order was placed: green under 10 min, yellow 10–20 min, red and flashing
from 20 min (`URGENCY_MINUTES` in `src/catalog.ts`). With *reduce motion* on, late tickets get a thick red
border instead of flashing.

**Stations.** Grill, Hot Kitchen, Salad or Bar shows only that station's dishes. In a station view a ticket
can't be marked ready while another station still has dishes open. "All stations" is the expo view.

**New orders** chime (generated in code), flash the top bar and get a NEW badge for 12 s. Browsers only
allow sound after a tap, so a banner asks for one tap at the start of the shift. The screen is kept awake
(Wake Lock) while the board is open.

## Backend contract

Defined in `src/types.ts` (`FeedEvent`, `FeedCommand`) and implemented in `src/feed/live.ts`.

**Server → KDS** over WebSocket, JSON messages:

```jsonc
{ "type": "snapshot", "tickets": [KitchenTicket, ...] }  // on every (re)connect
{ "type": "upsert",   "ticket": KitchenTicket }           // new or changed ticket
{ "type": "remove",   "ticketId": "tk-145" }               // picked up or voided elsewhere
```

**KDS → Server** over REST, each call with an `Idempotency-Key` and `X-Branch-Id` header:

```
POST /kds/tickets/:id/status   { "status": "PREPARING", "at": "<iso>", "by": "<operator>" }
POST /kds/tickets/:id/item     { "itemId": "ln-3", "isCompleted": true, "at": "...", "by": "..." }
POST /kds/tickets/:id/bump     { "at": "...", "by": "..." }
POST /kds/tickets/:id/recall   { "at": "...", "by": "..." }
```

After accepting a command the server broadcasts the result as an `upsert` (or `remove`) to every screen in
the branch, so all kitchen screens stay in step.

**Built in:**
- **Optimistic updates.** The screen changes at once; if the server refuses, the change is rolled back and a toast says why.
- **Retries.** Network and 5xx errors retry 3 times with backoff; 4xx errors fail at once.
- **Reconnects.** The WebSocket reconnects with jittered backoff (up to 30 s) and immediately when the device comes back online.
- **Validation.** Incoming tickets are checked at runtime; a malformed ticket is dropped and logged.
- **Elapsed time** is always computed from `createdAt`, so keep device clocks synced (NTP).

## Structure

```
src/
  main.ts       rendering, per-second timer updates, tap handling, alerts
  store.ts      board state, filters, optimistic actions, derived values
  auth.ts       kitchen sign-in
  feed/         demo feed, live WebSocket + REST feed, runtime validation
  ui/           board and header, ticket card, ingredients sheet, toasts
  catalog.ts    stations, demo dishes, timing rules
  types.ts      ticket types and the feed contract
  sound.ts      Web Audio chime
  i18n.ts, locales.ts, format.ts, help.ts, style.css
```

Fonts load from Google Fonts. For kitchens with unreliable internet, self-host Noto Sans Ethiopic so
Amharic always renders.
