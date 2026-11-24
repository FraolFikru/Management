/* Help & support for this app: what the role does, common problems, who to ask. */

import { installSupport, supportHtml, type HelpContent, type Who } from "../support";
import { t, tk } from "../i18n";
import { isLive, sessionUser } from "../api";
import { state } from "../store";


/** Role codes → the names people use. */
export const ROLE_NAME: Record<string, string> = {
  OWNER: "Owner", ADMIN: "System Admin", BRANCH_MANAGER: "Branch manager", ACCOUNTANT: "Accountant", HR_OFFICER: "HR officer",
  INVENTORY_CLERK: "Inventory clerk", SALES_STAFF: "Cashier", KITCHEN_STAFF: "Kitchen staff", WAITER: "Waiter",
};

export const CONTENT: HelpContent = {
  app: "HR & staff",
  intro: "For HR: the staff list, shift planning, attendance, payroll and performance.",
  steps: [
    { title: "Start with Today", body: "Who is on shift, who is late and who hasn't arrived." },
    { title: "Keep the staff list current", body: "Staff directory: hire new people, edit their details and pay, and deactivate anyone who leaves. Deactivating also blocks their sign-in." },
    { title: "Plan the shifts", body: "Shift planner: plan each branch's week ahead." },
    { title: "Correct attendance", body: "Attendance: correct a clock-in or clock-out time, log attendance from a paper record, or add an unscheduled shift — each needs a reason. You can also mark someone absent or restore a record." },
    { title: "Handle leave", body: "Leave: record annual, sick, maternity or paternity, bereavement and unpaid leave, and approve or reject requests. Approved paid leave is counted in payroll." },
    { title: "Run payroll", body: "Payroll: check the month's hours and pay for each branch, then approve it. Reopen it if something must be fixed before paying." },
  ],
  faqs: [
    { q: "A new employee can't sign in.", a: "Hiring creates their account without a password. Ask a System Admin to set a password, or a PIN for the Waiter app, in the Admin app." },
    { q: "I can't give someone the System Admin or Owner role.", a: "Only the Owner can give those roles." },
    { q: "Payroll is approved but a figure is wrong.", a: "Reopen payroll for that branch, fix the attendance or the pay rate, and approve it again." },
    { q: "Someone on approved leave was still underpaid.", a: "Only approved, paid leave is counted. Open Leave, check the dates and that the request is approved and marked paid, then reopen payroll for that month and run it again." },
    { q: "The Owner isn't in the staff list or payroll.", a: "That's on purpose — the Owner isn't an employee. Owner accounts are managed in the Owner app." },
    { q: "Someone's hours are missing.", a: "Open Attendance for that day and add or restore the record." },
    { q: "\"Not saved\" appeared after a change.", a: "The server didn't accept the change, so it was undone on your screen. Check the connection below, then try again." },
  ],
  contacts: [
    { who: "Branch manager", when: "Shift swaps, lateness and day-to-day staffing." },
    { who: "System Admin", when: "Sign-in problems, passwords and PINs." },
    { who: "Owner", when: "Pay rates, hiring decisions and anything about System Admin or Owner accounts." },
  ],
  notHere: [
    "Passwords and app access — the Admin app.",
    "Paying salaries out — Finance.",
  ],
};

const who = (): Who | null => {
  const u = isLive ? sessionUser() : null;
  const b = state.branch ? (tk(`branch.${state.branch}`) || state.branch) : "";
  return u ? { name: u.name, role: t(ROLE_NAME[u.role] ?? u.role), branch: b } : null;
};

export function initHelp(): void {
  installSupport(CONTENT, t, who);
}

export function renderHelp(): string {
  initHelp();
  return supportHtml(CONTENT, t, who());
}
