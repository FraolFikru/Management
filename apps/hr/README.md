# SEER · HR & Staff

Staff, shifts, attendance, payroll and performance.

**Used by:** HR officers, branch managers, System Admins and the Owner. **Talks to:** `/hr`.

## Run

```bash
npm install
npm run dev      # http://localhost:5173
npm run build    # type-check, then build to dist/
```

Set `VITE_API_URL` (see `.env.example`) to use the SEER backend: sign-in with a real account, and every
change is saved on the server. Leave it empty to run the built-in demo, where nothing is saved.

## Who sees what

The server decides, and the app follows it:

- A **branch manager** sees only their own branch and its staff. Buttons the account has no permission for
  are hidden (for example Add employee, Edit, Deactivate and Request leave need `hr.staff_manage`).
- **HR officers, System Admins and the Owner** see every branch.

The permissions come from `/hr/bootstrap` (`permissions`); the mapping from button to permission is
`NEEDS` in `src/main.ts`. Granting a permission in the Admin app makes the matching buttons appear.

## Pages

| Page | What it does |
|---|---|
| **Today** | On shift now, late / not in yet, absent, gross pay this month; the live clock board; latest incidents. |
| **Staff directory** | Search and filter by role and status; add and edit staff (contact, role, branch, hourly wage or monthly salary, hire date); view profile; deactivate or reactivate (future shifts removed). |
| **Shift planner** | Weekly grid of staff × days. Drag Morning / Day / Evening onto a cell, move or remove shifts, or pick from a menu (touch and keyboard). Copy last week. Weekly hours with a warning above 48 h; coverage against targets. Past days are locked. |
| **Attendance** | Clock in, breaks, clock out, mark absent. Lateness after a 5-minute grace period, hours worked, overtime and its multiplier. Browse past days and correct records with a reason. |
| **Payroll** | Per month: base pay + overtime − PAYE − 7% pension, each row expandable to show the working; employer 11% pension and total labour cost. Approve or reopen with a stamp. |
| **Performance & incidents** | Scorecards (on-time %, rating, incidents, praise over 30 days) and log entries: reviews (1–5), commendations, void incidents (linked from the Manager app), lateness, warnings, general incidents. |

## Payroll rules used (Ethiopia)

- **PAYE (monthly)**, Income Tax Amendment Proclamation No. 1395/2025, from July 2025:
  0–2,000 → 0% · 2,001–4,000 → 15% − 300 · 4,001–7,000 → 20% − 500 · 7,001–10,000 → 25% − 850 ·
  10,001–14,000 → 30% − 1,350 · above 14,000 → 35% − 2,050.
- **Pension**: employee 7%, employer 11%, on base pay.
- **Overtime** (Labour Proclamation 1156/2019): over 8 h in a day ×1.5; ending after 22:00 ×1.75;
  weekly rest day (Sunday) ×2. A salaried employee's hourly rate is salary ÷ 208 h.
- Month to date: salaries are prorated by days elapsed; PAYE is applied on the pay scaled to a full month.

All rules live in `src/catalog.ts`. Check them with your accountant before running real payroll.

## Structure

```
src/
  main.ts       entry, routing, delegated events, permission gating (NEEDS)
  store.ts      state and every write (schedule, clock actions, payroll, logs), stamped with the user
  api.ts        backend calls
  catalog.ts    roles, shift templates, coverage targets, PAYE, pension, overtime, log types
  types.ts, seed.ts (demo data), format.ts, xlsx.ts (payroll export)
  ui/           shell, shared widgets, toast, modal bus
  views/        today, staff, schedule, attendance, payroll, performance, modals
  i18n.ts, locales.ts, style.css
```

`refresh.ts` (auto-update) and `support.ts` (Help & support page) are copies of the master files in
`apps/shared/`; change the master and copy it into each app. `wake.ts` waits for a sleeping server.
