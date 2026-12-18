# SEER · Owner

The owner's view of the whole business: money in and out, budgets, goals and the people who run it.
Only Owner accounts can open it.

**Used by:** the Owner. **Talks to:** `/owner`.

## Run

```bash
npm install
npm run dev      # http://localhost:5173
npm run build    # type-check, then build to dist/
```

Set `VITE_API_URL` (see `.env.example`) to use the SEER backend: sign-in with a real account, and every
change is saved on the server. Leave it empty to run the built-in demo, where nothing is saved.

## Pages

- **Dashboard**: total balance, revenue, expenses and profit margin; revenue vs expenses (daily, weekly,
  monthly); payment methods (Telebirr, Cash, CBE); latest activity and recent transactions.
- **Analytics**: top dishes, peak hours, daily patterns and quick insights.
- **Transactions**: every sale, purchase and expense, with details for each.
- **Budgets**: monthly budget per group, with spending against it.
- **Investments**, **Goals** (such as the revenue target) and **Reports** (Excel export).
- **Owners**: adding or removing an Owner needs a second Owner's approval.
- **System Admins**: the Owner creates the System Admins, who then create everyone else.

Revenue is shown without VAT. Days whose till was never closed are counted from live sales.

## Structure

```
src/
  main.ts       shell, settings, router, Dashboard / Analytics / Transactions / Budgets
  data.ts       data model and demo data (live.ts swaps in the real figures)
  live.ts       loads /owner/bootstrap into data.ts
  api.ts        backend calls
  owners.ts     Owners page and two-owner approval
  admins.ts     System Admins page
  planning.ts   Goals, Investments, Reports
  txdetail.ts   transaction detail panel
  xlsx.ts       Excel export
  i18n.ts, icons.ts, help.ts, style.css
```

`refresh.ts` (auto-update) and `support.ts` (Help & support page) are copies of the master files in
`apps/shared/`; change the master and copy it into each app. `wake.ts` waits for a sleeping server.
