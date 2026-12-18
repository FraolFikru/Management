/* =========================================================
   State, data and HR calculations.
   - Every write goes through a function here and is stamped with
     the signed-in user's staff ID.
   - Payroll: base pay + overtime × multiplier − PAYE − 7% pension.
   ========================================================= */

import type {
  AttendanceRecord, BreakPeriod, EmployeeProfile, FieldErrors, LeaveRequest, LeaveType, LogType, Payslip, PerformanceLog, ScheduleEntry, ShiftCode, SupportedLanguage,
  UserRole, ViewId,
} from "./types";
import { LATE_GRACE_MIN, MONTH_HOURS, NORMAL_DAY_HOURS, PENSION_EMPLOYEE, PENSION_EMPLOYER, SHIFTS, incomeTax } from "./catalog";
import { at, generateSeed, newId, overtimeMultiplier, weekStart, workedHours } from "./seed";
import { addDays, dayOf, localDay, parseDay, round2, today } from "./format";
import { BRANCHES } from "./catalog";
import { registerText } from "./i18n";
import { isLive, loadAll, remote, sessionUser, setActiveBranch, signOut as apiSignOut, type FrozenPayrollResponse } from "./api";

/* ---------- UI state ---------- */

export type Modal =
  | { kind: "employee"; id: string | null }
  | { kind: "profile"; id: string }
  | { kind: "log"; employeeId: string | null }
  | { kind: "absent"; id: string }
  | { kind: "edit-attendance"; id: string }
  | { kind: "add-attendance"; date: string }
  | { kind: "leave"; employeeId: string | null }
  | null;

export interface UiState {
  lang: SupportedLanguage;
  theme: "dark" | "light";
  userId: string;
  view: ViewId;
  branch: string;
  staffQuery: string;
  staffRole: UserRole | "ALL";
  staffStatus: "ACTIVE" | "INACTIVE" | "ALL";
  week: string;
  attDay: string;
  payMonth: string;
  payOpen: string | null;
  logType: LogType | "ALL";
  logEmployee: string;
  modal: Modal;
  errors: FieldErrors;
  userMenu: boolean;
}

const PREFS_KEY = "hr-staff-management-v1";
function loadPrefs(): Partial<UiState> {
  try {
    const raw = localStorage.getItem(PREFS_KEY);
    return raw ? (JSON.parse(raw) as Partial<UiState>) : {};
  } catch {
    return {};
  }
}
const prefs = loadPrefs();

/** People who can use the HR module (sign-off on payroll, schedules, logs). */
export const HR_USERS = ["EMP-001", "EMP-002"];

export const state: UiState = {
  lang: prefs.lang === "am" || prefs.lang === "om" ? prefs.lang : "en",
  theme: prefs.theme === "light" ? "light" : "dark",
  userId: HR_USERS.includes(prefs.userId ?? "") ? (prefs.userId as string) : "EMP-001",
  view: "today",
  branch: "BR-BOLE-01",
  staffQuery: "",
  staffRole: "ALL",
  staffStatus: "ACTIVE",
  week: weekStart(today()),
  attDay: today(),
  payMonth: today().slice(0, 7),
  payOpen: null,
  logType: "ALL",
  logEmployee: "ALL",
  modal: null,
  errors: {},
  userMenu: false,
};

export function savePrefs(): void {
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify({ lang: state.lang, theme: state.theme, userId: state.userId }));
  } catch {
    /* storage unavailable: preferences just won't persist */
  }
}

/* ---------- data ---------- */

const seed = generateSeed();
export const db = {
  employees: seed.employees,
  schedule: seed.schedule,
  attendance: seed.attendance,
  logs: seed.logs,
  payroll: seed.payroll,
  leaves: [] as LeaveRequest[],
  availableMonths: [] as string[],
  /** live: the signed-in person when they aren't on the staff list (the Owner) */
  me: null as EmployeeProfile | null,
};

export const employee = (id: string): EmployeeProfile | undefined => db.employees.find((e) => e.id === id);
export const user = (): EmployeeProfile => {
  const e = employee(state.userId) ?? (db.me && db.me.id === state.userId ? db.me : undefined) ?? db.employees[0];
  return e ?? { id: state.userId, fullName: state.userId, role: "OWNER", phone: "", email: "", hourlyRate: 0, branchId: state.branch,
                status: "ACTIVE", hireDate: "", payType: "MONTHLY" } as EmployeeProfile;
};

/* ---------- live mode (backend) ----------
   The screen updates at once; the change is then sent. If the backend
   refuses it, the change is rolled back and onSyncError says why.
   Clock buttons for one shift are sent in order (clock in → break → out). */

let signedInLive = false;
let _isOwner = false;
export const isOwner = (): boolean => _isOwner;
/** The HR permissions of the signed-in account; null = not known (demo mode or an older server): allow everything. */
let _perms: Set<string> | null = null;
/** May this account do it? The server checks too; this only hides buttons it would refuse. */
export const can = (code: string): boolean => !isLive || _perms === null || _perms.has(code);
export const signedIn = (): boolean => !isLive || signedInLive;

let syncError: (message: string) => void = () => {};
export function onSyncError(fn: (message: string) => void): void { syncError = fn; }

let inFlight = 0;
/** A save is still on its way to the server (auto-refresh waits for it). */
export const syncing = (): boolean => inFlight > 0;
const track = <T,>(p: Promise<T>): Promise<T> => { inFlight++; return p.finally(() => { inFlight--; }); };

function push<T>(task: () => Promise<T>, rollback: () => void, then?: (r: T) => void): void {
  if (!isLive) return;
  track(task()).then((r) => then?.(r), (err: unknown) => {
    rollback();
    syncError(err instanceof Error ? err.message : String(err));
  });
}

/** One queue per shift, so its clock actions reach the server in the order they were pressed. */
const queues = new Map<string, Promise<unknown>>();
function pushInOrder<T>(key: string, task: () => Promise<T>, rollback: () => void, then?: (r: T) => void): void {
  if (!isLive) return;
  const prev = queues.get(key) ?? Promise.resolve();
  const next = track(prev.catch(() => undefined).then(task)).then((r) => then?.(r), (err: unknown) => {
    rollback();
    syncError(err instanceof Error ? err.message : String(err));
  });
  queues.set(key, next);
}
/** Today's planned shifts get a server id only when someone clocks in or is marked absent. */
const serverId = new Map<string, string>();
const sid = (a: AttendanceRecord): string => serverId.get(a.id) ?? a.id;
const shiftKey = (a: AttendanceRecord): string => `${a.employeeId}|${a.shiftDate}|${a.shift}`;

/** Replace the demo data with the real staff data (after a live sign-in). Throws "no-access" if this account can't use the app. */
export async function loadFromBackend(): Promise<void> {
  const b = await loadAll().catch((err: unknown) => {
    throw (err as { status?: number }).status === 403 ? new Error("no-access") : err;
  });
  const u = sessionUser();
  if (!b.role || !u) throw new Error("no-access");
  BRANCHES.splice(0, BRANCHES.length, ...b.branches.map((x) => {
    registerText(`branch.${x.id}`, { en: x.name, am: x.name, om: x.name });
    return { id: x.id, nameKey: `branch.${x.id}` };
  }));
  db.employees = b.employees;
  db.schedule = b.schedule;
  db.attendance = b.attendance;
  db.logs = b.logs.sort((x, y) => (x.timestamp < y.timestamp ? 1 : -1));
  db.payroll = b.payroll;
  db.leaves = b.leaves || [];
  db.me = b.me ?? null;
  if (b.availableMonths && b.availableMonths.length) db.availableMonths = b.availableMonths;
  if (b.shiftTemplates) {
    for (const st of b.shiftTemplates) {
      if (st.code in SHIFTS) {
        SHIFTS[st.code].start = st.start;
        SHIFTS[st.code].end = st.end;
        SHIFTS[st.code].hours = st.hours;
      }
    }
  }
  serverId.clear();
  queues.clear();
  state.userId = u.id;
  _isOwner = Boolean(b.isOwner || (u && u.role === "OWNER"));
  _perms = Array.isArray(b.permissions) ? new Set(b.permissions) : null;
  if (!BRANCHES.some((x) => x.id === state.branch)) state.branch = b.branch || BRANCHES[0]?.id || "";
  setActiveBranch(state.branch);
  signedInLive = true;
}

export function signOut(): void {
  void apiSignOut();
  signedInLive = false;
}
export const nameOf = (id: string): string => employee(id)?.fullName ?? (db.me?.id === id ? db.me.fullName : undefined) ?? id;
export const initials = (name: string): string => name.split(/\s+/).map((p) => p[0] ?? "").slice(0, 2).join("").toUpperCase();
export const branchStaff = (includeInactive = false): EmployeeProfile[] =>
  db.employees.filter((e) => e.branchId === state.branch && (includeInactive || e.status === "ACTIVE"));

/* ---------- employees ---------- */

export function saveEmployee(data: Omit<EmployeeProfile, "id">, id: string | null): EmployeeProfile {
  if (id) {
    const e = employee(id);
    if (e) {
      const was = { ...e };
      Object.assign(e, data);
      push(() => remote.editEmployee(e), () => { Object.assign(e, was); });
      return e;
    }
  }
  if (isLive) {
    const e: EmployeeProfile = { ...data, id: newId("usr") };
    db.employees.push(e);
    push(() => remote.hire(e), () => { db.employees = db.employees.filter((x) => x !== e); });
    return e;
  }
  const n = db.employees.length + 1;
  const e: EmployeeProfile = { ...data, id: `EMP-${String(n).padStart(3, "0")}` };
  while (employee(e.id)) e.id = `EMP-${String(Number(e.id.slice(4)) + 1).padStart(3, "0")}`;
  db.employees.push(e);
  return e;
}

export function setStatus(id: string, status: EmployeeProfile["status"]): void {
  const e = employee(id);
  if (!e) return;
  const prev = e.status, shifts = db.schedule;
  e.status = status;
  if (status === "INACTIVE") db.schedule = db.schedule.filter((s) => !(s.employeeId === id && s.date > today()));
  push(() => remote.setStatus(id, status), () => { e.status = prev; db.schedule = shifts; });
}

/** Undo of adding someone: in live mode their new account is switched off (it stays on record). */
export function undoHire(e: EmployeeProfile): void {
  db.employees = db.employees.filter((x) => x !== e);
  push(() => remote.setStatus(e.id, "INACTIVE"), () => { db.employees.push(e); });
}

/* ---------- schedule ---------- */

export const weekDays = (monday = state.week): string[] => Array.from({ length: 7 }, (_, i) => addDays(monday, i));
export const entryFor = (employeeId: string, date: string): ScheduleEntry | undefined =>
  db.schedule.find((s) => s.employeeId === employeeId && s.date === date);

/** Assign (or replace) one person's shift on a day; null clears it. Past days are locked. */
export function setShift(employeeId: string, date: string, shift: ShiftCode | null): boolean {
  if (date < today()) return false;
  const existing = entryFor(employeeId, date);
  const before = existing?.shift ?? null;
  if (shift === null) { if (existing) db.schedule = db.schedule.filter((s) => s !== existing); }
  else if (existing) existing.shift = shift;
  else db.schedule.push({ id: newId("sch"), employeeId, date, shift });
  if (date === today()) syncToday(employeeId);
  const branch = employee(employeeId)?.branchId ?? state.branch;
  pushInOrder(`plan|${employeeId}|${date}`, () => remote.setShift(employeeId, date, shift, branch), () => {
    const cur = entryFor(employeeId, date);
    if (before === null) { if (cur) db.schedule = db.schedule.filter((s) => s !== cur); }
    else if (cur) cur.shift = before;
    else db.schedule.push({ id: newId("sch"), employeeId, date, shift: before });
    if (date === today()) syncToday(employeeId);
  });
  return true;
}

export function moveShift(fromEmp: string, fromDate: string, toEmp: string, toDate: string): boolean {
  const e = entryFor(fromEmp, fromDate);
  if (!e || toDate < today() || fromDate < today()) return false;
  if (fromEmp === toEmp && fromDate === toDate) return false;
  const shift = e.shift;
  setShift(fromEmp, fromDate, null);
  return setShift(toEmp, toDate, shift);
}

/** Copy the previous week's pattern into the shown week (only future days, only empty cells) via 1 batch request. */
export function copyPreviousWeek(): number {
  let n = 0;
  const batch: { employeeId: string; date: string; shift: ShiftCode | null }[] = [];
  const rollbacks: { entry: ScheduleEntry; prevShift: ShiftCode | null }[] = [];
  for (const d of weekDays()) {
    if (d < today()) continue;
    for (const e of branchStaff()) {
      const prev = entryFor(e.id, addDays(d, -7));
      if (prev && !entryFor(e.id, d)) {
        const existing = entryFor(e.id, d);
        const before = existing?.shift ?? null;
        const newEnt: ScheduleEntry = { id: newId("sch"), employeeId: e.id, date: d, shift: prev.shift };
        db.schedule.push(newEnt);
        rollbacks.push({ entry: newEnt, prevShift: before });
        batch.push({ employeeId: e.id, date: d, shift: prev.shift });
        n++;
      }
    }
  }
  if (batch.length > 0) {
    push(
      () => remote.batchSchedule(batch, state.branch),
      () => {
        for (const rb of rollbacks) {
          db.schedule = db.schedule.filter((s) => s !== rb.entry);
        }
      }
    );
  }
  return n;
}

export const weekHours = (employeeId: string, monday = state.week): number =>
  weekDays(monday).reduce((s, d) => { const e = entryFor(employeeId, d); return s + (e ? SHIFTS[e.shift].hours : 0); }, 0);

/** Keep today's attendance list in step with the schedule for people who have not clocked in yet. */
function syncToday(employeeId: string): void {
  const day = today();
  const entry = entryFor(employeeId, day);
  const rec = db.attendance.find((a) => a.employeeId === employeeId && a.shiftDate === day);
  if (rec && rec.status !== "SCHEDULED") return;
  if (!entry) { if (rec) db.attendance = db.attendance.filter((a) => a !== rec); return; }
  const tpl = SHIFTS[entry.shift];
  const e = employee(employeeId);
  if (!e) return;
  const fresh: AttendanceRecord = {
    id: rec?.id ?? newId("att"), employeeId, employeeName: e.fullName, shiftDate: day, clockIn: "", overtimeHours: 0, status: "SCHEDULED",
    shift: entry.shift, scheduledStart: at(day, tpl.start), scheduledEnd: at(day, tpl.end), breaks: [], lateMinutes: 0,
    overtimeMultiplier: overtimeMultiplier(day), loggedBy: state.userId,
  };
  if (rec) Object.assign(rec, fresh); else db.attendance.push(fresh);
}

/* ---------- attendance ---------- */

export const attendanceOn = (day: string): AttendanceRecord[] =>
  db.attendance.filter((a) => a.shiftDate === day && employee(a.employeeId)?.branchId === state.branch)
    .sort((a, b) => (a.scheduledStart < b.scheduledStart ? -1 : a.scheduledStart > b.scheduledStart ? 1 : a.employeeName.localeCompare(b.employeeName)));

export const onBreak = (a: AttendanceRecord): boolean => a.status === "CLOCKED_IN" && a.breaks.some((b) => !b.end);
export const breakMinutes = (a: AttendanceRecord, nowMs = Date.now()): number =>
  a.breaks.reduce((s, b) => s + ((b.end ? new Date(b.end).getTime() : nowMs) - new Date(b.start).getTime()) / 60_000, 0);

export function clockIn(id: string): AttendanceRecord | null {
  const a = db.attendance.find((x) => x.id === id);
  if (!a || a.status !== "SCHEDULED") return null;
  const now = new Date();
  const late = Math.round((now.getTime() - new Date(a.scheduledStart).getTime()) / 60_000);
  if (late > 30) {
    a.status = "ABSENT";
    a.clockIn = "";
    a.lateMinutes = 0;
  } else {
    a.clockIn = now.toISOString();
    a.lateMinutes = late > 0 ? late : 0;
    a.status = "CLOCKED_IN";
  }
  a.loggedBy = state.userId;
  const was = { ...snapshotOf(a), status: "SCHEDULED" as const, clockIn: "", lateMinutes: 0 };
  pushInOrder(shiftKey(a), () => remote.clockIn(a.employeeId), () => restoreLocal(was), (r) => { serverId.set(a.id, r.id); });
  return a;
}

export function toggleBreak(id: string): "start" | "end" | null {
  const a = db.attendance.find((x) => x.id === id);
  if (!a || a.status !== "CLOCKED_IN") return null;
  const was = snapshotOf(a);
  pushInOrder(shiftKey(a), () => remote.toggleBreak(sid(a)), () => restoreLocal(was));
  const open = a.breaks.find((b) => !b.end);
  if (open) { open.end = new Date().toISOString(); return "end"; }
  a.breaks.push({ start: new Date().toISOString() });
  return "start";
}

export function clockOut(id: string): AttendanceRecord | null {
  const a = db.attendance.find((x) => x.id === id);
  if (!a || a.status !== "CLOCKED_IN") return null;
  const was = snapshotOf(a);
  pushInOrder(shiftKey(a), () => remote.clockOut(a.employeeId), () => restoreLocal(was));
  const nowIso = new Date().toISOString();
  for (const b of a.breaks) if (!b.end) b.end = nowIso;
  a.clockOut = nowIso;
  a.status = "COMPLETED";
  a.overtimeHours = Math.max(0, Math.round((workedHours(a) - NORMAL_DAY_HOURS) * 4) / 4);
  a.overtimeMultiplier = overtimeMultiplier(a.shiftDate, nowIso);
  a.loggedBy = state.userId;
  return a;
}

export function markAbsent(id: string, note: string): AttendanceRecord | null {
  const a = db.attendance.find((x) => x.id === id);
  if (!a || a.status !== "SCHEDULED") return null;
  const was = snapshotOf(a);
  a.status = "ABSENT";
  a.loggedBy = state.userId;
  pushInOrder(shiftKey(a), () => remote.absent(a.employeeId, a.shiftDate, a.shift), () => restoreLocal(was), (r) => { serverId.set(a.id, r.id); });
  if (note) addLog({ employeeId: a.employeeId, type: "INCIDENT", severity: "MEDIUM", note: `Absent ${a.shiftDate}: ${note}`, source: "HR" });
  return a;
}

/** Undo for any attendance button: restore a saved copy. */
export function restoreAttendance(copy: AttendanceRecord): void {
  const a = db.attendance.find((x) => x.id === copy.id);
  if (!a) return;
  const was = snapshotOf(a);
  restoreLocal(copy);
  pushInOrder(shiftKey(copy), () => remote.restore(copy), () => restoreLocal(was), () => { if (copy.status === "SCHEDULED") serverId.delete(copy.id); });
}

function restoreLocal(copy: AttendanceRecord): void {
  const a = db.attendance.find((x) => x.id === copy.id);
  if (a) Object.assign(a, copy, { breaks: copy.breaks.map((b) => ({ ...b })) });
}
const snapshotOf = (a: AttendanceRecord): AttendanceRecord => ({ ...a, breaks: a.breaks.map((b) => ({ ...b })) });
export const snapshot = (a: AttendanceRecord): AttendanceRecord => ({ ...a, breaks: a.breaks.map((b) => ({ ...b })) });

export function editAttendanceRecord(
  id: string,
  data: { clockIn: string; clockOut: string | null; breaks: BreakPeriod[]; status: AttendanceRecord["status"]; reason: string }
): AttendanceRecord | null {
  const a = db.attendance.find((x) => x.id === id);
  if (!a) return null;
  const was = snapshotOf(a);
  a.status = data.status;
  a.clockIn = data.clockIn;
  a.clockOut = data.clockOut || undefined;
  a.breaks = data.breaks;
  if (data.status === "COMPLETED" && data.clockIn && data.clockOut) {
    const w = workedHours(a);
    a.overtimeHours = Math.max(0, Math.round((w - NORMAL_DAY_HOURS) * 4) / 4);
    a.overtimeMultiplier = overtimeMultiplier(a.shiftDate, data.clockOut);
  } else {
    a.overtimeHours = 0;
  }
  const late = data.clockIn ? Math.round((new Date(data.clockIn).getTime() - new Date(a.scheduledStart).getTime()) / 60_000) : 0;
  a.lateMinutes = late > LATE_GRACE_MIN ? late : 0;
  a.loggedBy = state.userId;
  pushInOrder(shiftKey(a), () => remote.editAttendance(sid(a), {
    clockIn: data.clockIn || null,
    clockOut: data.clockOut || null,
    breaks: data.breaks,
    status: data.status,
    reason: data.reason,
  }), () => restoreLocal(was));
  return a;
}

export function manualAttendanceRecord(
  data: { employeeId: string; date: string; shift: ShiftCode; clockIn: string; clockOut: string | null; breaks: BreakPeriod[]; reason: string }
): AttendanceRecord {
  const e = employee(data.employeeId);
  const tpl = SHIFTS[data.shift];
  const fresh: AttendanceRecord = {
    id: newId("att"), employeeId: data.employeeId, employeeName: e?.fullName ?? data.employeeId,
    shiftDate: data.date, clockIn: data.clockIn, clockOut: data.clockOut || undefined,
    overtimeHours: 0, status: data.clockOut ? "COMPLETED" : "CLOCKED_IN", shift: data.shift,
    scheduledStart: at(data.date, tpl.start), scheduledEnd: at(data.date, tpl.end),
    breaks: data.breaks, lateMinutes: 0, overtimeMultiplier: overtimeMultiplier(data.date, data.clockOut || undefined),
    loggedBy: state.userId,
  };
  if (data.clockOut) {
    const w = workedHours(fresh);
    fresh.overtimeHours = Math.max(0, Math.round((w - NORMAL_DAY_HOURS) * 4) / 4);
  }
  const late = Math.round((new Date(data.clockIn).getTime() - new Date(fresh.scheduledStart).getTime()) / 60_000);
  fresh.lateMinutes = late > LATE_GRACE_MIN ? late : 0;
  db.attendance.push(fresh);
  pushInOrder(shiftKey(fresh), () => remote.manualAttendance({
    employeeId: data.employeeId, date: data.date, shift: data.shift,
    clockIn: data.clockIn, clockOut: data.clockOut, breaks: data.breaks,
    reason: data.reason, branchId: e?.branchId ?? state.branch,
  }), () => { db.attendance = db.attendance.filter((x) => x !== fresh); }, (r) => { serverId.set(fresh.id, r.id); });
  return fresh;
}

export function unscheduledAttendanceRecord(employeeId: string, shift: ShiftCode): AttendanceRecord {
  const e = employee(employeeId);
  const tpl = SHIFTS[shift];
  const day = today();
  const nowIso = new Date().toISOString();
  const fresh: AttendanceRecord = {
    id: newId("att"), employeeId, employeeName: e?.fullName ?? employeeId,
    shiftDate: day, clockIn: nowIso, overtimeHours: 0, status: "CLOCKED_IN",
    shift, scheduledStart: at(day, tpl.start), scheduledEnd: at(day, tpl.end),
    breaks: [], lateMinutes: 0, overtimeMultiplier: overtimeMultiplier(day),
    loggedBy: state.userId,
  };
  const late = Math.round((new Date(nowIso).getTime() - new Date(fresh.scheduledStart).getTime()) / 60_000);
  fresh.lateMinutes = late > LATE_GRACE_MIN ? late : 0;
  db.attendance.push(fresh);
  pushInOrder(shiftKey(fresh), () => remote.unscheduledClockIn({
    employeeId, shift, branchId: e?.branchId ?? state.branch,
  }), () => { db.attendance = db.attendance.filter((x) => x !== fresh); }, (r) => { serverId.set(fresh.id, r.id); });
  return fresh;
}

/* ---------- payroll ---------- */

export function monthRange(month: string): [string, string] {
  const [y, m] = month.split("-").map(Number);
  // day 0 of the next month = last day of this month
  return [`${month}-01`, dayOf(new Date(y, m, 0))];
}

export function payslip(e: EmployeeProfile, month: string): Payslip {
  const [from, last] = monthRange(month);
  const to = last < today() ? last : today();
  const recs = db.attendance.filter((a) => a.employeeId === e.id && a.status === "COMPLETED" && a.shiftDate >= from && a.shiftDate <= to);
  let regular = 0, ot = 0, otPay = 0;
  for (const a of recs) {
    const w = workedHours(a);
    regular += Math.min(w, NORMAL_DAY_HOURS);
    ot += a.overtimeHours;
    otPay += a.overtimeHours * e.hourlyRate * a.overtimeMultiplier;
  }
  const prorated = to < last;
  const daysInMonth = parseDay(last).getDate();
  const daysSoFar = parseDay(to).getDate();
  // salaried staff are paid from their hire date; nothing before it
  const startDay = e.hireDate > from ? parseDay(e.hireDate).getDate() : 1;
  const employedDays = e.hireDate > to ? 0 : Math.max(0, daysSoFar - startDay + 1);

  // Leave integration
  const appLeaves = db.leaves.filter((l) => l.employeeId === e.id && l.status === "APPROVED" && l.startDate <= to && l.endDate >= from);
  let paidLeaveDays = 0, unpaidLeaveDays = 0;
  for (const lv of appLeaves) {
    const stDay = lv.startDate < from ? from : lv.startDate;
    const enDay = lv.endDate > to ? to : lv.endDate;
    if (enDay >= stDay) {
      const cnt = Math.round((parseDay(enDay).getTime() - parseDay(stDay).getTime()) / (86400 * 1000)) + 1;
      if (lv.isPaid) paidLeaveDays += cnt;
      else unpaidLeaveDays += cnt;
    }
  }

  const basePay = e.payType === "MONTHLY"
    ? (e.monthlySalary ?? e.hourlyRate * MONTH_HOURS) * ((prorated || startDay > 1 || unpaidLeaveDays > 0) ? Math.max(0, employedDays - unpaidLeaveDays) / daysInMonth : 1)
    : (regular + paidLeaveDays * NORMAL_DAY_HOURS) * e.hourlyRate;
  const grossTaxable = basePay + otPay;
  // PAYE is a monthly scale: month-to-date figures are scaled to a full month, taxed, and scaled back
  const scale = prorated ? daysInMonth / daysSoFar : 1;
  const tax = incomeTax(grossTaxable * scale) / scale;
  const pensionEmployee = basePay * PENSION_EMPLOYEE;
  return {
    employeeId: e.id, regularHours: round2(regular + paidLeaveDays * NORMAL_DAY_HOURS), overtimeHours: round2(ot), basePay: round2(basePay), overtimePay: round2(otPay),
    grossTaxable: round2(grossTaxable), incomeTax: round2(tax), pensionEmployee: round2(pensionEmployee), pensionEmployer: round2(basePay * PENSION_EMPLOYER),
    netPay: round2(grossTaxable - tax - pensionEmployee), prorated,
  };
}

const frozenSlipsCache = new Map<string, FrozenPayrollResponse["payslips"]>();

export function getFrozenSlips(month: string): FrozenPayrollResponse["payslips"] | undefined {
  return frozenSlipsCache.get(`${state.branch}|${month}`);
}

export async function fetchFrozenSlips(month: string): Promise<FrozenPayrollResponse["payslips"]> {
  const key = `${state.branch}|${month}`;
  if (frozenSlipsCache.has(key)) return frozenSlipsCache.get(key)!;
  try {
    const res = await remote.getFrozenPayslips(month, state.branch);
    if (res && res.payslips) {
      frozenSlipsCache.set(key, res.payslips);
      return res.payslips;
    }
  } catch { /* fallback to live calculation */ }
  return [];
}

export function availableMonthsList(): string[] {
  if (db.availableMonths && db.availableMonths.length) return db.availableMonths;
  const cur = today().slice(0, 7);
  const [y, m] = cur.split("-").map(Number);
  const prev = dayOf(new Date(y, m - 2, 1)).slice(0, 7);
  return [cur, prev];
}

/** The month's payroll run: per branch in live mode (a company-wide run covers every branch). */
export const payrollRun = (month: string) => {
  let run = isLive
    ? db.payroll.find((p) => p.month === month && p.branchId === state.branch) ?? db.payroll.find((p) => p.month === month && !p.branchId)
    : db.payroll.find((p) => p.month === month);
  if (!run) { run = { month, status: "DRAFT", ...(isLive ? { branchId: state.branch } : {}) }; db.payroll.push(run); }
  return run;
};

export function approvePayroll(month: string): void {
  const run = payrollRun(month);
  const was = { ...run };
  run.status = "APPROVED";
  run.approvedBy = state.userId;
  run.approvedAt = new Date().toISOString();
  frozenSlipsCache.delete(`${state.branch}|${month}`);
  push(() => remote.approvePayroll(month, run.branchId), () => { resetObj(run, was); });
}

export function reopenPayroll(month: string): void {
  const run = payrollRun(month);
  const was = { ...run };
  run.status = "DRAFT";
  delete run.approvedBy;
  delete run.approvedAt;
  frozenSlipsCache.delete(`${state.branch}|${month}`);
  push(() => remote.reopenPayroll(month, run.branchId), () => { resetObj(run, was); });
}

function resetObj<T extends object>(obj: T, before: T): void {
  for (const k of Object.keys(obj)) if (!(k in before)) delete (obj as Record<string, unknown>)[k];
  Object.assign(obj, before);
}

/* ---------- leave management ---------- */

export function requestLeaveRecord(data: {
  employeeId: string;
  leaveType: LeaveType;
  startDate: string;
  endDate: string;
  isPaid?: boolean;
  reason?: string;
}): LeaveRequest {
  const emp = employee(data.employeeId);
  const branchId = emp?.branchId ?? state.branch;
  const isPaid = data.isPaid ?? (data.leaveType !== "UNPAID");
  const s = parseDay(data.startDate);
  const e = parseDay(data.endDate);
  const days = Math.max(1, Math.round((e.getTime() - s.getTime()) / 86400000) + 1);
  const rec: LeaveRequest = {
    id: newId("LV"),
    employeeId: data.employeeId,
    employeeName: emp?.fullName ?? data.employeeId,
    branchId,
    leaveType: data.leaveType,
    startDate: data.startDate,
    endDate: data.endDate,
    days,
    isPaid,
    note: data.reason ?? "",
    status: "PENDING",
    requestedBy: state.userId,
    createdAt: new Date().toISOString(),
  };
  db.leaves.unshift(rec);
  push(
    () => remote.requestLeave({ employeeId: data.employeeId, leaveType: data.leaveType, startDate: data.startDate, endDate: data.endDate, days, note: data.reason, branchId }),
    () => { db.leaves = db.leaves.filter((l) => l !== rec); },
    (r) => { if (r?.id) rec.id = r.id; }
  );
  return rec;
}

export function decideLeaveRecord(leaveId: string, approve: boolean, reviewNotes?: string): void {
  const lv = db.leaves.find((l) => l.id === leaveId);
  if (!lv) return;
  const was = { ...lv };
  lv.status = approve ? "APPROVED" : "REJECTED";
  lv.decidedBy = state.userId;
  lv.decidedAt = new Date().toISOString();
  if (reviewNotes !== undefined) lv.note = reviewNotes;

  const removedEntries: ScheduleEntry[] = [];
  if (approve) {
    db.schedule = db.schedule.filter((s) => {
      if (s.employeeId === lv.employeeId && s.date >= lv.startDate && s.date <= lv.endDate) {
        removedEntries.push(s);
        return false;
      }
      return true;
    });
  }

  push(
    () => remote.decideLeave(leaveId, approve, reviewNotes),
    () => {
      Object.assign(lv, was);
      if (removedEntries.length) db.schedule.push(...removedEntries);
    }
  );
}

/* ---------- performance logs ---------- */

export function addLog(l: Omit<PerformanceLog, "id" | "loggedBy" | "timestamp">): PerformanceLog {
  const rec: PerformanceLog = { ...l, id: newId("log"), loggedBy: state.userId, timestamp: new Date().toISOString() };
  db.logs.unshift(rec);
  push(() => remote.addLog(rec), () => { db.logs = db.logs.filter((l) => l !== rec); });
  return rec;
}
export const removeLog = (id: string): void => {
  const l = db.logs.find((x) => x.id === id);
  db.logs = db.logs.filter((x) => x.id !== id);
  if (l) push(() => remote.deleteLog(id), () => { restoreLogLocal(l); });
};
/** Undo of a delete: the entry comes back (same id). */
export function restoreLog(l: PerformanceLog): void {
  restoreLogLocal(l);
  push(() => remote.addLog(l), () => { db.logs = db.logs.filter((x) => x !== l); });
}
function restoreLogLocal(l: PerformanceLog): void {
  if (!db.logs.includes(l)) db.logs.push(l);
  db.logs.sort((a, b) => (a.timestamp < b.timestamp ? 1 : -1));
}

/** Punctuality over the last 30 days: share of worked shifts that started on time. */
export function punctuality(employeeId: string): { pct: number; late: number; absent: number; shifts: number } {
  const from = addDays(today(), -30);
  const recs = db.attendance.filter((a) => a.employeeId === employeeId && a.shiftDate >= from && a.status !== "SCHEDULED");
  const worked = recs.filter((a) => a.status !== "ABSENT");
  const late = worked.filter((a) => a.lateMinutes > 0).length;
  const absent = recs.length - worked.length;
  return { pct: recs.length ? ((worked.length - late) / recs.length) * 100 : 100, late, absent, shifts: recs.length };
}

export const latestRating = (employeeId: string): number | undefined =>
  db.logs.find((l) => l.employeeId === employeeId && l.type === "REVIEW" && l.rating)?.rating;

export const isToday = (iso: string): boolean => localDay(iso) === today();
