"""HR & Staff (HR-main): employees, schedule, attendance, payroll, performance."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

from .. import services as s
from ..auth import hash_secret
from ..db import new_id, now_iso
from . import Db, Depends, Principal, branch_of, get_db, require

router = APIRouter(prefix="/hr", tags=["hr"])


class EmployeeIn(BaseModel):
    id: str | None = None                          # the HR app's own id, so a retry or undo hits the same person
    fullName: str
    role: str
    phone: str | None = None
    email: str | None = None
    branchId: str
    hireDate: str
    payType: Literal["HOURLY", "MONTHLY"]
    hourlyRate: float = 0
    monthlySalary: float | None = None
    pin: str | None = None
    status: Literal["ACTIVE", "INACTIVE"] | None = None


class ScheduleIn(BaseModel):
    employeeId: str
    date: str
    shift: Literal["MORNING", "DAY", "EVENING"]


class ClockIn(BaseModel):
    employeeId: str
    at: str | None = None


class LogIn(BaseModel):
    employeeId: str
    type: Literal["REVIEW", "COMMENDATION", "VOID_INCIDENT", "LATENESS", "WARNING", "INCIDENT"]
    rating: int | None = None
    severity: Literal["LOW", "MEDIUM", "HIGH"] = "LOW"
    note: str
    reference: str | None = None
    id: str | None = None


TRUSTED = {"ADMIN", "OWNER"}


def _guard_role(p: Principal, role: str) -> None:
    """Only the Owner can give someone System Admin or Owner rights (same rule as the Admin app)."""
    if role in TRUSTED and p.actor.role != "OWNER":
        raise s.Forbidden("only the Owner can give someone the System Admin or Owner role")


@router.get("/employees")
def employees(p: Principal = Depends(require("hr.view")), db: Db = Depends(get_db)):
    """HR-main EmployeeProfile[] — the same people as Admin's user accounts."""
    return db.all("""SELECT e.*, u.full_name, u.role_code, u.phone, u.email, u.home_branch_id, u.staff_code, u.is_active
                     FROM employee e JOIN app_user u ON u.id = e.user_id WHERE e.org_id = ? ORDER BY e.employee_no""", (p.actor.org_id,))


@router.post("/employees", status_code=201)
def hire(body: EmployeeIn, p: Principal = Depends(require("hr.staff_manage")), db: Db = Depends(get_db)):
    """Hiring creates the login account too (no password yet; PIN for terminals)."""
    _guard_role(p, body.role)
    with db.tx():
        if body.id and db.scalar("SELECT 1 FROM app_user WHERE id = ?", (body.id,)):
            return db.one("SELECT * FROM employee WHERE user_id = ?", (body.id,))
        uid = body.id or new_id("usr")
        n = int(db.scalar("SELECT count(*) FROM employee WHERE org_id = ?", (p.actor.org_id,))) + 1
        while db.scalar("SELECT 1 FROM employee WHERE org_id = ? AND employee_no = ?", (p.actor.org_id, f"EMP-{n:03d}")):
            n += 1
        db.insert("app_user", {"id": uid, "org_id": p.actor.org_id, "full_name": body.fullName, "role_code": body.role, "phone": body.phone,
                               "email": body.email, "home_branch_id": body.branchId, "initials": "".join(w[0] for w in body.fullName.split()[:2]).upper(),
                               "pin_hash": hash_secret(body.pin) if body.pin else None})
        db.insert("employee", {"user_id": uid, "org_id": p.actor.org_id, "employee_no": f"EMP-{n:03d}", "hire_date": body.hireDate,
                               "pay_type": body.payType, "hourly_rate": body.hourlyRate, "monthly_salary": body.monthlySalary})
        s.audit(db, p.actor, "HR", "employee.hire", "employee", uid, "Hired {name} as {role}", {"name": body.fullName, "role": body.role})
        return db.one("SELECT * FROM employee WHERE user_id = ?", (uid,))


@router.get("/schedule")
def schedule(week_start: str, p: Principal = Depends(require("hr.view", "hr.schedule_manage")), db: Db = Depends(get_db)):
    return db.all("""SELECT * FROM schedule_entry WHERE branch_id = ? AND work_date >= ? AND work_date < date(?, '+7 days')
                     AND status <> 'CANCELLED'""" if db.dialect == "sqlite" else
                  """SELECT * FROM schedule_entry WHERE branch_id = ? AND work_date >= ? AND work_date < CAST(? AS date) + 7
                     AND status <> 'CANCELLED'""", (branch_of(p), week_start, week_start))


@router.post("/schedule", status_code=201)
def plan(body: ScheduleIn, p: Principal = Depends(require("hr.schedule_manage")), db: Db = Depends(get_db)):
    with db.tx():
        sid = new_id("sch")
        db.insert("schedule_entry", {"id": sid, "org_id": p.actor.org_id, "branch_id": branch_of(p), "employee_id": body.employeeId,
                                     "work_date": body.date, "shift_code": body.shift, "status": "PUBLISHED", "created_by": p.actor.user_id})
        s.audit(db, p.actor, "HR", "schedule_entry.create", "schedule_entry", sid, "Scheduled {shift} on {date}", {"shift": body.shift, "date": body.date})
        return db.one("SELECT * FROM schedule_entry WHERE id = ?", (sid,))


@router.post("/attendance/clock-in")
def clock_in(body: ClockIn, p: Principal = Depends(require("hr.attendance_self", "hr.attendance_manage")), db: Db = Depends(get_db)):
    if body.employeeId != p.actor.user_id and "hr.attendance_manage" not in p.permissions:
        raise s.ServiceError("you can only clock yourself in")
    with db.tx():
        return s.clock_in(db, p.actor, body.employeeId, body.at, p.actor.device_id)


@router.post("/attendance/clock-out")
def clock_out(body: ClockIn, p: Principal = Depends(require("hr.attendance_self", "hr.attendance_manage")), db: Db = Depends(get_db)):
    if body.employeeId != p.actor.user_id and "hr.attendance_manage" not in p.permissions:
        raise s.ServiceError("you can only clock yourself out")
    with db.tx():
        return s.clock_out(db, p.actor, body.employeeId, body.at)


@router.post("/attendance/{aid}/breaks")
def break_toggle(aid: str, p: Principal = Depends(require("hr.attendance_self", "hr.attendance_manage")), db: Db = Depends(get_db)):
    with db.tx():
        open_b = db.one("SELECT id FROM attendance_break WHERE attendance_id = ? AND end_at IS NULL", (aid,))
        if open_b:
            db.update("attendance_break", {"id": open_b["id"]}, {"end_at": now_iso()})
        else:
            db.insert("attendance_break", {"id": new_id("brk"), "attendance_id": aid, "start_at": now_iso()})
        return db.all("SELECT * FROM attendance_break WHERE attendance_id = ? ORDER BY start_at", (aid,))


@router.get("/attendance")
def attendance(date: str, p: Principal = Depends(require("hr.view")), db: Db = Depends(get_db)):
    s.auto_mark_absent_overdue_shifts(db, p.actor.org_id)
    return db.all("SELECT * FROM attendance_record WHERE branch_id = ? AND work_date = ? ORDER BY scheduled_start", (branch_of(p), date))


@router.post("/payroll/{month}/calculate")
def calculate(month: str, branch: str | None = None, p: Principal = Depends(require("hr.payroll_run")), db: Db = Depends(get_db)):
    with db.tx():
        run = s.calculate_payroll(db, p.actor, month, branch)
        run["payslips"] = db.all("SELECT * FROM payslip WHERE payroll_run_id = ?", (run["id"],))
        return run


@router.post("/payroll/runs/{run_id}/approve")
def approve(run_id: str, p: Principal = Depends(require("hr.payroll_approve")), db: Db = Depends(get_db)):
    with db.tx():
        return s.approve_payroll(db, p.actor, run_id)


@router.post("/payroll/runs/{run_id}/pay")
def pay(run_id: str, account_id: str, p: Principal = Depends(require("fin.bill_pay")), db: Db = Depends(get_db)):
    with db.tx():
        return s.pay_payroll(db, p.actor, run_id, account_id)


@router.get("/performance-logs")
def logs(employee_id: str | None = None, p: Principal = Depends(require("hr.view", "hr.performance_log")), db: Db = Depends(get_db)):
    return db.all("""SELECT * FROM performance_log WHERE org_id = ? AND deleted_at IS NULL AND (CAST(? AS text) IS NULL OR employee_id = ?)
                     ORDER BY logged_at DESC""", (p.actor.org_id, employee_id, employee_id))


@router.post("/performance-logs", status_code=201)
def add_log(body: LogIn, p: Principal = Depends(require("hr.performance_log")), db: Db = Depends(get_db)):
    with db.tx():
        if body.id and db.scalar("SELECT 1 FROM performance_log WHERE id = ?", (body.id,)):   # retry, or undo of a delete
            db.update("performance_log", {"id": body.id}, {"deleted_at": None})
            return db.one("SELECT * FROM performance_log WHERE id = ?", (body.id,))
        lid = body.id or new_id("pl")
        db.insert("performance_log", {"id": lid, "org_id": p.actor.org_id, "employee_id": body.employeeId, "branch_id": p.actor.branch_id,
                                      "log_type": body.type, "rating": body.rating, "severity": body.severity, "note": body.note,
                                      "source": "MANAGER_MODULE" if p.actor.role == "BRANCH_MANAGER" else "HR",
                                      "ref_type": "external" if body.reference else None, "ref_id": body.reference, "logged_by": p.actor.user_id})
        s.audit(db, p.actor, "HR", "performance_log.create", "performance_log", lid, "{type} logged", {"type": body.type})
        return db.one("SELECT * FROM performance_log WHERE id = ?", (lid,))


# ---------- editing, schedule upsert, attendance corrections, payroll approve/reopen, log delete ----------

class StatusIn(BaseModel):
    status: Literal["ACTIVE", "INACTIVE"]


@router.put("/employees/{uid}")
def edit_employee(uid: str, body: EmployeeIn, p: Principal = Depends(require("hr.staff_manage")), db: Db = Depends(get_db)):
    with db.tx():
        u = s._get(db, "app_user", uid, p.actor.org_id)
        if body.role != u["role_code"]:
            _guard_role(p, body.role)
            if u["role_code"] in TRUSTED and p.actor.role != "OWNER":
                raise s.Forbidden("only the Owner can change a System Admin's or Owner's role")
        db.update("app_user", {"id": uid}, {"full_name": body.fullName, "role_code": body.role, "phone": body.phone, "email": body.email,
                                            "home_branch_id": body.branchId})
        if body.pin:
            db.update("app_user", {"id": uid}, {"pin_hash": hash_secret(body.pin), "failed_logins": 0, "locked_until": None})
        if body.status is not None:
            active = body.status == "ACTIVE"
            if bool(u["is_active"]) != active:
                if uid == p.actor.user_id:
                    raise s.ServiceError("you can't deactivate yourself")
                if u["role_code"] in TRUSTED and p.actor.role != "OWNER":
                    raise s.Forbidden("only the Owner can deactivate a System Admin or Owner")
                db.update("app_user", {"id": uid}, {"is_active": active})
                if db.scalar("SELECT 1 FROM employee WHERE user_id = ?", (uid,)):
                    db.update("employee", {"user_id": uid}, {"status": body.status, "termination_date": None if active else s.business_date()})
                if not active:
                    db.execute("UPDATE schedule_entry SET status = 'CANCELLED' WHERE employee_id = ? AND work_date > ? AND status <> 'CANCELLED'",
                               (uid, s.business_date()))
                    db.execute("UPDATE auth_session SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL", (now_iso(), uid))
                s.audit(db, p.actor, "HR", f"employee.{'reactivate' if active else 'deactivate'}", "employee", uid, "{name} {status}",
                        {"name": u["full_name"], "status": body.status})
        pay = {"hire_date": body.hireDate, "pay_type": body.payType, "hourly_rate": body.hourlyRate,
               "monthly_salary": body.monthlySalary if body.payType == "MONTHLY" else None}
        if db.scalar("SELECT 1 FROM employee WHERE user_id = ?", (uid,)):
            db.update("employee", {"user_id": uid}, pay)
        else:                                       # an account made in Admin gets its HR record here
            n = int(db.scalar("SELECT count(*) FROM employee WHERE org_id = ?", (p.actor.org_id,))) + 1
            while db.scalar("SELECT 1 FROM employee WHERE org_id = ? AND employee_no = ?", (p.actor.org_id, f"EMP-{n:03d}")):
                n += 1
            db.insert("employee", {"user_id": uid, "org_id": p.actor.org_id, "employee_no": f"EMP-{n:03d}", **pay})
        s.audit(db, p.actor, "HR", "employee.update", "employee", uid, "Updated {name}", {"name": body.fullName})
        return db.one("SELECT * FROM employee WHERE user_id = ?", (uid,))


@router.put("/employees/{uid}/status")
def set_status(uid: str, body: StatusIn, p: Principal = Depends(require("hr.staff_manage")), db: Db = Depends(get_db)):
    """Deactivating also blocks the login and cancels future shifts; reactivating restores the login."""
    with db.tx():
        u = s._get(db, "app_user", uid, p.actor.org_id)
        if uid == p.actor.user_id:
            raise s.ServiceError("you can't deactivate yourself")
        if u["role_code"] in TRUSTED and p.actor.role != "OWNER":
            raise s.Forbidden("only the Owner can deactivate a System Admin or Owner")
        active = body.status == "ACTIVE"
        db.update("app_user", {"id": uid}, {"is_active": active})
        if db.scalar("SELECT 1 FROM employee WHERE user_id = ?", (uid,)):
            db.update("employee", {"user_id": uid}, {"status": body.status, "termination_date": None if active else s.business_date()})
        if not active:
            db.execute("UPDATE schedule_entry SET status = 'CANCELLED' WHERE employee_id = ? AND work_date > ? AND status <> 'CANCELLED'",
                       (uid, s.business_date()))
            db.execute("UPDATE auth_session SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL", (now_iso(), uid))
        s.audit(db, p.actor, "HR", f"employee.{'reactivate' if active else 'deactivate'}", "employee", uid, "{name} {status}",
                {"name": u["full_name"], "status": body.status})
        return {"id": uid, "status": body.status}


def _ensure_employee(db: Db, user_id: str, org_id: str) -> None:
    if not db.scalar("SELECT 1 FROM employee WHERE user_id = ?", (user_id,)):
        u = db.one("SELECT * FROM app_user WHERE id = ? AND org_id = ?", (user_id, org_id))
        if not u:
            return
        if u["role_code"] == "OWNER":
            raise s.Invalid("the Owner is not on the staff schedule or payroll")
        hourly = (u.get("role_code") or "") in ("SALES_STAFF", "KITCHEN_STAFF", "WAITER")
        db.insert("employee", {                         # pay starts at 0: HR sets the real pay in the Staff directory
            "user_id": user_id, "org_id": org_id, "employee_no": u.get("staff_code") or f"EMP-{user_id}",
            "hire_date": str(u.get("created_at") or s.business_date())[:10],
            "pay_type": "HOURLY" if hourly else "MONTHLY", "hourly_rate": Decimal(0),
            "monthly_salary": None if hourly else Decimal(0), "status": "ACTIVE" if u.get("is_active") else "INACTIVE",
        })


class ShiftSet(BaseModel):
    employeeId: str
    date: str
    shift: Literal["MORNING", "DAY", "EVENING"] | None = None
    branchId: str | None = None


@router.put("/schedule")
def set_shift(body: ShiftSet, p: Principal = Depends(require("hr.schedule_manage")), db: Db = Depends(get_db)):
    """Put one person on a shift for a day (replacing what was there), or clear the day (shift = null). Past days are locked."""
    if body.date < s.business_date():
        raise s.ServiceError("past days are locked")
    with db.tx():
        _ensure_employee(db, body.employeeId, p.actor.org_id)
        u = s._get(db, "app_user", body.employeeId, p.actor.org_id)
        branch = body.branchId or u["home_branch_id"] or branch_of(p)
        rows = db.all("SELECT * FROM schedule_entry WHERE employee_id = ? AND work_date = ?", (body.employeeId, body.date))
        keep = None
        if body.shift:
            keep = next((r for r in rows if r["shift_code"] == body.shift), None) or next((r for r in rows if r["status"] != "CANCELLED"), None)
            if keep:
                db.update("schedule_entry", {"id": keep["id"]}, {"shift_code": body.shift, "status": "PUBLISHED", "branch_id": branch})
            else:
                keep = {"id": new_id("sch")}
                db.insert("schedule_entry", {"id": keep["id"], "org_id": p.actor.org_id, "branch_id": branch, "employee_id": body.employeeId,
                                             "work_date": body.date, "shift_code": body.shift, "status": "PUBLISHED", "created_by": p.actor.user_id})
        for r in rows:
            if (not keep or r["id"] != keep["id"]) and r["status"] != "CANCELLED":
                db.update("schedule_entry", {"id": r["id"]}, {"status": "CANCELLED"})
        s.audit(db, p.actor, "HR", "schedule_entry.set", "schedule_entry", keep["id"] if keep else None,
                "{name}: {shift} on {date}", {"name": u["full_name"], "shift": body.shift or "off", "date": body.date}, branch_id=branch)
        return db.one("SELECT * FROM schedule_entry WHERE id = ?", (keep["id"],)) if keep else {"employeeId": body.employeeId, "date": body.date, "shift": None}


class ScheduleEntryItem(BaseModel):
    employeeId: str
    date: str
    shift: Literal["MORNING", "DAY", "EVENING"] | None = None


class BatchScheduleIn(BaseModel):
    entries: list[ScheduleEntryItem]
    branchId: str | None = None


@router.put("/schedule/batch")
def batch_set_schedule(body: BatchScheduleIn, p: Principal = Depends(require("hr.schedule_manage")), db: Db = Depends(get_db)):
    b_date = s.business_date()
    with db.tx():
        branch = body.branchId or branch_of(p)
        updated = []
        for item in body.entries:
            if item.date < b_date:
                continue
            _ensure_employee(db, item.employeeId, p.actor.org_id)
            rows = db.all("SELECT * FROM schedule_entry WHERE employee_id = ? AND work_date = ?", (item.employeeId, item.date))
            keep = None
            if item.shift:
                keep = next((r for r in rows if r["shift_code"] == item.shift), None) or next((r for r in rows if r["status"] != "CANCELLED"), None)
                if keep:
                    db.update("schedule_entry", {"id": keep["id"]}, {"shift_code": item.shift, "status": "PUBLISHED", "branch_id": branch})
                else:
                    sid = new_id("sch")
                    db.insert("schedule_entry", {"id": sid, "org_id": p.actor.org_id, "branch_id": branch, "employee_id": item.employeeId,
                                                 "work_date": item.date, "shift_code": item.shift, "status": "PUBLISHED", "created_by": p.actor.user_id})
                    keep = {"id": sid}
            for r in rows:
                if (not keep or r["id"] != keep["id"]) and r["status"] != "CANCELLED":
                    db.update("schedule_entry", {"id": r["id"]}, {"status": "CANCELLED"})
            if keep:
                updated.append(keep["id"])
        s.audit(db, p.actor, "HR", "schedule_entry.batch_set", "schedule_entry", None,
                "Batch updated {count} schedule entries", {"count": len(body.entries)}, branch_id=branch)
        return {"count": len(body.entries), "updated": updated}


def _window(db: Db, org: str, day: str, code: str) -> tuple[str, str]:
    t = db.one("SELECT * FROM shift_template WHERE org_id = ? AND code = ? AND branch_id IS NULL", (org, code))
    st = datetime.fromisoformat(f"{day}T{str(t['start_time'])[:5]}").replace(tzinfo=s.ADDIS)
    en = datetime.fromisoformat(f"{day}T{str(t['end_time'])[:5]}").replace(tzinfo=s.ADDIS)
    if en <= st:
        en += timedelta(days=1)
    return st.astimezone(timezone.utc).isoformat(), en.astimezone(timezone.utc).isoformat()


class AbsentIn(BaseModel):
    employeeId: str
    date: str
    shift: Literal["MORNING", "DAY", "EVENING"]


@router.post("/attendance/absent")
def mark_absent(body: AbsentIn, p: Principal = Depends(require("hr.attendance_manage")), db: Db = Depends(get_db)):
    with db.tx():
        u = s._get(db, "app_user", body.employeeId, p.actor.org_id)
        rec = db.one("SELECT * FROM attendance_record WHERE employee_id = ? AND work_date = ? AND shift_code = ?", (body.employeeId, body.date, body.shift))
        if rec and rec["status"] not in ("SCHEDULED", "ABSENT"):
            raise s.Conflict("already clocked in for this shift")
        if rec:
            db.update("attendance_record", {"id": rec["id"]}, {"status": "ABSENT", "logged_by": p.actor.user_id})
            aid = rec["id"]
        else:
            st, en = _window(db, p.actor.org_id, body.date, body.shift)
            entry = db.scalar("SELECT id FROM schedule_entry WHERE employee_id = ? AND work_date = ? AND shift_code = ? AND status <> 'CANCELLED'",
                              (body.employeeId, body.date, body.shift))
            aid = new_id("att")
            db.insert("attendance_record", {"id": aid, "org_id": p.actor.org_id, "branch_id": u["home_branch_id"] or branch_of(p),
                                            "employee_id": body.employeeId, "schedule_entry_id": entry, "work_date": body.date,
                                            "shift_code": body.shift, "scheduled_start": st, "scheduled_end": en, "status": "ABSENT",
                                            "clock_method": "MANAGER", "logged_by": p.actor.user_id})
        s.audit(db, p.actor, "HR", "attendance.absent", "attendance_record", aid, "{name} absent ({shift})", {"name": u["full_name"], "shift": body.shift})
        return db.one("SELECT * FROM attendance_record WHERE id = ?", (aid,))


class BreakOut(BaseModel):
    start: str
    end: str | None = None


class RestoreIn(BaseModel):
    employeeId: str
    date: str
    shift: Literal["MORNING", "DAY", "EVENING"]
    status: Literal["SCHEDULED", "CLOCKED_IN", "COMPLETED", "ABSENT"]
    clockIn: str | None = None
    clockOut: str | None = None
    lateMinutes: int = 0
    overtimeHours: float = 0
    overtimeMultiplier: float = 1.5
    breaks: list[BreakOut] = []


@router.put("/attendance/restore")
def restore_attendance(body: RestoreIn, p: Principal = Depends(require("hr.attendance_manage")), db: Db = Depends(get_db)):
    """Undo of a clock button: put the shift back exactly as it was a moment ago (yesterday and today only)."""
    if body.date < (date.fromisoformat(s.business_date()) - timedelta(days=1)).isoformat():
        raise s.ServiceError("only today's and yesterday's attendance can be undone")
    with db.tx():
        rec = db.one("SELECT * FROM attendance_record WHERE employee_id = ? AND work_date = ? AND shift_code = ?", (body.employeeId, body.date, body.shift))
        if not rec:
            return {"status": body.status}
        if body.status == "SCHEDULED":
            db.execute("DELETE FROM attendance_break WHERE attendance_id = ?", (rec["id"],))
            db.execute("DELETE FROM performance_log WHERE source = 'SYSTEM' AND ref_type = 'attendance_record' AND ref_id = ?", (rec["id"],))
            db.execute("DELETE FROM attendance_record WHERE id = ?", (rec["id"],))
        else:
            db.update("attendance_record", {"id": rec["id"]}, {"status": body.status, "clock_in": body.clockIn, "clock_out": body.clockOut,
                                                              "late_minutes": body.lateMinutes, "overtime_hours": body.overtimeHours,
                                                              "overtime_multiplier": body.overtimeMultiplier, "logged_by": p.actor.user_id})
            db.execute("DELETE FROM attendance_break WHERE attendance_id = ?", (rec["id"],))
            for b in body.breaks:
                db.insert("attendance_break", {"id": new_id("brk"), "attendance_id": rec["id"], "start_at": b.start, "end_at": b.end})
        s.audit(db, p.actor, "HR", "attendance.undo", "attendance_record", rec["id"], "Attendance undone ({status})", {"status": body.status})
        return {"status": body.status}


def _format_attendance(db: Db, aid: str) -> dict:
    a = db.one("SELECT * FROM attendance_record WHERE id = ?", (aid,))
    u = db.one("SELECT full_name FROM app_user WHERE id = ?", (a["employee_id"],))
    b_rows = db.all("SELECT * FROM attendance_break WHERE attendance_id = ? ORDER BY start_at", (aid,))
    breaks = [{"start": s._iso(b["start_at"]), **({"end": s._iso(b["end_at"])} if b["end_at"] else {})} for b in b_rows]
    d = str(a["work_date"])[:10]
    return {
        "id": a["id"], "employeeId": a["employee_id"], "employeeName": u["full_name"] if u else a["employee_id"],
        "shiftDate": d, "clockIn": s._iso(a["clock_in"]) if a["clock_in"] else "",
        **({"clockOut": s._iso(a["clock_out"])} if a["clock_out"] else {}),
        "overtimeHours": float(a["overtime_hours"] or 0), "status": a["status"], "shift": a["shift_code"],
        "scheduledStart": s._iso(a["scheduled_start"]), "scheduledEnd": s._iso(a["scheduled_end"]),
        "breaks": breaks, "lateMinutes": int(a["late_minutes"] or 0),
        "overtimeMultiplier": float(a["overtime_multiplier"] or 1.5),
        "loggedBy": a["logged_by"] or ""
    }


class AttendanceEditIn(BaseModel):
    clockIn: str | None = None
    clockOut: str | None = None
    breaks: list[BreakOut] = []
    status: Literal["SCHEDULED", "CLOCKED_IN", "COMPLETED", "ABSENT"]
    reason: str


class ManualAttendanceIn(BaseModel):
    employeeId: str
    branchId: str | None = None
    date: str
    shift: Literal["MORNING", "DAY", "EVENING"]
    clockIn: str
    clockOut: str | None = None
    breaks: list[BreakOut] = []
    reason: str


class UnscheduledIn(BaseModel):
    employeeId: str
    shift: Literal["MORNING", "DAY", "EVENING"]
    branchId: str | None = None


@router.put("/attendance/{aid}")
def edit_attendance(aid: str, body: AttendanceEditIn, p: Principal = Depends(require("hr.attendance_manage")), db: Db = Depends(get_db)):
    if not body.reason.strip():
        raise s.Invalid("reason is required for attendance correction")
    with db.tx():
        rec = s._get(db, "attendance_record", aid, p.actor.org_id)
        u = s._get(db, "app_user", rec["employee_id"], p.actor.org_id)
        if body.status == "ABSENT":
            db.update("attendance_record", {"id": aid}, {
                "status": "ABSENT", "clock_in": None, "clock_out": None,
                "late_minutes": 0, "overtime_hours": Decimal("0"), "overtime_multiplier": Decimal("1.5"),
                "logged_by": p.actor.user_id
            })
            db.execute("DELETE FROM attendance_break WHERE attendance_id = ?", (aid,))
        elif body.status == "SCHEDULED":
            db.update("attendance_record", {"id": aid}, {
                "status": "SCHEDULED", "clock_in": None, "clock_out": None,
                "late_minutes": 0, "overtime_hours": Decimal("0"), "overtime_multiplier": Decimal("1.5"),
                "logged_by": p.actor.user_id
            })
            db.execute("DELETE FROM attendance_break WHERE attendance_id = ?", (aid,))
        else:
            if not body.clockIn:
                raise s.Invalid("clockIn is required when status is CLOCKED_IN or COMPLETED")
            breaks_dicts = [{"start": b.start, "end": b.end} for b in body.breaks]
            metrics = s.compute_attendance_metrics(
                rec["scheduled_start"], str(rec["work_date"])[:10], body.clockIn,
                body.clockOut if body.status == "COMPLETED" else None, breaks_dicts
            )
            db.update("attendance_record", {"id": aid}, {
                "status": body.status,
                "clock_in": body.clockIn,
                "clock_out": body.clockOut if body.status == "COMPLETED" else None,
                "late_minutes": metrics["late_minutes"],
                "overtime_hours": metrics["overtime_hours"],
                "overtime_multiplier": metrics["overtime_multiplier"],
                "logged_by": p.actor.user_id,
            })
            db.execute("DELETE FROM attendance_break WHERE attendance_id = ?", (aid,))
            for b in body.breaks:
                db.insert("attendance_break", {
                    "id": new_id("brk"), "attendance_id": aid,
                    "start_at": b.start, "end_at": b.end
                })
        s.audit(db, p.actor, "HR", "attendance.edit", "attendance_record", aid,
                "Attendance edited for {name}: {reason}",
                {"name": u["full_name"], "reason": body.reason, "status": body.status},
                branch_id=rec["branch_id"])
        return _format_attendance(db, aid)


@router.post("/attendance/manual", status_code=201)
def manual_attendance(body: ManualAttendanceIn, p: Principal = Depends(require("hr.attendance_manage")), db: Db = Depends(get_db)):
    if not body.reason.strip():
        raise s.Invalid("reason is required")
    with db.tx():
        _ensure_employee(db, body.employeeId, p.actor.org_id)
        u = s._get(db, "app_user", body.employeeId, p.actor.org_id)
        branch = body.branchId or u["home_branch_id"] or branch_of(p)
        st, en = _window(db, p.actor.org_id, body.date, body.shift)
        breaks_dicts = [{"start": b.start, "end": b.end} for b in body.breaks]
        metrics = s.compute_attendance_metrics(st, body.date, body.clockIn, body.clockOut, breaks_dicts)
        status = "COMPLETED" if body.clockOut else "CLOCKED_IN"
        rec = db.one("SELECT id FROM attendance_record WHERE employee_id = ? AND work_date = ? AND shift_code = ?",
                     (body.employeeId, body.date, body.shift))
        if rec:
            aid = rec["id"]
            db.update("attendance_record", {"id": aid}, {
                "branch_id": branch, "status": status, "clock_in": body.clockIn, "clock_out": body.clockOut,
                "late_minutes": metrics["late_minutes"], "overtime_hours": metrics["overtime_hours"],
                "overtime_multiplier": metrics["overtime_multiplier"], "clock_method": "MANAGER",
                "logged_by": p.actor.user_id
            })
            db.execute("DELETE FROM attendance_break WHERE attendance_id = ?", (aid,))
        else:
            entry = db.scalar("SELECT id FROM schedule_entry WHERE employee_id = ? AND work_date = ? AND shift_code = ? AND status <> 'CANCELLED'",
                              (body.employeeId, body.date, body.shift))
            aid = new_id("att")
            db.insert("attendance_record", {
                "id": aid, "org_id": p.actor.org_id, "branch_id": branch, "employee_id": body.employeeId,
                "schedule_entry_id": entry, "work_date": body.date, "shift_code": body.shift,
                "scheduled_start": st, "scheduled_end": en, "clock_in": body.clockIn, "clock_out": body.clockOut,
                "status": status, "late_minutes": metrics["late_minutes"], "overtime_hours": metrics["overtime_hours"],
                "overtime_multiplier": metrics["overtime_multiplier"], "clock_method": "MANAGER", "logged_by": p.actor.user_id
            })
        for b in body.breaks:
            db.insert("attendance_break", {
                "id": new_id("brk"), "attendance_id": aid, "start_at": b.start, "end_at": b.end
            })
        s.audit(db, p.actor, "HR", "attendance.manual", "attendance_record", aid,
                "Manual attendance logged for {name}: {reason}",
                {"name": u["full_name"], "reason": body.reason, "date": body.date, "shift": body.shift},
                branch_id=branch)
        return _format_attendance(db, aid)


@router.post("/attendance/unscheduled", status_code=201)
def unscheduled_clock_in(body: UnscheduledIn, p: Principal = Depends(require("hr.attendance_manage")), db: Db = Depends(get_db)):
    with db.tx():
        _ensure_employee(db, body.employeeId, p.actor.org_id)
        today = s.business_date()
        u = s._get(db, "app_user", body.employeeId, p.actor.org_id)
        if not u["is_active"]:
            raise s.Invalid("not an active employee")
        branch = body.branchId or u["home_branch_id"] or branch_of(p)
        st, en = _window(db, p.actor.org_id, today, body.shift)
        now_dt = datetime.now(timezone.utc)
        now_str = now_dt.isoformat()
        rec = db.one("SELECT * FROM attendance_record WHERE employee_id = ? AND work_date = ? AND shift_code = ?",
                     (body.employeeId, today, body.shift))
        if rec and rec["status"] in ("CLOCKED_IN", "COMPLETED"):
            raise s.Conflict("already clocked in for this shift today")
        late_min = max(0, int((now_dt - s._dt(st)).total_seconds() // 60))
        late_minutes = late_min if late_min > s.LATE_GRACE_MIN else 0
        is_sunday = date.fromisoformat(today).weekday() == 6
        mult = Decimal("2.0") if is_sunday else Decimal("1.5")
        if rec:
            aid = rec["id"]
            db.update("attendance_record", {"id": aid}, {
                "branch_id": branch, "status": "CLOCKED_IN", "clock_in": now_str,
                "late_minutes": late_minutes, "overtime_hours": Decimal("0"), "overtime_multiplier": mult,
                "clock_method": "MANAGER", "logged_by": p.actor.user_id
            })
        else:
            aid = new_id("att")
            db.insert("attendance_record", {
                "id": aid, "org_id": p.actor.org_id, "branch_id": branch, "employee_id": body.employeeId,
                "schedule_entry_id": None, "work_date": today, "shift_code": body.shift,
                "scheduled_start": st, "scheduled_end": en, "clock_in": now_str,
                "status": "CLOCKED_IN", "late_minutes": late_minutes, "overtime_hours": Decimal("0"),
                "overtime_multiplier": mult, "clock_method": "MANAGER", "logged_by": p.actor.user_id
            })
        s.audit(db, p.actor, "HR", "attendance.unscheduled", "attendance_record", aid,
                "Unscheduled clock-in for {name} ({shift})",
                {"name": u["full_name"], "shift": body.shift}, branch_id=branch)
        return _format_attendance(db, aid)


def _run(db: Db, org: str, month: str, branch: str | None) -> dict | None:
    return db.one("SELECT * FROM payroll_run WHERE org_id = ? AND period_month = ? AND coalesce(branch_id, '-') = ? AND status <> 'VOID'",
                  (org, f"{month[:7]}-01", branch or "-"))


@router.post("/payroll/{month}/approve")
def approve_month(month: str, branch: str | None = None, p: Principal = Depends(require("hr.payroll_approve")), db: Db = Depends(get_db)):
    """Calculate the month's payslips for the branch and approve them in one step (Finance then sees the payroll cost)."""
    with db.tx():
        r = _run(db, p.actor.org_id, month, branch)
        if r and r["status"] in ("APPROVED", "PAID"):
            return r
        run = s.calculate_payroll(db, p.actor, month[:7], branch)
        return s.approve_payroll(db, p.actor, run["id"])


@router.post("/payroll/{month}/reopen")
def reopen_month(month: str, branch: str | None = None, p: Principal = Depends(require("hr.payroll_approve")), db: Db = Depends(get_db)):
    with db.tx():
        r = _run(db, p.actor.org_id, month, branch)
        if not r or r["status"] == "DRAFT":
            return r or {"status": "DRAFT"}
        if r["status"] == "PAID":
            raise s.Conflict("this payroll was already paid by Finance and can't be reopened")
        db.update("payroll_run", {"id": r["id"]}, {"status": "DRAFT", "approved_by": None, "approved_at": None})
        s.audit(db, p.actor, "HR", "payroll_run.reopen", "payroll_run", r["id"], "Payroll {month} reopened", {"month": month[:7]})
        return db.one("SELECT * FROM payroll_run WHERE id = ?", (r["id"],))


@router.get("/payroll/{month}/payslips")
def frozen_payslips(month: str, branch: str | None = None, p: Principal = Depends(require("hr.view")), db: Db = Depends(get_db)):
    r = _run(db, p.actor.org_id, month, branch)
    if not r:
        return {"month": month[:7], "status": "DRAFT", "payslips": []}
    rows = db.all("""
        SELECT p.*, u.full_name, u.role_code, e.employee_no, e.pay_type, e.hourly_rate, e.monthly_salary
        FROM payslip p
        JOIN app_user u ON u.id = p.employee_id
        LEFT JOIN employee e ON e.user_id = p.employee_id
        WHERE p.payroll_run_id = ?
        ORDER BY u.full_name
    """, (r["id"],))
    return {
        "month": str(r["period_month"])[:7],
        "status": r["status"],
        "runId": r["id"],
        "branchId": r["branch_id"],
        "paid": r["status"] == "PAID",
        "payslips": [{
            "employeeId": ps["employee_id"],
            "fullName": ps["full_name"],
            "role": ps["role_code"],
            "staffNo": ps["employee_no"] or "",
            "payType": ps["pay_type"] or "HOURLY",
            "hourlyRate": float(ps["hourly_rate"] or 0),
            "monthlySalary": float(ps["monthly_salary"]) if ps["monthly_salary"] is not None else None,
            "regularHours": float(ps["regular_hours"] or 0),
            "overtimeHours": float(ps["overtime_hours"] or 0),
            "basePay": float(ps["base_pay"] or 0),
            "overtimePay": float(ps["overtime_pay"] or 0),
            "grossTaxable": float(ps["gross_taxable"] or 0),
            "incomeTax": float(ps["income_tax"] or 0),
            "pensionEmployee": float(ps["pension_employee"] or 0),
            "pensionEmployer": float(ps["pension_employer"] or 0),
            "netPay": float(ps["net_pay"] or 0),
            "prorated": bool(ps["prorated"]),
        } for ps in rows]
    }


@router.delete("/performance-logs/{lid}")
def delete_log(lid: str, p: Principal = Depends(require("hr.performance_log")), db: Db = Depends(get_db)):
    with db.tx():
        s._get(db, "performance_log", lid, p.actor.org_id)
        db.update("performance_log", {"id": lid}, {"deleted_at": now_iso()})
        s.audit(db, p.actor, "HR", "performance_log.delete", "performance_log", lid, "Log removed", {})
        return {"id": lid}


# ---------- Leave & Time-Off Management ----------

class LeaveRequestIn(BaseModel):
    employeeId: str
    leaveType: Literal["ANNUAL", "SICK", "MATERNITY_PATERNITY", "BEREAVEMENT", "UNPAID"]
    startDate: str
    endDate: str
    days: float | None = None
    note: str | None = None
    branchId: str | None = None


class LeaveDecisionIn(BaseModel):
    approve: bool
    note: str | None = None


@router.get("/leaves")
def list_leaves(branch: str | None = None, p: Principal = Depends(require("hr.view")), db: Db = Depends(get_db)):
    org = p.actor.org_id
    iso = s._iso
    rows = db.all("""SELECT l.*, u.full_name as emp_name FROM leave_request l
                     JOIN app_user u ON u.id = l.employee_id
                     WHERE l.org_id = ? AND (CAST(? AS text) IS NULL OR l.branch_id = ?)
                     ORDER BY l.start_date DESC""", (org, branch, branch))
    return [{
        "id": r["id"], "employeeId": r["employee_id"], "employeeName": r["emp_name"],
        "branchId": r["branch_id"], "leaveType": r["leave_type"],
        "startDate": str(r["start_date"])[:10], "endDate": str(r["end_date"])[:10],
        "days": float(r["days"]), "isPaid": bool(r["is_paid"]), "status": r["status"],
        "note": r["note"] or "", "requestedBy": r["requested_by"], "decidedBy": r["decided_by"] or "",
        "decidedAt": iso(r["decided_at"]) if r["decided_at"] else "",
        "createdAt": iso(r["created_at"])
    } for r in rows]


@router.post("/leaves", status_code=201)
def request_leave(body: LeaveRequestIn, p: Principal = Depends(require("hr.staff_manage")), db: Db = Depends(get_db)):
    if body.startDate > body.endDate:
        raise s.Invalid("start date must be before or on end date")
    with db.tx():
        _ensure_employee(db, body.employeeId, p.actor.org_id)
        u = s._get(db, "app_user", body.employeeId, p.actor.org_id)
        branch = body.branchId or u["home_branch_id"] or branch_of(p)
        d1 = date.fromisoformat(body.startDate)
        d2 = date.fromisoformat(body.endDate)
        calc_days = float(body.days) if body.days is not None and body.days > 0 else float((d2 - d1).days + 1)
        is_paid = body.leaveType != "UNPAID"
        lid = new_id("lv")
        db.insert("leave_request", {
            "id": lid, "org_id": p.actor.org_id, "branch_id": branch, "employee_id": body.employeeId,
            "leave_type": body.leaveType, "start_date": body.startDate, "end_date": body.endDate,
            "days": Decimal(str(calc_days)), "is_paid": is_paid, "status": "PENDING",
            "note": body.note or None, "requested_by": p.actor.user_id, "created_at": now_iso()
        })
        s.audit(db, p.actor, "HR", "leave.request", "leave_request", lid,
                "Leave requested for {name} ({type}, {days} days)",
                {"name": u["full_name"], "type": body.leaveType, "days": calc_days}, branch_id=branch)
        return {
            "id": lid, "employeeId": body.employeeId, "employeeName": u["full_name"],
            "branchId": branch, "leaveType": body.leaveType,
            "startDate": body.startDate, "endDate": body.endDate, "days": calc_days,
            "isPaid": is_paid, "status": "PENDING", "note": body.note or "",
            "requestedBy": p.actor.user_id, "createdAt": now_iso()
        }


@router.post("/leaves/{lid}/decision")
def decide_leave(lid: str, body: LeaveDecisionIn, p: Principal = Depends(require("hr.staff_manage")), db: Db = Depends(get_db)):
    with db.tx():
        lv = s._get(db, "leave_request", lid, p.actor.org_id)
        if lv["status"] != "PENDING":
            raise s.Conflict("leave request is already decided")
        new_status = "APPROVED" if body.approve else "REJECTED"
        now_ts = now_iso()
        db.update("leave_request", {"id": lid}, {
            "status": new_status, "decided_by": p.actor.user_id, "decided_at": now_ts
        })
        if body.approve:
            db.execute("""UPDATE schedule_entry SET status = 'CANCELLED'
                          WHERE employee_id = ? AND work_date >= ? AND work_date <= ? AND status <> 'CANCELLED'""",
                       (lv["employee_id"], lv["start_date"], lv["end_date"]))
        u = s._get(db, "app_user", lv["employee_id"], p.actor.org_id)
        s.audit(db, p.actor, "HR", f"leave.{new_status.lower()}", "leave_request", lid,
                "Leave {status} for {name}", {"name": u["full_name"], "status": new_status},
                branch_id=lv["branch_id"])
        return {
            "id": lid, "employeeId": lv["employee_id"], "employeeName": u["full_name"],
            "branchId": lv["branch_id"], "leaveType": lv["leave_type"],
            "startDate": str(lv["start_date"])[:10], "endDate": str(lv["end_date"])[:10],
            "days": float(lv["days"]), "isPaid": bool(lv["is_paid"]), "status": new_status,
            "decidedBy": p.actor.user_id, "decidedAt": now_ts
        }


# ---------- one call that fills the HR app (same shapes as HR-main types.ts) ----------

HR_ROLE_OK = {"HR_OFFICER", "ADMIN", "OWNER", "BRANCH_MANAGER"}


def _my_branches(db: Db, p: Principal) -> set[str] | None:
    """The branches this person may see in HR, or None for every branch (Owner, Admin, HR officer…).
    Same rule as /auth/me: their own branch plus any branch they hold a role in."""
    scope = db.scalar("SELECT scope FROM role WHERE code = ?", (p.actor.role,))
    if scope == "ORG":
        return None
    ids = {r["id"] for r in db.all("""SELECT id FROM branch WHERE org_id = ? AND deleted_at IS NULL
                                       AND (id = ? OR id IN (SELECT branch_id FROM user_branch_role WHERE user_id = ?))""",
                                    (p.actor.org_id, p.actor.branch_id, p.actor.user_id))}
    return ids


@router.get("/bootstrap")
def hr_bootstrap(p: Principal = Depends(require("hr.view")), db: Db = Depends(get_db)):
    org = p.actor.org_id
    s.auto_mark_absent_overdue_shifts(db, org)
    iso = s._iso
    since = (date.fromisoformat(s.business_date()) - timedelta(days=42)).isoformat()
    mine = _my_branches(db, p)
    branches = [{"id": b["id"], "name": b["name"]} for b in db.all("SELECT id, name FROM branch WHERE org_id = ? AND deleted_at IS NULL ORDER BY name", (org,))
                if mine is None or b["id"] in mine]
    employees = []
    for u in db.all("""SELECT u.*, e.hire_date, e.pay_type, e.hourly_rate, e.monthly_salary, e.status AS emp_status, e.employee_no
                       FROM app_user u LEFT JOIN employee e ON e.user_id = u.id
                       WHERE u.org_id = ? AND u.deleted_at IS NULL AND u.role_code <> 'OWNER'""", (org,)):
        active = bool(u["is_active"]) and (u["emp_status"] in (None, "ACTIVE"))
        employees.append({"id": u["id"], "fullName": u["full_name"], "role": u["role_code"], "phone": u["phone"] or "", "email": u["email"] or "",
                          "hourlyRate": float(u["hourly_rate"] or 0), **({"monthlySalary": float(u["monthly_salary"])} if u["monthly_salary"] is not None else {}),
                          "branchId": u["home_branch_id"] or (branches[0]["id"] if branches else ""), "status": "ACTIVE" if active else "INACTIVE",
                          "hireDate": str(u["hire_date"] or u["created_at"])[:10], "payType": u["pay_type"] or "HOURLY",
                          "staffNo": u["employee_no"] or u["staff_code"] or ""})
    if mine is not None:                            # a branch manager sees only the staff of their own branch(es)
        employees = [e for e in employees if e["branchId"] in mine]
    names = {e["id"]: e["fullName"] for e in employees}
    schedule = [{"id": r["id"], "employeeId": r["employee_id"], "date": str(r["work_date"])[:10], "shift": r["shift_code"]}
                for r in db.all("SELECT * FROM schedule_entry WHERE org_id = ? AND work_date >= ? AND status <> 'CANCELLED'", (org, since))]
    breaks: dict[str, list] = {}
    for b in db.all("""SELECT b.* FROM attendance_break b JOIN attendance_record a ON a.id = b.attendance_id
                       WHERE a.org_id = ? AND a.work_date >= ? ORDER BY b.start_at""", (org, since)):
        breaks.setdefault(b["attendance_id"], []).append({"start": iso(b["start_at"]), **({"end": iso(b["end_at"])} if b["end_at"] else {})})
    attendance = []
    seen = set()
    for a in db.all("SELECT * FROM attendance_record WHERE org_id = ? AND work_date >= ?", (org, since)):
        d = str(a["work_date"])[:10]
        seen.add((a["employee_id"], d, a["shift_code"]))
        attendance.append({"id": a["id"], "employeeId": a["employee_id"], "employeeName": names.get(a["employee_id"], a["employee_id"]),
                           "shiftDate": d, "clockIn": iso(a["clock_in"]) if a["clock_in"] else "", **({"clockOut": iso(a["clock_out"])} if a["clock_out"] else {}),
                           "overtimeHours": float(a["overtime_hours"] or 0), "status": a["status"], "shift": a["shift_code"],
                           "scheduledStart": iso(a["scheduled_start"]), "scheduledEnd": iso(a["scheduled_end"]), "breaks": breaks.get(a["id"], []),
                           "lateMinutes": int(a["late_minutes"] or 0), "overtimeMultiplier": float(a["overtime_multiplier"] or 1.5),
                           "loggedBy": a["logged_by"] or ""})
    today = s.business_date()
    sunday = date.fromisoformat(today).weekday() == 6
    now_utc = datetime.now(timezone.utc)
    for r in schedule:                              # today's planned shifts nobody has clocked yet
        if r["date"] == today and (r["employeeId"], today, r["shift"]) not in seen:
            st, en = _window(db, org, today, r["shift"])
            is_overdue = now_utc > s._dt(st) + timedelta(minutes=s.AUTO_ABSENT_MINUTES)
            status = "ABSENT" if is_overdue else "SCHEDULED"
            attendance.append({"id": f"sched-{r['id']}", "employeeId": r["employeeId"], "employeeName": names.get(r["employeeId"], ""),
                                "shiftDate": today, "clockIn": "", "overtimeHours": 0, "status": status, "shift": r["shift"],
                                "scheduledStart": st, "scheduledEnd": en, "breaks": [], "lateMinutes": 0,
                                "overtimeMultiplier": 2.0 if sunday else 1.5, "loggedBy": ""})
    logs = [{"id": l["id"], "employeeId": l["employee_id"], "type": l["log_type"], **({"rating": int(l["rating"])} if l["rating"] is not None else {}),
             "severity": l["severity"] or "LOW", "note": l["note"] or "", "source": "MANAGER_MODULE" if l["source"] == "MANAGER_MODULE" else "HR",
             **({"reference": l["ref_id"]} if l["ref_type"] == "external" and l["ref_id"] else {}), "loggedBy": l["logged_by"] or "",
             "timestamp": iso(l["logged_at"])}
            for l in db.all("SELECT * FROM performance_log WHERE org_id = ? AND deleted_at IS NULL ORDER BY logged_at DESC", (org,))]
    payroll = [{"month": str(r["period_month"])[:7], "status": "DRAFT" if r["status"] == "DRAFT" else "APPROVED",
                **({"branchId": r["branch_id"]} if r["branch_id"] else {}), **({"paid": True} if r["status"] == "PAID" else {}),
                **({"approvedBy": r["approved_by"], "approvedAt": iso(r["approved_at"])} if r["approved_by"] else {})}
               for r in db.all("SELECT * FROM payroll_run WHERE org_id = ? AND status <> 'VOID'", (org,))]
    my_branch = p.actor.branch_id or next((e["branchId"] for e in employees if e["id"] == p.actor.user_id), None) or (branches[0]["id"] if branches else "")
    cur_month = s.business_date()[:7]
    db_months = set()
    for row in db.all("SELECT DISTINCT strftime('%Y-%m', period_month) as m FROM payroll_run WHERE org_id = ?" if db.dialect == "sqlite" else
                      "SELECT DISTINCT to_char(period_month, 'YYYY-MM') as m FROM payroll_run WHERE org_id = ?", (org,)):
        if row["m"]:
            db_months.add(str(row["m"])[:7])
    for row in db.all("SELECT DISTINCT strftime('%Y-%m', work_date) as m FROM attendance_record WHERE org_id = ?" if db.dialect == "sqlite" else
                      "SELECT DISTINCT to_char(work_date, 'YYYY-MM') as m FROM attendance_record WHERE org_id = ?", (org,)):
        if row["m"]:
            db_months.add(str(row["m"])[:7])
    db_months.add(cur_month)
    prev_m = (date.fromisoformat(f"{cur_month}-01") - timedelta(days=1)).strftime("%Y-%m")
    db_months.add(prev_m)
    available_months = sorted(list(db_months), reverse=True)

    shift_templates = []
    for st in db.all("SELECT * FROM shift_template WHERE org_id = ? AND branch_id IS NULL ORDER BY start_time", (org,)):
        s_time = str(st["start_time"])[:5]
        e_time = str(st["end_time"])[:5]
        sh = int(s_time[:2]) + int(s_time[3:5]) / 60.0
        eh = int(e_time[:2]) + int(e_time[3:5]) / 60.0
        dur = (eh - sh + 24) % 24 or 24
        dur_worked = max(0.0, round(dur - 0.5, 1))
        shift_templates.append({
            "code": st["code"],
            "start": s_time,
            "end": e_time,
            "hours": dur_worked,
            "coverageTarget": st.get("coverage_target") or (3 if st["code"] == "MORNING" else 4 if st["code"] == "DAY" else 3)
        })

    leaves = [{
        "id": lv["id"],
        "employeeId": lv["employee_id"],
        "employeeName": names.get(lv["employee_id"], lv["employee_id"]),
        "branchId": lv["branch_id"],
        "leaveType": lv["leave_type"],
        "startDate": str(lv["start_date"])[:10],
        "endDate": str(lv["end_date"])[:10],
        "days": float(lv["days"]),
        "isPaid": bool(lv["is_paid"]),
        "status": lv["status"],
        "note": lv["note"] or "",
        "requestedBy": lv["requested_by"],
        "decidedBy": lv["decided_by"] or "",
        "decidedAt": iso(lv["decided_at"]) if lv["decided_at"] else "",
        "createdAt": iso(lv["created_at"])
    } for lv in db.all("SELECT * FROM leave_request WHERE org_id = ? ORDER BY start_date DESC", (org,))]

    # the signed-in person, even when not on the staff list (the Owner): shown as "signed in as"
    mu = db.one("SELECT id, full_name, role_code, phone, email, home_branch_id, created_at FROM app_user WHERE id = ?", (p.actor.user_id,))
    me = {"id": mu["id"], "fullName": mu["full_name"], "role": mu["role_code"], "phone": mu["phone"] or "", "email": mu["email"] or "",
          "hourlyRate": 0, "branchId": mu["home_branch_id"] or (branches[0]["id"] if branches else ""), "status": "ACTIVE",
          "hireDate": str(mu["created_at"])[:10], "payType": "MONTHLY", "staffNo": ""} if mu else None
    if mine is not None:
        staff = set(names)
        schedule = [r for r in schedule if r["employeeId"] in staff]
        attendance = [a for a in attendance if a["employeeId"] in staff]
        logs = [l for l in logs if l["employeeId"] in staff]
        payroll = [r for r in payroll if r.get("branchId") in mine]
        leaves = [lv for lv in leaves if lv["branchId"] in mine or lv["employeeId"] in staff]
    return {"role": p.actor.role if p.actor.role in HR_ROLE_OK else None, "permissions": sorted(c for c in p.permissions if c.startswith("hr.")), "isOwner": p.actor.role == "OWNER", "me": me,
            "branch": my_branch, "branches": branches, "employees": employees,
            "schedule": schedule, "attendance": attendance, "logs": logs, "payroll": payroll,
            "availableMonths": available_months, "shiftTemplates": shift_templates, "leaves": leaves}
