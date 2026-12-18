# SEER · Cashier

The till. The cashier builds an order from the branch menu, takes payment in Cash, Telebirr or CBE Birr,
and sends it to the kitchen. The same screen pays the table bills raised in the Waiter app.

**Used by:** cashiers (sales staff). **Talks to:** `/pos`, `/orders`, `/floor` and `/auth`.

## Run

```bash
npm install
npm run dev      # http://localhost:5173
npm run build    # type-check, then build to dist/
```

Set `VITE_API_URL` (see `.env.example`) to use the SEER backend: sign-in with a real account, and every
change is saved on the server. Leave it empty to run the built-in demo, where nothing is saved.

## How a sale works

1. Tap dishes to build the order; quantities change from the order panel. Prices include 15% VAT.
2. **Charge** opens the payment sheet: pick the method, add the reference for Telebirr / CBE Birr.
3. **Confirm** creates the order, records the payment, then sends it to the kitchen screen.
   A failed payment is retried on the same order (never a second one); an abandoned checkout is cancelled.

**Table bills** lists tables whose waiter asked for the bill. Opening one shows the check; the cashier
takes the payment there. The list refreshes every 15 s.

## Structure

```
src/
  main.ts      state, actions, rendering and delegated events (sections marked in the file)
  api.ts       sign-in, branch menu, orders, payments, table bills
  data.ts      menu model and the demo menu
  i18n.ts      English / Amharic / Afaan Oromoo text
  help.ts      Help & support content for cashiers
  icons.ts, text.ts, style.css
```

`refresh.ts` (auto-update) and `support.ts` (Help & support page) are copies of the master files in
`apps/shared/`; change the master and copy it into each app. `wake.ts` waits for a sleeping server.
