# SEER · Branch Manager

The branch manager's dashboard: today's sales, approvals waiting for a decision, stock levels and the
branch's own costs.

**Used by:** branch managers. **Talks to:** `/manager`, `/waste`, `/expenses`, `/restock`.

## Run

```bash
npm install
npm run dev      # http://localhost:5173
npm run build    # type-check, then build to dist/
```

Set `VITE_API_URL` (see `.env.example`) to use the SEER backend: sign-in with a real account, and every
change is saved on the server. Leave it empty to run the built-in demo, where nothing is saved.

## Pages

| Page | What the manager does |
|---|---|
| **Overview** | Today's sales, pending dispatches and spoilage; a banner when dispatches are waiting; stock status with **Stock used here**, **Restock minimums** and **Send restock request**; payment reconciliation (Cash, Telebirr, CBE Birr) by shift; COGS today; latest activity. |
| **Sales** | Itemised sales (item, category, units, price, revenue): sortable, filter by category, search; reconciliation by payment channel. |
| **Dispatch** | Pending requests oldest first with stock impact (before → after, reorder point). **Approve** lowers stock at once (blocked if stock is short); **Reject** asks for a reason. Decision history on the same page. |
| **COGS purchases** | Purchases in the five COGS groups: approve or flag with a reason. |
| **Waste & shrinkage** | Approve or reject waste reports, or log waste directly. |
| **Branch expenses** | Quick form for petty-cash runs and other costs. |
| **Audit trail** | Every approval, rejection, review, waste log, expense and undo, with staff ID and time. |

## Stock rules

- An item is low when **on hand ≤ reorder point** (`isLowStock` in `store.ts`). Levels: out of stock (0),
  critical (≤ half the reorder point), low (≤ reorder point); the suggested order brings it back to 2× the
  reorder point.
- Each branch chooses the stock items it uses (**Stock used here**) and gets low-stock alerts only for those.
- A restock request goes to the Purchases app and closes itself when the purchase is logged.

Every decision is stamped with the manager's staff ID and can be undone right after.

## Structure

```
src/
  main.ts       entry, routing, delegated events
  store.ts      state, totals, low-stock rules and every write (stamped and audited)
  api.ts        backend calls
  catalog.ts    menu, stock catalogue, destinations, reasons, payment methods
  types.ts, seed.ts (demo data)
  ui/           shell, shared widgets, combobox, toast
  views/        overview, sales, dispatch, cogs, waste, expenses, restock, audit, modals
  i18n.ts, locales.ts, style.css
```

`refresh.ts` (auto-update) and `support.ts` (Help & support page) are copies of the master files in
`apps/shared/`; change the master and copy it into each app. `wake.ts` waits for a sleeping server.
