/* Dialogs: add / edit employee, employee profile, new performance entry,
   mark absent, leave request. One open at a time; focus is trapped inside and returned
   to the opener; Escape closes. */

import type { EmployeeProfile, FieldErrors, LeaveType, LogType, ShiftCode, UserRole } from "../types";
import { t, tk, weekdayName } from "../i18n";
import { addDays, fmtDay, fmtTime, money, parseAmount, parseDay, today } from "../format";
import { BRANCHES, LEAVE_TYPE_IDS, LOG_COLOR, LOG_IDS, MONTH_HOURS, ROLE_IDS, SHIFTS, SHIFT_COLOR, SHIFT_IDS, isLeaveType, isLogType, isRole, isShift } from "../catalog";
import { at, workedHours } from "../seed";
import {
  addLog, breakMinutes, db, editAttendanceRecord, employee, entryFor, isOwner, latestRating, manualAttendanceRecord, markAbsent, payslip, punctuality, removeLog, requestLeaveRecord, restoreAttendance, saveEmployee, snapshot, state, undoHire, unscheduledAttendanceRecord, user, type Modal,
} from "../store";
import { $, $$, esc, icon } from "../ui/dom";
import { avatar, clearErrors, dot, errText, fmtH, invalid, pill, roleName, showErrors, stars } from "../ui/shared";
import { toast } from "../ui/toast";
import { rerender, type ActionMap } from "../ui/app";
import { registerModalOpener } from "../ui/modal-bus";
import { logItem } from "./performance";
import { payLabel } from "../ui/shared";

let opener: HTMLElement | null = null;

/* ---------- drafts ---------- */

interface EmpDraft {
  fullName: string; phone: string; email: string; role: UserRole; branchId: string; payType: "HOURLY" | "MONTHLY";
  hourlyRate: string; monthlySalary: string; hireDate: string; status: "ACTIVE" | "INACTIVE"; pin: string;
}
let ed: EmpDraft = blankEmp();
function blankEmp(): EmpDraft {
  return { fullName: "", phone: "", email: "", role: "SALES_STAFF", branchId: state.branch, payType: "HOURLY", hourlyRate: "", monthlySalary: "", hireDate: today(), status: "ACTIVE", pin: "" };
}

interface LogDraft { employeeId: string; type: LogType | ""; rating: number; severity: "LOW" | "MEDIUM" | "HIGH"; note: string; reference: string }
let ld: LogDraft = { employeeId: "", type: "", rating: 0, severity: "LOW", note: "", reference: "" };
let absentNote = "";

interface LeaveDraft {
  employeeId: string; leaveType: LeaveType; startDate: string; endDate: string; isPaid: boolean; reason: string;
}
let lvd: LeaveDraft = blankLeave();
function blankLeave(empId: string | null = null): LeaveDraft {
  return {
    employeeId: empId ?? (db.employees.find((e) => e.branchId === state.branch && e.status === "ACTIVE")?.id ?? db.employees[0]?.id ?? ""),
    leaveType: "ANNUAL",
    startDate: today(),
    endDate: today(),
    isPaid: true,
    reason: "",
  };
}

interface EditAttDraft {
  id: string; status: "SCHEDULED" | "CLOCKED_IN" | "COMPLETED" | "ABSENT";
  clockIn: string; clockOut: string; breakMinutes: string; reason: string;
}
let ead: EditAttDraft = { id: "", status: "COMPLETED", clockIn: "", clockOut: "", breakMinutes: "0", reason: "" };

interface AddAttDraft {
  employeeId: string; date: string; shift: ShiftCode; isToday: boolean; liveClockIn: boolean;
  clockIn: string; clockOut: string; breakMinutes: string; reason: string;
}
let aad: AddAttDraft = { employeeId: "", date: today(), shift: "MORNING", isToday: true, liveClockIn: true, clockIn: "08:00", clockOut: "", breakMinutes: "0", reason: "" };

export function openModal(m: Exclude<Modal, null>, from: HTMLElement): void {
  opener = from;
  state.modal = m;
  state.errors = {};
  if (m.kind === "employee") {
    const e = m.id ? employee(m.id) : undefined;
    ed = e ? {
      fullName: e.fullName, phone: e.phone, email: e.email, role: e.role, branchId: e.branchId, payType: e.payType,
      hourlyRate: String(e.hourlyRate), monthlySalary: e.monthlySalary ? String(e.monthlySalary) : "", hireDate: e.hireDate, status: e.status, pin: e.pin ?? "",
    } : blankEmp();
  }
  if (m.kind === "leave") lvd = blankLeave(m.employeeId);
  if (m.kind === "log") ld = { employeeId: m.employeeId ?? "", type: "", rating: 0, severity: "LOW", note: "", reference: "" };
  if (m.kind === "absent") absentNote = "";
  if (m.kind === "edit-attendance") {
    const a = db.attendance.find((x) => x.id === m.id);
    ead = a ? {
      id: a.id,
      status: a.status,
      clockIn: a.clockIn ? fmtTime(a.clockIn) : SHIFTS[a.shift].start,
      clockOut: a.clockOut ? fmtTime(a.clockOut) : "",
      breakMinutes: String(Math.round(breakMinutes(a))),
      reason: "",
    } : { id: "", status: "COMPLETED", clockIn: "", clockOut: "", breakMinutes: "0", reason: "" };
  }
  if (m.kind === "add-attendance") {
    const d = m.date || today();
    aad = {
      employeeId: "", date: d, shift: "MORNING", isToday: d === today(), liveClockIn: d === today(),
      clockIn: SHIFTS.MORNING.start, clockOut: "", breakMinutes: "0", reason: "",
    };
  }
  renderModal();
}

registerModalOpener(openModal);

export function closeModal(): void {
  state.modal = null;
  state.errors = {};
  const root = $("#modalRoot");
  if (root) root.innerHTML = "";
  document.body.classList.remove("modal-open");
  if (opener && document.contains(opener)) opener.focus();
  opener = null;
}

/* ---------- employee form ---------- */

function employeeForm(id: string | null): string {
  const e: FieldErrors = state.errors;
  const monthly = ed.payType === "MONTHLY";
  const derived = monthly && parseAmount(ed.monthlySalary) > 0 ? parseAmount(ed.monthlySalary) / MONTH_HOURS : 0;
  const owner = isOwner();
  const currentRole = ed.role;
  const isExistingTrusted = (currentRole === "ADMIN" || currentRole === "OWNER") && Boolean(id);
  const availableRoles = ROLE_IDS.filter((r) => owner || (r !== "ADMIN" && r !== "OWNER") || r === currentRole);
  const roleDisabled = !owner && isExistingTrusted;
  return `<form id="employeeForm" class="form" novalidate>
    <div class="row">
      <div class="field"><label for="eName">${t("Full Name")}</label><input id="eName" class="input" autocomplete="off" value="${esc(ed.fullName)}" data-bind="emp.fullName" ${invalid(e, "fullName")}>${errText(e, "fullName")}</div>
      <div class="field"><label for="ePhone">${t("Phone")}</label><input id="ePhone" class="input" type="tel" autocomplete="off" placeholder="+251 9XX XXX XXX" value="${esc(ed.phone)}" data-bind="emp.phone" ${invalid(e, "phone")}>${errText(e, "phone")}</div>
    </div>
    <div class="row">
      <div class="field"><label for="eEmail">${t("Email")} <span class="opt-label">${t("(optional)")}</span></label><input id="eEmail" class="input" type="email" autocomplete="off" value="${esc(ed.email)}" data-bind="emp.email" ${invalid(e, "email")}>${errText(e, "email")}</div>
      <div class="field"><label for="eHire">${t("Hire date")}</label><input id="eHire" class="input" type="date" max="${today()}" value="${esc(ed.hireDate)}" data-bind="emp.hireDate"></div>
    </div>
    <div class="row">
      <div class="field"><label for="eRole">${t("Role")}</label><select id="eRole" class="input" data-bind="emp.role" ${roleDisabled ? "disabled" : ""}>${availableRoles.map((r) => `<option value="${r}" ${ed.role === r ? "selected" : ""}>${esc(roleName(r))}</option>`).join("")}</select></div>
      <div class="field"><label for="eBranch">${t("Branch Assignment")}</label><select id="eBranch" class="input" data-bind="emp.branchId">${BRANCHES.map((b) => `<option value="${b.id}" ${ed.branchId === b.id ? "selected" : ""}>${esc(tk(b.nameKey))}</option>`).join("")}</select></div>
    </div>
    <div class="field"><span class="label" id="payLbl">${t("Pay basis")}</span>
      <div class="seg" role="group" aria-labelledby="payLbl">
        <button type="button" data-action="emp-pay" data-value="HOURLY" aria-pressed="${!monthly}">${t("Hourly wage")}</button>
        <button type="button" data-action="emp-pay" data-value="MONTHLY" aria-pressed="${monthly}">${t("Monthly salary")}</button></div></div>
    <div class="row">
      ${monthly ? `<div class="field"><label for="eSalary">${t("Monthly salary")}</label>
          <div class="affix"><span>ETB</span><input id="eSalary" class="input num-in" inputmode="decimal" value="${esc(ed.monthlySalary)}" data-bind="emp.monthlySalary" ${invalid(e, "pay")}></div>
          <p class="hint" id="derivedRate">${derived ? t("Overtime hourly rate: {x} (salary ÷ 208 h)", { x: money(derived, 2) }) : t("Overtime uses salary ÷ 208 hours.")}</p>${errText(e, "pay")}</div>`
        : `<div class="field"><label for="eRate">${t("Hourly rate")}</label>
          <div class="affix"><span>ETB</span><input id="eRate" class="input num-in" inputmode="decimal" value="${esc(ed.hourlyRate)}" data-bind="emp.hourlyRate" ${invalid(e, "pay")}></div>${errText(e, "pay")}</div>`}
      <div class="field"><span class="label" id="stLbl">${t("Employment Status")}</span>
        <div class="seg" role="group" aria-labelledby="stLbl">
          <button type="button" data-action="emp-status" data-value="ACTIVE" aria-pressed="${ed.status === "ACTIVE"}">${t("Active")}</button>
          <button type="button" data-action="emp-status" data-value="INACTIVE" aria-pressed="${ed.status === "INACTIVE"}">${t("Inactive")}</button></div></div>
    </div>
    <div class="row">
      <div class="field"><label for="ePin">${t("Terminal / Waiter PIN (4–6 digits)")} <span class="opt-label">${t("(optional)")}</span></label><input id="ePin" class="input mono" type="password" inputmode="numeric" maxlength="6" autocomplete="off" placeholder="••••" value="${esc(ed.pin)}" data-bind="emp.pin"></div>
    </div>
    <div class="modal-foot">
      <small class="stamp">${icon("user")} ${t("Saved by {name} ({id})", { name: esc(user().fullName), id: esc(user().id) })}</small>
      <div class="form-actions"><button type="button" class="btn" data-action="modal-close">${t("Cancel")}</button>
        <button type="submit" class="btn primary">${icon("check")} ${id ? t("Save changes") : t("Add employee")}</button></div>
    </div>
  </form>`;
}

const PHONE_RE = /^(\+251|0)\s?9\d{2}\s?\d{3}\s?\d{3}$|^(\+251|0)\s?7\d{2}\s?\d{3}\s?\d{3}$/;

export function submitEmployee(): void {
  const m = state.modal;
  if (!m || m.kind !== "employee") return;
  const errors: FieldErrors = {};
  if (ed.fullName.trim().split(/\s+/).length < 2) errors.fullName = t("Enter first and last name.");
  if (!PHONE_RE.test(ed.phone.trim())) errors.phone = t("Use an Ethiopian mobile number, e.g. +251 911 234 567.");
  if (ed.email.trim() && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(ed.email.trim())) errors.email = t("That email address does not look right.");
  const salary = parseAmount(ed.monthlySalary);
  const rate = parseAmount(ed.hourlyRate);
  if (ed.payType === "MONTHLY" ? !(salary > 0) : !(rate > 0)) errors.pay = t("Enter an amount above 0.");
  if (showErrors(errors, ["fullName", "phone", "email", "pay"])) return;
  const data: Omit<EmployeeProfile, "id"> = {
    fullName: ed.fullName.trim().replace(/\s+/g, " "), phone: ed.phone.trim(), email: ed.email.trim(), role: ed.role, branchId: ed.branchId,
    payType: ed.payType, hourlyRate: ed.payType === "MONTHLY" ? Math.round((salary / MONTH_HOURS) * 100) / 100 : rate,
    monthlySalary: ed.payType === "MONTHLY" ? salary : undefined, hireDate: ed.hireDate || today(), status: ed.status,
    pin: ed.pin.trim() || undefined,
  };
  const before = m.id ? { ...(employee(m.id) as EmployeeProfile) } : null;
  const saved = saveEmployee(data, m.id);
  closeModal();
  rerender();
  toast(before ? t("{name} updated · by {by}", { name: saved.fullName, by: user().fullName }) : t("{name} added as {id} · by {by}", { name: saved.fullName, id: saved.id, by: user().fullName }), () => {
    if (before) { const { id: _id, ...rest } = before; saveEmployee(rest, saved.id); }
    else undoHire(saved);
    rerender();
  });
}

/* ---------- profile ---------- */

function profile(id: string): string {
  const e = employee(id);
  if (!e) return "";
  const p = payslip(e, today().slice(0, 7));
  const pu = punctuality(e.id);
  const r = latestRating(e.id);
  const next = Array.from({ length: 7 }, (_, i) => addDays(today(), i));
  const logs = db.logs.filter((l) => l.employeeId === e.id).slice(0, 3);
  const onClock = db.attendance.find((a) => a.employeeId === e.id && a.shiftDate === today());
  return `<div class="profile">
    <div class="pf-head">${avatar(e.id, "lg")}<div><h3>${esc(e.fullName)}</h3>
      <p>${esc(roleName(e.role))} · <span class="staff-id">${esc(e.id)}</span> · ${e.status === "ACTIVE" ? pill("good", t("Active")) : pill("muted", t("Inactive"))}</p></div></div>
    <dl class="pf-grid">
      <div><dt>${t("Phone")}</dt><dd><a href="tel:${esc(e.phone.replace(/\s/g, ""))}">${esc(e.phone)}</a></dd></div>
      <div><dt>${t("Email")}</dt><dd>${esc(e.email || "—")}</dd></div>
      <div><dt>${t("Branch Assignment")}</dt><dd>${esc(tk(`branch.${e.branchId}`))}</dd></div>
      <div><dt>${t("Hire date")}</dt><dd>${esc(fmtDay(e.hireDate))} ${e.hireDate.slice(0, 4)}</dd></div>
      <div><dt>${t("Base wage / salary")}</dt><dd>${payLabel(e)}</dd></div>
    </dl>
    <div class="pf-stats">
      <div><span>${t("Hours this month")}</span><strong>${fmtH(p.regularHours + p.overtimeHours)}</strong></div>
      <div><span>${t("Overtime")}</span><strong>${fmtH(p.overtimeHours)}</strong></div>
      <div><span>${t("Net pay so far")}</span><strong>${money(p.netPay, 0)}</strong></div>
      <div><span>${t("On time")}</span><strong class="${pu.pct < 80 ? "warn-text" : ""}">${Math.round(pu.pct)}%</strong></div>
      <div><span>${t("Rating")}</span><strong>${r ? stars(r) : "—"}</strong></div>
    </div>
    ${onClock && onClock.status !== "SCHEDULED" ? `<p class="meta">${t("Today")}: ${onClock.status === "ABSENT" ? t("Absent") : `${t("worked {h}", { h: fmtH(workedHours(onClock)) })}`}</p>` : ""}
    <h4>${t("Next 7 days")}</h4>
    <div class="pf-week">${next.map((d) => { const s = entryFor(e.id, d); return `<div class="pf-day ${s ? "" : "off"}"><small>${esc(weekdayName(parseDay(d).getDay()))}</small>
      ${s ? `<span class="shift-chip" style="--shift:${SHIFT_COLOR[s.shift]}">${esc(tk(`shift.${s.shift}`))}</span><small class="mono">${SHIFTS[s.shift].start}</small>` : `<span class="meta">${t("Off")}</span>`}</div>`; }).join("")}</div>
    <h4>${t("Recent log entries")}</h4>
    ${logs.length ? `<ul class="log-list compact">${logs.map((l) => logItem(l, false)).join("")}</ul>` : `<p class="meta">${t("No entries yet")}</p>`}
    <div class="modal-foot"><span></span><div class="form-actions">
      <button type="button" class="btn" data-action="profile-leave" data-value="${e.id}">${icon("calendar")} ${t("Request leave")}</button>
      <button type="button" class="btn" data-action="profile-log" data-value="${e.id}">${icon("star")} ${t("New entry")}</button>
      <button type="button" class="btn primary" data-action="profile-edit" data-value="${e.id}">${icon("edit")} ${t("Edit")}</button></div></div>
  </div>`;
}

/* ---------- performance entry ---------- */

function logForm(): string {
  const e: FieldErrors = state.errors;
  const staff = db.employees.filter((x) => x.branchId === state.branch && x.status === "ACTIVE");
  const isReview = ld.type === "REVIEW";
  const severityApplies = ld.type !== "" && ld.type !== "REVIEW" && ld.type !== "COMMENDATION";
  return `<form id="logForm" class="form" novalidate>
    <div class="field"><label for="lEmp">${t("Employee")}</label>
      <select id="lEmp" class="input" data-bind="log.employeeId" ${invalid(e, "employee")}><option value="">${t("Choose…")}</option>${staff.map((s) =>
        `<option value="${s.id}" ${ld.employeeId === s.id ? "selected" : ""}>${esc(s.fullName)} · ${esc(roleName(s.role))}</option>`).join("")}</select>${errText(e, "employee")}</div>
    <div class="field"><span class="label" id="lTypeLbl">${t("Type")}</span>
      <div class="reason-grid" role="group" aria-labelledby="lTypeLbl">${LOG_IDS.map((l) =>
        `<button type="button" class="reason-opt" data-action="log-kind" data-value="${l}" aria-pressed="${ld.type === l}">${dot(LOG_COLOR[l])}${esc(tk(`log.${l}`))}</button>`).join("")}</div>${errText(e, "type")}</div>
    ${isReview ? `<div class="field"><span class="label" id="lRateLbl">${t("Rating")}</span>
      <div class="rate-pick" role="radiogroup" aria-labelledby="lRateLbl">${[1, 2, 3, 4, 5].map((n) =>
        `<button type="button" role="radio" class="${n <= ld.rating ? "on" : ""}" aria-checked="${ld.rating === n}" data-action="log-rate" data-value="${n}" aria-label="${t("{n} of 5", { n })}">★</button>`).join("")}</div>${errText(e, "rating")}</div>` : ""}
    ${severityApplies ? `<div class="field"><span class="label" id="lSevLbl">${t("Severity")}</span>
      <div class="seg" role="group" aria-labelledby="lSevLbl">${(["LOW", "MEDIUM", "HIGH"] as const).map((s) =>
        `<button type="button" data-action="log-sev" data-value="${s}" aria-pressed="${ld.severity === s}">${esc(tk(`sev.${s}`))}</button>`).join("")}</div></div>` : ""}
    ${ld.type === "VOID_INCIDENT" ? `<div class="field"><label for="lRef">${t("Ticket number")} <span class="opt-label">${t("(optional)")}</span></label>
      <input id="lRef" class="input" autocomplete="off" placeholder="T-52144" value="${esc(ld.reference)}" data-bind="log.reference"></div>` : ""}
    <div class="field"><label for="lNote">${t("Note")}</label>
      <textarea id="lNote" class="input" rows="3" placeholder="${t("What happened, or what went well?")}" data-bind="log.note" ${invalid(e, "note")}>${esc(ld.note)}</textarea>${errText(e, "note")}</div>
    <div class="modal-foot">
      <small class="stamp">${icon("user")} ${t("Will be logged by {name} ({id})", { name: esc(user().fullName), id: esc(user().id) })}</small>
      <div class="form-actions"><button type="button" class="btn" data-action="modal-close">${t("Cancel")}</button>
        <button type="submit" class="btn primary">${icon("check")} ${t("Save entry")}</button></div>
    </div>
  </form>`;
}

export function submitLog(): void {
  const errors: FieldErrors = {};
  if (!ld.employeeId) errors.employee = t("Choose the employee.");
  if (!ld.type) errors.type = t("Choose the type of entry.");
  if (ld.type === "REVIEW" && !ld.rating) errors.rating = t("Give a rating from 1 to 5.");
  if (ld.note.trim().length < 5) errors.note = t("Write a short note.");
  if (showErrors(errors, ["employee", "type", "rating", "note"]) || !ld.type) {
    if (errors.type && !errors.employee) $<HTMLElement>('[data-action="log-kind"]')?.focus();
    return;
  }
  const rec = addLog({
    employeeId: ld.employeeId, type: ld.type, severity: ld.type === "REVIEW" || ld.type === "COMMENDATION" ? "LOW" : ld.severity, note: ld.note.trim(),
    rating: ld.type === "REVIEW" ? ld.rating : undefined, source: "HR", reference: ld.reference.trim() || undefined,
  });
  closeModal();
  rerender();
  toast(t("{type} logged for {name} · by {by}", { type: tk(`log.${rec.type}`), name: employee(rec.employeeId)?.fullName ?? "", by: user().fullName }), () => { removeLog(rec.id); rerender(); });
}

/* ---------- absent ---------- */

function absentForm(id: string): string {
  const a = db.attendance.find((x) => x.id === id);
  return `<form id="absentForm" class="form" novalidate>
    <p class="modal-summary">${a ? `<strong>${esc(a.employeeName)}</strong> · ${esc(tk(`shift.${a.shift}`))} ${esc(SHIFTS[a.shift].start)}–${esc(SHIFTS[a.shift].end)}` : ""}</p>
    <div class="field"><label for="abNote">${t("Reason")} <span class="opt-label">${t("(optional — adds an incident entry)")}</span></label>
      <textarea id="abNote" class="input" rows="2" placeholder="${t("e.g. called in sick, no call / no show")}" data-bind="absent.note">${esc(absentNote)}</textarea></div>
    <div class="modal-foot"><small class="stamp">${icon("user")} ${t("Will be logged by {name} ({id})", { name: esc(user().fullName), id: esc(user().id) })}</small>
      <div class="form-actions"><button type="button" class="btn" data-action="modal-close">${t("Cancel")}</button>
        <button type="submit" class="btn danger">${t("Mark absent")}</button></div></div>
  </form>`;
}

export function submitAbsent(): void {
  const m = state.modal;
  if (!m || m.kind !== "absent") return;
  const a0 = db.attendance.find((x) => x.id === m.id);
  if (!a0) return;
  const before = snapshot(a0);
  const newest = db.logs[0];
  const a = markAbsent(m.id, absentNote.trim());
  closeModal();
  if (!a) return;
  rerender();
  toast(t("{name} marked absent · by {by}", { name: a.employeeName, by: user().fullName }), () => {
    restoreAttendance(before);
    if (db.logs[0] && db.logs[0] !== newest) removeLog(db.logs[0].id);
    rerender();
  });
}

/* ---------- edit attendance ---------- */

function editAttendanceForm(id: string): string {
  const e: FieldErrors = state.errors;
  const a = db.attendance.find((x) => x.id === id);
  if (!a) return `<p class="meta">${t("Record not found")}</p>`;
  return `<form id="editAttendanceForm" class="form" novalidate>
    <p class="modal-summary"><strong>${esc(a.employeeName)}</strong> · ${esc(tk(`shift.${a.shift}`))} · ${esc(a.shiftDate)}</p>
    <div class="field"><span class="label" id="eaStLbl">${t("Status")}</span>
      <div class="seg" role="group" aria-labelledby="eaStLbl">
        <button type="button" data-action="ea-status" data-value="COMPLETED" aria-pressed="${ead.status === "COMPLETED"}">${t("Completed")}</button>
        <button type="button" data-action="ea-status" data-value="CLOCKED_IN" aria-pressed="${ead.status === "CLOCKED_IN"}">${t("On shift")}</button>
        <button type="button" data-action="ea-status" data-value="ABSENT" aria-pressed="${ead.status === "ABSENT"}">${t("Absent")}</button>
        <button type="button" data-action="ea-status" data-value="SCHEDULED" aria-pressed="${ead.status === "SCHEDULED"}">${t("Scheduled")}</button>
      </div>
    </div>
    ${ead.status !== "ABSENT" && ead.status !== "SCHEDULED" ? `
    <div class="row">
      <div class="field"><label for="eaIn">${t("Clock in")}</label><input id="eaIn" class="input" type="time" value="${esc(ead.clockIn)}" data-bind="ea.clockIn" ${invalid(e, "clockIn")}>${errText(e, "clockIn")}</div>
      ${ead.status === "COMPLETED" ? `<div class="field"><label for="eaOut">${t("Clock out")}</label><input id="eaOut" class="input" type="time" value="${esc(ead.clockOut)}" data-bind="ea.clockOut" ${invalid(e, "clockOut")}>${errText(e, "clockOut")}</div>` : ""}
    </div>
    <div class="field"><label for="eaBreak">${t("Break time (minutes)")}</label><input id="eaBreak" class="input num-in" type="number" min="0" max="240" value="${esc(ead.breakMinutes)}" data-bind="ea.breakMinutes"></div>
    ` : ""}
    <div class="field"><label for="eaReason">${t("Reason for correction")}</label><input id="eaReason" class="input" autocomplete="off" placeholder="${t("e.g. forgot to clock out, adjusted time")}" value="${esc(ead.reason)}" data-bind="ea.reason" ${invalid(e, "reason")}>${errText(e, "reason")}</div>
    <div class="modal-foot">
      <small class="stamp">${icon("user")} ${t("Saved by {name} ({id})", { name: esc(user().fullName), id: esc(user().id) })}</small>
      <div class="form-actions"><button type="button" class="btn" data-action="modal-close">${t("Cancel")}</button>
        <button type="submit" class="btn primary">${icon("check")} ${t("Save correction")}</button></div>
    </div>
  </form>`;
}

export function submitEditAttendance(): void {
  const m = state.modal;
  if (!m || m.kind !== "edit-attendance") return;
  const a0 = db.attendance.find((x) => x.id === m.id);
  if (!a0) return;
  const errors: FieldErrors = {};
  if (!ead.reason.trim()) errors.reason = t("Enter a reason for this correction.");
  if (ead.status === "COMPLETED" || ead.status === "CLOCKED_IN") {
    if (!ead.clockIn) errors.clockIn = t("Enter a clock-in time.");
    if (ead.status === "COMPLETED" && !ead.clockOut) errors.clockOut = t("Enter a clock-out time.");
    if (ead.clockIn && ead.clockOut && ead.clockOut <= ead.clockIn) errors.clockOut = t("Clock-out must be after clock-in.");
  }
  if (showErrors(errors, ["reason", "clockIn", "clockOut"])) return;

  const day = a0.shiftDate;
  const ciIso = ead.clockIn ? at(day, ead.clockIn) : "";
  const coIso = ead.status === "COMPLETED" && ead.clockOut ? at(day, ead.clockOut) : null;
  const bm = Number(ead.breakMinutes) || 0;
  const breaks = bm > 0 && ead.clockIn ? [{ start: at(day, ead.clockIn, 120), end: at(day, ead.clockIn, 120 + bm) }] : [];

  const before = snapshot(a0);
  editAttendanceRecord(a0.id, {
    clockIn: ciIso, clockOut: coIso, breaks, status: ead.status, reason: ead.reason.trim(),
  });
  closeModal();
  rerender();
  toast(t("Attendance corrected for {name}", { name: a0.employeeName }), () => {
    restoreAttendance(before);
    rerender();
  });
}

/* ---------- add / unscheduled attendance ---------- */

function addAttendanceForm(): string {
  const e: FieldErrors = state.errors;
  const availableStaff = db.employees.filter((x) => x.branchId === state.branch && x.status === "ACTIVE");
  return `<form id="addAttendanceForm" class="form" novalidate>
    <div class="field"><label for="aaEmp">${t("Employee")}</label>
      <select id="aaEmp" class="input" data-bind="aa.employeeId" ${invalid(e, "employee")}>
        <option value="">${t("Choose…")}</option>
        ${availableStaff.map((s) => `<option value="${s.id}" ${aad.employeeId === s.id ? "selected" : ""}>${esc(s.fullName)} · ${esc(roleName(s.role))}</option>`).join("")}
      </select>${errText(e, "employee")}
    </div>
    <div class="row">
      <div class="field"><label for="aaDate">${t("Date")}</label><input id="aaDate" class="input" type="date" max="${today()}" value="${esc(aad.date)}" data-bind="aa.date"></div>
      <div class="field"><label for="aaShift">${t("Shift")}</label>
        <select id="aaShift" class="input" data-bind="aa.shift">
          ${SHIFT_IDS.map((s) => `<option value="${s}" ${aad.shift === s ? "selected" : ""}>${esc(tk(`shift.${s}`))} (${SHIFTS[s].start}–${SHIFTS[s].end})</option>`).join("")}
        </select>
      </div>
    </div>
    ${aad.isToday ? `
    <div class="field"><span class="label" id="aaModeLbl">${t("Action")}</span>
      <div class="seg" role="group" aria-labelledby="aaModeLbl">
        <button type="button" data-action="aa-live" data-value="1" aria-pressed="${aad.liveClockIn}">${t("Clock in now (live)")}</button>
        <button type="button" data-action="aa-live" data-value="0" aria-pressed="${!aad.liveClockIn}">${t("Enter custom times")}</button>
      </div>
    </div>
    ` : ""}
    ${!aad.isToday || !aad.liveClockIn ? `
    <div class="row">
      <div class="field"><label for="aaIn">${t("Clock in")}</label><input id="aaIn" class="input" type="time" value="${esc(aad.clockIn)}" data-bind="aa.clockIn" ${invalid(e, "clockIn")}>${errText(e, "clockIn")}</div>
      <div class="field"><label for="aaOut">${t("Clock out")}</label><input id="aaOut" class="input" type="time" value="${esc(aad.clockOut)}" data-bind="aa.clockOut" ${invalid(e, "clockOut")}>${errText(e, "clockOut")}</div>
    </div>
    <div class="field"><label for="aaBreak">${t("Break time (minutes)")}</label><input id="aaBreak" class="input num-in" type="number" min="0" max="240" value="${esc(aad.breakMinutes)}" data-bind="aa.breakMinutes"></div>
    <div class="field"><label for="aaReason">${t("Reason / note")}</label><input id="aaReason" class="input" autocomplete="off" placeholder="${t("e.g. covering shift, walk-in")}" value="${esc(aad.reason)}" data-bind="aa.reason" ${invalid(e, "reason")}>${errText(e, "reason")}</div>
    ` : ""}
    <div class="modal-foot">
      <small class="stamp">${icon("user")} ${t("Saved by {name} ({id})", { name: esc(user().fullName), id: esc(user().id) })}</small>
      <div class="form-actions"><button type="button" class="btn" data-action="modal-close">${t("Cancel")}</button>
        <button type="submit" class="btn primary">${icon("check")} ${aad.isToday && aad.liveClockIn ? t("Clock in staff") : t("Record attendance")}</button></div>
    </div>
  </form>`;
}

export function submitAddAttendance(): void {
  const m = state.modal;
  if (!m || m.kind !== "add-attendance") return;
  const errors: FieldErrors = {};
  if (!aad.employeeId) errors.employee = t("Choose an employee.");
  if (!aad.isToday || !aad.liveClockIn) {
    if (!aad.clockIn) errors.clockIn = t("Enter a clock-in time.");
    if (aad.clockIn && aad.clockOut && aad.clockOut <= aad.clockIn) errors.clockOut = t("Clock-out must be after clock-in.");
    if (!aad.reason.trim()) errors.reason = t("Enter a reason or note.");
  }
  if (showErrors(errors, ["employee", "clockIn", "clockOut", "reason"])) return;

  const emp = employee(aad.employeeId);
  const empName = emp?.fullName ?? aad.employeeId;

  if (aad.isToday && aad.liveClockIn) {
    unscheduledAttendanceRecord(aad.employeeId, aad.shift);
    closeModal();
    rerender();
    toast(t("{name} clocked in for {shift}", { name: empName, shift: tk(`shift.${aad.shift}`) }));
  } else {
    const day = aad.date;
    const ciIso = at(day, aad.clockIn);
    const coIso = aad.clockOut ? at(day, aad.clockOut) : null;
    const bm = Number(aad.breakMinutes) || 0;
    const breaks = bm > 0 ? [{ start: at(day, aad.clockIn, 120), end: at(day, aad.clockIn, 120 + bm) }] : [];
    manualAttendanceRecord({
      employeeId: aad.employeeId, date: day, shift: aad.shift, clockIn: ciIso, clockOut: coIso,
      breaks, reason: aad.reason.trim(),
    });
    closeModal();
    rerender();
    toast(t("Attendance logged for {name}", { name: empName }));
  }
}

/* ---------- leave request form ---------- */

function leaveForm(lockedEmpId: string | null): string {
  const e: FieldErrors = state.errors;
  const staff = db.employees.filter((x) => x.branchId === state.branch && x.status === "ACTIVE");
  return `<form id="leaveForm" class="form" novalidate>
    <div class="field"><label for="lvEmp">${t("Employee")}</label>
      ${lockedEmpId
        ? `<input class="input" type="text" readonly value="${esc(employee(lockedEmpId)?.fullName ?? lockedEmpId)}">`
        : `<select id="lvEmp" class="input" data-bind="lv.employeeId" ${invalid(e, "employee")}>
            <option value="">${t("Choose…")}</option>
            ${staff.map((s) => `<option value="${s.id}" ${lvd.employeeId === s.id ? "selected" : ""}>${esc(s.fullName)} · ${esc(roleName(s.role))}</option>`).join("")}
          </select>${errText(e, "employee")}`}
    </div>
    <div class="field"><label for="lvType">${t("Leave Type")}</label>
      <select id="lvType" class="input" data-bind="lv.leaveType">
        ${LEAVE_TYPE_IDS.map((lt) => `<option value="${lt}" ${lvd.leaveType === lt ? "selected" : ""}>${esc(tk(`leave.${lt}`))}</option>`).join("")}
      </select>
    </div>
    <div class="row">
      <div class="field"><label for="lvStart">${t("Start date")}</label>
        <input id="lvStart" class="input" type="date" value="${esc(lvd.startDate)}" data-bind="lv.startDate" ${invalid(e, "startDate")}>
        ${errText(e, "startDate")}
      </div>
      <div class="field"><label for="lvEnd">${t("End date")}</label>
        <input id="lvEnd" class="input" type="date" value="${esc(lvd.endDate)}" data-bind="lv.endDate" ${invalid(e, "endDate")}>
        ${errText(e, "endDate")}
      </div>
    </div>
    <div class="field">
      <label class="check-label" style="display:flex;align-items:center;gap:8px;cursor:pointer">
        <input type="checkbox" id="lvPaid" ${lvd.isPaid ? "checked" : ""} data-action="lv-paid">
        <span>${t("Paid leave")}</span>
      </label>
    </div>
    <div class="field"><label for="lvReason">${t("Reason / Notes")}</label>
      <textarea id="lvReason" class="input" rows="3" placeholder="${t("Reason for leave request")}" data-bind="lv.reason">${esc(lvd.reason)}</textarea>
    </div>
    <div class="modal-foot">
      <small class="stamp">${icon("user")} ${t("Requested by {name} ({id})", { name: esc(user().fullName), id: esc(user().id) })}</small>
      <div class="form-actions">
        <button type="button" class="btn" data-action="modal-close">${t("Cancel")}</button>
        <button type="submit" class="btn primary">${icon("check")} ${t("Submit request")}</button>
      </div>
    </div>
  </form>`;
}

export function submitLeave(): void {
  const errors: FieldErrors = {};
  if (!lvd.employeeId) errors.employee = t("Choose an employee.");
  if (!lvd.startDate) errors.startDate = t("Enter a start date.");
  if (!lvd.endDate) errors.endDate = t("Enter an end date.");
  if (lvd.startDate && lvd.endDate && lvd.endDate < lvd.startDate) {
    errors.endDate = t("End date cannot be before start date.");
  }
  if (showErrors(errors, ["employee", "startDate", "endDate"])) return;

  const emp = employee(lvd.employeeId);
  const empName = emp?.fullName ?? lvd.employeeId;
  requestLeaveRecord({
    employeeId: lvd.employeeId,
    leaveType: lvd.leaveType,
    startDate: lvd.startDate,
    endDate: lvd.endDate,
    isPaid: lvd.isPaid,
    reason: lvd.reason.trim(),
  });
  closeModal();
  rerender();
  toast(t("Leave requested for {name}", { name: empName }));
}

/* ---------- frame ---------- */

export function renderModal(): void {
  const root = $("#modalRoot");
  const m = state.modal;
  if (!root) return;
  if (!m) { root.innerHTML = ""; return; }
  const title = m.kind === "employee" ? (m.id ? t("Edit employee") : t("Add employee"))
    : m.kind === "profile" ? t("Employee profile") : m.kind === "log" ? t("New performance entry")
    : m.kind === "edit-attendance" ? t("Edit attendance")
    : m.kind === "add-attendance" ? t("Add / Clock in staff")
    : m.kind === "leave" ? t("Request leave")
    : t("Mark absent");
  const body = m.kind === "employee" ? employeeForm(m.id)
    : m.kind === "profile" ? profile(m.id)
    : m.kind === "log" ? logForm()
    : m.kind === "edit-attendance" ? editAttendanceForm(m.id)
    : m.kind === "add-attendance" ? addAttendanceForm()
    : m.kind === "leave" ? leaveForm(m.employeeId)
    : absentForm(m.id);
  root.innerHTML = `<div class="modal-backdrop" data-action="modal-close"></div>
    <div class="modal ${m.kind === "profile" ? "wide" : ""}" role="dialog" aria-modal="true" aria-labelledby="modalTitle">
      <div class="modal-head"><h2 id="modalTitle">${title}</h2>
        <button type="button" class="btn icon-btn ghost" data-action="modal-close" aria-label="${t("Close")}">${icon("x")}</button></div>
      ${body}
    </div>`;
  document.body.classList.add("modal-open");
  const first = m.kind === "employee" ? "#eName"
    : m.kind === "log" ? (ld.employeeId ? '[data-action="log-kind"]' : "#lEmp")
    : m.kind === "absent" ? "#abNote"
    : m.kind === "edit-attendance" ? '[data-action="ea-status"]'
    : m.kind === "add-attendance" ? "#aaEmp"
    : m.kind === "leave" ? (m.employeeId ? "#lvType" : "#lvEmp")
    : '[data-action="profile-edit"]';
  $<HTMLElement>(first)?.focus();
}

export function onModalInput(scope: string, key: string, value: string): void {
  if (scope === "emp") {
    if (key === "role") { if (isRole(value)) { ed.role = value; renderModal(); $<HTMLElement>("#eRole")?.focus(); } return; }
    if (key in ed) (ed as unknown as Record<string, string>)[key] = value;
    const errKey = key === "hourlyRate" || key === "monthlySalary" ? "pay" : key;
    clearErrors([errKey]);
    if (key === "monthlySalary") {
      const hint = $("#derivedRate");
      const v = parseAmount(value);
      if (hint) hint.textContent = v > 0 ? t("Overtime hourly rate: {x} (salary ÷ 208 h)", { x: money(v / MONTH_HOURS, 2) }) : t("Overtime uses salary ÷ 208 hours.");
    }
  } else if (scope === "log") {
    if (key === "employeeId") { ld.employeeId = value; clearErrors(["employee"]); }
    else if (key === "note") { ld.note = value; clearErrors(["note"]); }
    else if (key === "reference") ld.reference = value;
  } else if (scope === "absent") absentNote = value;
  else if (scope === "ea") {
    if (key in ead) (ead as unknown as Record<string, string>)[key] = value;
    clearErrors([key]);
  } else if (scope === "aa") {
    if (key === "date") {
      aad.date = value;
      aad.isToday = value === today();
      if (!aad.isToday) aad.liveClockIn = false;
      renderModal();
    } else if (key === "shift" && isShift(value)) {
      aad.shift = value;
      aad.clockIn = SHIFTS[value].start;
      renderModal();
    } else {
      if (key in aad) (aad as unknown as Record<string, string>)[key] = value;
      clearErrors([key]);
    }
  } else if (scope === "lv") {
    if (key === "employeeId") { lvd.employeeId = value; clearErrors(["employee"]); }
    else if (key === "leaveType" && isLeaveType(value)) {
      lvd.leaveType = value;
      lvd.isPaid = value !== "UNPAID";
      renderModal();
    }
    else if (key === "startDate") { lvd.startDate = value; clearErrors(["startDate"]); }
    else if (key === "endDate") { lvd.endDate = value; clearErrors(["endDate"]); }
    else if (key === "reason") lvd.reason = value;
  }
}

export const modalActions: ActionMap = {
  "modal-close": () => closeModal(),
  "profile-leave": (el) => { const keep = opener; openModal({ kind: "leave", employeeId: el.dataset.value ?? null }, keep ?? el); },
  "lv-paid": (el) => { lvd.isPaid = (el as HTMLInputElement).checked; },
  "ea-status": (el) => {
    const v = el.dataset.value as EditAttDraft["status"];
    if (v) { ead.status = v; renderModal(); }
  },
  "aa-live": (el) => {
    aad.liveClockIn = el.dataset.value === "1";
    renderModal();
  },
  "emp-pay": (el) => { ed.payType = el.dataset.value === "MONTHLY" ? "MONTHLY" : "HOURLY"; clearErrors(["pay"]); renderModal(); $<HTMLElement>(`[data-action="emp-pay"][data-value="${ed.payType}"]`)?.focus(); },
  "emp-status": (el) => { ed.status = el.dataset.value === "INACTIVE" ? "INACTIVE" : "ACTIVE"; $$<HTMLElement>('[data-action="emp-status"]').forEach((b) => b.setAttribute("aria-pressed", String(b === el))); },
  "profile-edit": (el) => { const keep = opener; openModal({ kind: "employee", id: el.dataset.value ?? null }, keep ?? el); },
  "profile-log": (el) => { const keep = opener; openModal({ kind: "log", employeeId: el.dataset.value ?? null }, keep ?? el); },
  "log-kind": (el) => {
    const v = el.dataset.value ?? "";
    if (!isLogType(v)) return;
    ld.type = v;
    clearErrors(["type"]);
    renderModal();
    $<HTMLElement>(`[data-action="log-kind"][data-value="${v}"]`)?.focus();
  },
  "log-rate": (el) => {
    ld.rating = Number(el.dataset.value) || 0;
    clearErrors(["rating"]);
    $$<HTMLElement>('[data-action="log-rate"]').forEach((b) => { b.setAttribute("aria-checked", String(b === el)); b.classList.toggle("on", Number(b.dataset.value) <= ld.rating); });
  },
  "log-sev": (el) => {
    const v = el.dataset.value;
    if (v === "LOW" || v === "MEDIUM" || v === "HIGH") ld.severity = v;
    $$<HTMLElement>('[data-action="log-sev"]').forEach((b) => b.setAttribute("aria-pressed", String(b === el)));
  },
};

/** Keep Tab inside the dialog and close on Escape. */
export function modalKeydown(e: KeyboardEvent): void {
  if (!state.modal) return;
  if (e.key === "Escape") { e.preventDefault(); closeModal(); return; }
  if (e.key !== "Tab") return;
  const box = $(".modal");
  if (!box) return;
  const items = $$<HTMLElement>('a[href], button:not([disabled]), input, select, textarea', box).filter((x) => x.offsetParent !== null);
  if (!items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
  else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
}
