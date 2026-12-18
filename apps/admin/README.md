# SEER · System Admin

Store settings, branches and prices, user accounts and permissions, receipts and the activity log.

**Used by:** System Admins (created by the Owner). **Talks to:** `/admin`.

## Run

```bash
npm install
npm run dev      # http://localhost:5173
npm run build    # type-check, then build to dist/
```

Set `VITE_API_URL` (see `.env.example`) to use the SEER backend: sign-in with a real account, and every
change is saved on the server. Leave it empty to run the built-in demo, where nothing is saved.

## Pages

- **Store & tax**: legal name, main branch, licence number, address, phone; TIN, VAT registration number,
  15% VAT switch; amounts shown as ETB or Br. Changes stay in a draft with a save bar.
- **Branches & prices**: branch directory (add, edit, open / closed) and the master price book: change a
  price for one branch or all, or apply a % change to every branch.
- **Users & roles**: user accounts, passwords and a role × permission matrix. Some permissions are locked by
  policy, and System Admins cannot create or change Owner or System Admin accounts.
- **Receipt & printer**: 80 mm / 58 mm paper, header and footer, TIN / VAT on the receipt, VAT breakdown,
  USB or LAN printer, and a live preview at the real characters per line.
- **Activity & backup**: activity log (sign-ins, price, role and account changes, settings, exports) with
  filters and search; export transactions, the log or users to CSV or JSON.

Every change is logged and can be undone from the toast.

## Structure

```
src/
  main.ts       entry, delegated events, access check
  store.ts      state and every write (logged)
  api.ts        backend calls
  catalog.ts    roles, permissions and lock rules, payment methods
  types.ts, seed.ts (demo data), format.ts
  ui/           shell, shared widgets, toast, modal bus
  views/        store, branches, access, receipt, audit, modals
  i18n.ts, locales.ts, style.css
```

`refresh.ts` (auto-update) and `support.ts` (Help & support page) are copies of the master files in
`apps/shared/`; change the master and copy it into each app. `wake.ts` waits for a sleeping server.
