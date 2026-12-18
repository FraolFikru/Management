# SEER · Purchases

Stock buying for a branch: record purchases, send stock to other branches or the kitchen, report waste and
log other expenses. It only buys; sales are handled by the Cashier and Waiter apps.

**Used by:** the purchasing team (inventory clerks) and managers. **Talks to:** `/purchases`, `/dispatch`,
`/restock`, `/waste`, `/expenses`, `/inventory`.

(The folder is still called `apps/sales`; the app was renamed to Purchases.)

## Run

```bash
npm install
npm run dev      # http://localhost:5173
npm run build    # type-check, then build to dist/
```

Set `VITE_API_URL` (see `.env.example`) to use the SEER backend: sign-in with a real account, and every
change is saved on the server. Leave it empty to run the built-in demo, where nothing is saved.

## Pages

- **Purchases**: stock items in five COGS groups (Raw Ingredients, Beverage & Bar, Packaging & Disposables,
  Kitchen Consumables, Cleaning & Sanitation) with multilingual search, quantity × unit cost with a two-way
  total, vendor, date and payment method (Cash, Telebirr, CBE). New items can be added on the spot.
  Open restock requests from managers are shown here and close when the purchase is logged.
- **Dashboard**: spending by period and group.
- **Send out**: request a dispatch of stock to another branch or the kitchen; the branch manager approves it.
- **Waste**: 8 reasons (prep waste, trim loss, over-portioning, dropped, spoilage, expired, theft, other),
  item, quantity, estimated loss value; theft and other need a note. Reports wait for manager approval.
- **Other expenses**: reason, category tag, amount and payment method.

Every record carries who logged it and when.

## Structure

```
src/
  main.ts       routing and delegated events
  store.ts      state, session and every write (stamped with the user)
  api.ts        backend calls
  catalog.ts    stock catalogue, waste reasons, expense tags, units, payment methods
  types.ts, seed.ts (demo history), format.ts
  ui/           shell, sign-in, shared widgets, item search, combobox, toast
  views/        dashboard, purchases, dispatch, waste, expenses, audit, help
  i18n.ts, locales.ts, style.css
```

`refresh.ts` (auto-update) and `support.ts` (Help & support page) are copies of the master files in
`apps/shared/`; change the master and copy it into each app. `wake.ts` waits for a sleeping server.
