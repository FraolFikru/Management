# SEER · Finance

Profit and loss, supplier bills, VAT and cash for the whole business.

**Used by:** accountants, the Owner and System Admins. **Talks to:** `/finance`.

## Run

```bash
npm install
npm run dev      # http://localhost:5173
npm run build    # type-check, then build to dist/
```

Set `VITE_API_URL` (see `.env.example`) to use the SEER backend: sign-in with a real account, and every
change is saved on the server. Leave it empty to run the built-in demo, where nothing is saved.

## Pages

- **Profit & loss**: net revenue, COGS, operating expenses and net profit for month to date, last month,
  last 3 months or the fiscal year (starts 8 July); comparison with the previous period, six-month trend,
  prime cost.
- **Accounts payable**: supplier bills, due dates, aging, balances and settlement history. Pay by Cash,
  Telebirr or CBE Birr; withholding is applied automatically.
- **Tax & VAT**: output VAT, deductible input VAT (VAT-registered supplier with receipt), blocked VAT, net
  payable and withholding; mark monthly returns filed.
- **Cash & reconciliation**: safe, bank, Telebirr and CBE Birr balances; cash flow; daily match of the
  register against cash counted, bank deposits and wallet receipts.

Every save is stamped with the signed-in user and can be undone from the toast.

## Rules used (check with your accountant)

- VAT 15%; the monthly return is due by the end of the following month.
- Withholding 3% on goods ≥ ETB 20,000 and services ≥ ETB 10,000; 30% when the supplier has no TIN.
- Business income tax 30% (estimate shown on the P&L).

The rates live in `src/catalog.ts`.

## Structure

```
src/
  main.ts       entry, delegated events
  store.ts      state and all calculations (P&L, VAT, aging, balances)
  api.ts        backend calls
  catalog.ts    rates, categories, payment methods, accounts
  types.ts, seed.ts (demo data), format.ts
  ui/           shell, shared widgets, toast, modal bus
  views/        pnl, payables, tax, cash, modals
  i18n.ts, locales.ts, style.css
```

`refresh.ts` (auto-update) and `support.ts` (Help & support page) are copies of the master files in
`apps/shared/`; change the master and copy it into each app. `wake.ts` waits for a sleeping server.
