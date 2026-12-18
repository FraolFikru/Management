#!/usr/bin/env python3
"""End-to-end checks of the cross-module flows on a fresh database.

    python3 -I tests/test_flows.py                                   # SQLite, no dependencies
    EIRSHA_TEST_PG=postgresql:///scratch python3 tests/test_flows.py  # PostgreSQL (needs psycopg; drops schema eirsha!)

Loads db/sqlite/001_schema.sql + 002_views.sql + db/seed/sqlite/010_reference.sql
(the real people, menu, vendors, tax rules) and drives the services the API uses.
"""
from __future__ import annotations

import os
import sys
import traceback
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "api"))

from eirsha_api import services as s  # noqa: E402
from eirsha_api.db import D, Db  # noqa: E402
from eirsha_api import migrate as m  # noqa: E402
from eirsha_api import owners as own  # noqa: E402

BOLE, PIA = "BR-BOLE", "BR-PIA"


def fresh_db() -> Db:
    """SQLite in memory by default; EIRSHA_TEST_PG=<dsn> runs the same tests on a scratch PostgreSQL schema."""
    dsn = os.environ.get("EIRSHA_TEST_PG")
    if dsn:
        db = Db.postgres(dsn)
        db.conn.execute("DROP SCHEMA IF EXISTS eirsha CASCADE")
        for f in ("db/postgres/001_schema.sql", "db/postgres/002_views.sql", "db/seed/postgres/010_reference.sql"):
            db.conn.execute(open(os.path.join(ROOT, f), encoding="utf-8").read())
        db.conn.execute("SET search_path = eirsha, public")
        return migrated(db)
    db = Db.sqlite(":memory:")
    for f in ("db/sqlite/001_schema.sql", "db/sqlite/002_views.sql", "db/seed/sqlite/010_reference.sql"):
        db.conn.executescript(open(os.path.join(ROOT, f), encoding="utf-8").read())
    return migrated(db)


def migrated(db: Db) -> Db:
    """The schema steps the API applies at every start (migrate.py)."""
    with db.tx():
        m.table_service(db)
        m.owner_planning(db)
        m.restock_requests(db)
        m.dispatch_client_ref(db)
        m.dispatch_senders(db)
        m.lower_minimums(db)
        m.owner_chain(db)
        m.owner_changes(db)
        m.dispatch_assignee(db)
        m.kitchen_usage(db)
        m.ingredient_catalogue(db)
        m.starter_recipes(db)
        m.stock_tracking(db)
        m.ensure_all_employees(db)
        m.leave_management(db)
        m.undo_demo_shortcuts(db)
    return db


def who(db: Db, name: str, branch: str | None = BOLE) -> s.Actor:
    uid = db.scalar("SELECT id FROM app_user WHERE full_name = ?", (name,))
    return s.Actor.load(db, uid, branch)


def events(db: Db, topic: str) -> list[dict]:
    return [dict(r, payload=db.json(r["payload"])) for r in db.all("SELECT * FROM outbox_event WHERE topic = ? ORDER BY id", (topic,))]


# ---------------------------------------------------------------- tests

def test_pos_to_kds_to_zreport(db: Db) -> None:
    meron = who(db, "Meron Girma")            # sales staff (HR EMP-004 = Manager SS-104)
    kitchen = who(db, "Tigist Mengistu")      # kitchen staff
    hanna = who(db, "Hanna Tesfaye")          # branch manager
    o = s.create_order(db, meron, BOLE, "DINE_IN", [
        {"menu_item_id": "doro-wat", "quantity": 1, "modifiers": [{"modifier_id": "no-onion"}]},
        {"menu_item_id": "macchiato", "quantity": 2},
    ], table_number="7")
    # Bole has branch prices: doro-wat 720, macchiato 70 (Admin overrides)
    assert D(o["total_gross"]) == Decimal("860.00"), o["total_gross"]
    assert D(o["vat_amount"]) == Decimal("112.17"), o["vat_amount"]      # 860 × 15/115

    t = s.send_to_kitchen(db, meron, o["id"])
    assert t["status"] == "PENDING" and len(t["items"]) == 2
    assert {i["station"] for i in t["items"]} == {"HOT_KITCHEN", "BAR"}
    assert t["items"][0]["modifiers"][0]["id"] == "no-onion"
    ev = events(db, "kds.ticket")
    assert ev[-1]["payload"]["type"] == "upsert" and ev[-1]["branch_id"] == BOLE

    # the KDS validator's required fields are all present
    for k in ("id", "orderNumber", "orderType", "items", "status", "createdAt", "submittedBy", "branchId"):
        assert t[k], k

    s.kds_command(db, kitchen, t["id"], "item", {"itemId": t["items"][0]["id"], "isCompleted": True})
    s.kds_command(db, kitchen, t["id"], "status", {"status": "PREPARING"})
    p = s.kds_command(db, kitchen, t["id"], "status", {"status": "READY"})["ticket"]
    assert p["readyAt"] and all(i["isCompleted"] for i in p["items"])
    try:
        s.kds_command(db, kitchen, t["id"], "status", {"status": "READY", "expectedVersion": 1})
        raise AssertionError("stale version accepted")
    except s.Conflict:
        pass
    assert s.kds_command(db, kitchen, t["id"], "bump", {})["type"] == "remove"
    assert s.kds_snapshot(db, BOLE)["tickets"] == []
    back = s.kds_command(db, kitchen, t["id"], "recall", {})["ticket"]
    assert back["status"] == "READY", back["status"]                       # recall restores the pre-bump status
    s.kds_command(db, kitchen, t["id"], "bump", {})

    # add a second course → second ticket, numbered "-2"
    s.add_lines(db, meron, o["id"], [{"menu_item_id": "beef-tibs", "quantity": 1}])
    t2 = s.send_to_kitchen(db, meron, o["id"])
    assert t2["orderNumber"].endswith("-2") and len(t2["items"]) == 1
    tibs = db.scalar("SELECT id FROM order_line WHERE order_id = ? AND menu_item_id = 'beef-tibs'", (o["id"],))
    s.void_line(db, hanna, tibs, "Customer changed mind")
    assert db.scalar("SELECT count(*) FROM performance_log WHERE log_type = 'VOID_INCIDENT' AND employee_id = ?", (meron.user_id,)) == 1
    assert db.scalar("SELECT status FROM kds_ticket WHERE id = ?", (t2["id"],)) == "VOIDED"      # empty ticket leaves the board
    assert events(db, "kds.ticket")[-1]["payload"] == {"type": "remove", "ticketId": t2["id"]}

    # pay with split tender; Telebirr needs a reference
    try:
        s.pay_order(db, meron, o["id"], [{"method": "TELEBIRR", "amount": 500}])
        raise AssertionError("telebirr without reference accepted")
    except s.Invalid:
        pass
    paid = s.pay_order(db, meron, o["id"], [{"method": "TELEBIRR", "amount": 500, "reference": "TB123456"},
                                            {"method": "CASH", "amount": 360, "tendered": 400}])
    assert paid["status"] == "PAID" and paid["receipt_no"].startswith("BOL")
    again = s.create_order(db, meron, BOLE, "TAKEOUT", [{"menu_item_id": "macchiato", "quantity": 1}])
    try:
        s.pay_order(db, meron, again["id"], [{"method": "TELEBIRR", "amount": 70, "reference": "TB123456"}])
        raise AssertionError("reused Telebirr reference accepted")
    except s.Conflict as e:
        assert "already used" in str(e)
    s.pay_order(db, meron, again["id"], [{"method": "CASH", "amount": 70}])
    walked = s.create_order(db, meron, BOLE, "TAKEOUT", [{"menu_item_id": "macchiato", "quantity": 1}])
    assert s.cancel_open_order(db, meron, walked["id"])["status"] == "VOIDED"
    try:
        s.cancel_open_order(db, meron, o["id"])
        raise AssertionError("cancelled a paid, sent order")
    except s.Conflict:
        pass
    sale = db.all("SELECT * FROM v_sale_line WHERE ticket_no = ?", (o["order_number"],))
    assert len(sale) == 2                                                   # Manager sales overview sees both active lines

    day = o["business_date"]
    z = s.close_day(db, hanna, BOLE, day)
    assert Decimal(z["gross"]) == Decimal("930.00") and Decimal(z["byMethod"]["TELEBIRR"]) == Decimal("500.00")
    assert Decimal(z["food"]) + Decimal(z["beverage"]) == Decimal(z["gross"]) - Decimal(z["vat"])
    rec = db.one("SELECT * FROM cash_reconciliation WHERE branch_id = ? AND business_date = ?", (BOLE, day))
    assert D(rec["cash_expected"]) == Decimal("430.00")
    pnl = db.all("SELECT * FROM v_pnl_monthly WHERE section = 'REVENUE'")
    assert D(pnl[0]["amount"]) == Decimal("808.70")                         # Finance P&L picks up the net revenue
    bal = db.one("SELECT balance FROM v_account_balance WHERE money_account_id = 'ACC-BOL-DRAWER'")
    assert D(bal["balance"]) == Decimal("430.00")
    try:
        s.close_day(db, hanna, BOLE, day)
        raise AssertionError("closed twice")
    except s.Conflict:
        pass


def test_purchase_review_bill_withholding(db: Db) -> None:
    dawit = who(db, "Dawit Alemu")             # inventory clerk (Sales u-dawit = Manager IC-201 = HR EMP-003)
    hanna = who(db, "Hanna Tesfaye")
    mahlet = who(db, "Mahlet Assefa", None)    # accountant (Finance EMP-020)
    before = D(db.scalar("SELECT coalesce(sum(on_hand),0) FROM branch_stock WHERE branch_id = ? AND item_id = 'beef'", (BOLE,)))

    # 1) paid on the spot, small: no withholding, bill created already settled
    p1 = s.log_purchase(db, dawit, BOLE, "beef", 10, 650, vendor_name="Merkato Fresh Produce", payment_method="CASH")
    assert p1["review_status"] == "PENDING"
    q = db.all("SELECT * FROM v_manager_queue WHERE entity_type = 'purchase'")
    assert [r["entity_id"] for r in q] == [p1["id"]]                       # shows up in Manager review
    r1 = s.review_purchase(db, hanna, p1["id"], "APPROVE")
    assert r1["status"] == "APPROVED" and not r1["warnings"]
    after = D(db.scalar("SELECT on_hand FROM branch_stock WHERE branch_id = ? AND item_id = 'beef'", (BOLE,)))
    assert after - before == 10
    b1 = db.one("SELECT * FROM v_bill_status WHERE id = ?", (r1["billId"],))
    assert b1["display_status"] == "PAID" and D(b1["total"]) == Decimal("6500.00")
    assert db.scalar("SELECT purchase_id FROM bill_line WHERE bill_id = ?", (r1["billId"],)) == p1["id"]

    # 2) on credit, above the 20 000 goods threshold, vendor HAS a TIN → 3 %
    p2 = s.log_purchase(db, dawit, BOLE, "teff", 400, 95, vendor_id="V-04", settlement="ON_CREDIT", payment_method=None)
    r2 = s.review_purchase(db, hanna, p2["id"], "APPROVE")
    b2 = db.one("SELECT * FROM v_bill_status WHERE id = ?", (r2["billId"],))
    assert b2["display_status"] in ("OPEN", "DUE_SOON") and D(b2["balance_due"]) == Decimal("38000.00"), b2
    pay = s.pay_bill(db, mahlet, r2["billId"], 38000, "CBE_BIRR", reference="FT2611080001")
    assert Decimal(pay["withheld"]) == Decimal("1140.00") and Decimal(pay["netPaid"]) == Decimal("36860.00"), pay
    assert db.one("SELECT display_status FROM v_bill_status WHERE id = ?", (r2["billId"],))["display_status"] == "PAID"
    assert D(db.scalar("SELECT withheld FROM v_wht_monthly")) == Decimal("1140.00")

    # 3) vendor typed for the first time (no TIN) → created; big credit purchase → 30 %
    p3 = s.log_purchase(db, dawit, BOLE, "beef", 50, 640, vendor_name="Akaki Butchery", settlement="ON_CREDIT", payment_method=None)
    assert db.scalar("SELECT tin_number FROM vendor WHERE id = ?", (p3["vendor_id"],)) is None
    r3 = s.review_purchase(db, hanna, p3["id"], "APPROVE")
    pay3 = s.pay_bill(db, mahlet, r3["billId"], 10000, "CASH")
    assert Decimal(pay3["withholdingRate"]) == Decimal("0.3") and Decimal(pay3["withheld"]) == Decimal("3000.00"), pay3
    assert db.one("SELECT display_status FROM v_bill_status WHERE id = ?", (r3["billId"],))["display_status"] != "PAID"

    # 4) flag needs a reason; a flagged purchase can be re-reviewed
    p4 = s.log_purchase(db, dawit, BOLE, "onion", 5, 45, vendor_name="Merkato Fresh Produce")
    try:
        s.review_purchase(db, hanna, p4["id"], "FLAG")
        raise AssertionError("flag without reason accepted")
    except s.Invalid:
        pass
    s.review_purchase(db, hanna, p4["id"], "FLAG", "Receipt missing")
    s.review_purchase(db, hanna, p4["id"], "APPROVE")
    # avg cost moved: 10 @650 then 50 @640 → (10·650 + 50·640)/60
    avg = D(db.scalar("SELECT avg_unit_cost FROM branch_stock WHERE branch_id = ? AND item_id = 'beef'", (BOLE,)))
    assert avg.quantize(Decimal("0.01")) == Decimal("641.67"), avg

    # P&L: approved purchases appear as COGS through their bills (no double count)
    cogs = D(db.scalar("SELECT sum(amount) FROM v_pnl_monthly WHERE section = 'COGS'"))
    assert cogs == Decimal("6500") + Decimal("38000") + Decimal("32000") + Decimal("225"), cogs
    acts = {r["action"] for r in db.all("SELECT action FROM audit_log")}
    assert {"purchase.create", "purchase.approve", "purchase.flag", "bill.pay"} <= acts


def test_waste_dispatch_expense(db: Db) -> None:
    dawit, hanna, meron = who(db, "Dawit Alemu"), who(db, "Hanna Tesfaye"), who(db, "Meron Girma")
    s.log_purchase(db, dawit, BOLE, "tomato", 20, 40, vendor_name="Merkato Fresh Produce")
    s.review_purchase(db, hanna, db.scalar("SELECT id FROM purchase WHERE item_id='tomato'"), "APPROVE")
    db.update("branch_stock", {"branch_id": BOLE, "item_id": "tomato"}, {"reorder_point": 12, "is_tracked": True})
    try:
        s.log_waste(db, dawit, BOLE, "tomato", 1, "INVENTORY_THEFT")
        raise AssertionError("theft without note accepted")
    except s.Invalid:
        pass
    w = s.log_waste(db, dawit, BOLE, "tomato", 2.5, "SPOILAGE")
    assert D(w["loss_value"]) == Decimal("100.00")
    s.decide_waste(db, hanna, w["id"], True)
    d = s.request_dispatch(db, meron, BOLE, "tomato", 6, to_location="KITCHEN_LINE")
    s.decide_dispatch(db, hanna, d["id"], True)
    on_hand = D(db.scalar("SELECT on_hand FROM branch_stock WHERE branch_id = ? AND item_id = 'tomato'", (BOLE,)))
    assert on_hand == Decimal("11.5"), on_hand
    assert db.one("SELECT is_low_stock FROM v_branch_stock_status WHERE branch_id = ? AND item_id = 'tomato'", (BOLE,))["is_low_stock"]
    assert events(db, "stock.low"), "low-stock alert not emitted"
    big = s.request_dispatch(db, meron, BOLE, "tomato", 50, to_branch_id=PIA)
    try:
        s.decide_dispatch(db, hanna, big["id"], True)
        raise AssertionError("over-dispatch accepted")
    except s.Conflict:
        pass
    t = s.request_dispatch(db, meron, BOLE, "tomato", 3, to_branch_id=PIA)
    s.decide_dispatch(db, hanna, t["id"], True)
    s.receive_transfer(db, who(db, "Meron Haile", PIA), t["id"])
    assert D(db.scalar("SELECT on_hand FROM branch_stock WHERE branch_id = ? AND item_id = 'tomato'", (PIA,))) == 3
    e = s.log_expense(db, dawit, BOLE, "Bajaj to Merkato", "TRANSPORT", 250, "CASH", petty_cash=True)
    assert e["review_status"] == "PENDING"
    assert D(db.scalar("SELECT balance FROM v_account_balance WHERE money_account_id = 'ACC-BOL-PETTY'")) == Decimal("-250.00")
    waste_pnl = D(db.scalar("SELECT sum(amount) FROM v_pnl_monthly WHERE section = 'WASTE'"))
    assert waste_pnl == Decimal("100.00")


def test_hr_attendance_payroll_finance(db: Db) -> None:
    hanna = who(db, "Hanna Tesfaye")
    meron = who(db, "Meron Girma")
    abebe = who(db, "Abebe Kebede")
    # a Monday two weeks ago, scheduled EVENING 14:00–22:00 Addis
    d0 = date.today() - timedelta(days=date.today().weekday() + 14)
    db.insert("schedule_entry", {"id": "sch-1", "org_id": "STORE-01", "branch_id": BOLE, "employee_id": meron.user_id,
                                 "work_date": d0.isoformat(), "shift_code": "EVENING", "status": "PUBLISHED"})
    at_in = datetime(d0.year, d0.month, d0.day, 14, 12, tzinfo=s.ADDIS)        # 12 min late
    at_out = datetime(d0.year, d0.month, d0.day, 23, 0, tzinfo=s.ADDIS)        # 1 h overtime, after 22:00
    a = s.clock_in(db, meron, meron.user_id, at_in.isoformat())
    assert a["late_minutes"] == 12 and a["schedule_entry_id"] == "sch-1"
    assert db.scalar("SELECT count(*) FROM performance_log WHERE log_type = 'LATENESS'") == 1
    a = s.clock_out(db, hanna, meron.user_id, at_out.isoformat())
    assert D(a["overtime_hours"]) == Decimal("0.80") and D(a["overtime_multiplier"]) == Decimal("1.75"), a   # 8.8 h worked
    month = d0.isoformat()[:7]
    last_day = (date(d0.year + d0.month // 12, d0.month % 12 + 1, 1) - timedelta(days=1)).isoformat()   # the shift can be on the 29th–31st
    run = s.calculate_payroll(db, hanna, month, BOLE, today=last_day)
    slip = db.one("SELECT * FROM payslip WHERE payroll_run_id = ? AND employee_id = ?", (run["id"], meron.user_id))
    # Meron: HOURLY 42 ETB → base 8 h × 42 = 336; OT 0.8 × 42 × 1.75 = 58.80
    assert D(slip["base_pay"]) == Decimal("336.00") and D(slip["overtime_pay"]) == Decimal("58.80"), slip
    hanna_slip = db.one("SELECT * FROM payslip WHERE payroll_run_id = ? AND employee_id = ?", (run["id"], hanna.user_id))
    assert D(hanna_slip["pension_employee"]) == (D(hanna_slip["base_pay"]) * Decimal("0.07")).quantize(Decimal("0.01"))
    s.approve_payroll(db, hanna, run["id"])
    assert events(db, "fin.payroll")[-1]["payload"]["month"] == month
    paid = s.pay_payroll(db, abebe, run["id"], "ACC-BANK")
    assert paid["status"] == "PAID"
    paye = db.one("SELECT * FROM tax_filing WHERE kind = 'PAYE'")
    assert D(paye["amount_due"]) == D(run["total_income_tax"])
    opex = D(db.scalar("SELECT amount FROM v_pnl_monthly WHERE category = 'PAYROLL'"))
    assert opex == D(run["total_gross"]) + D(run["total_pension_employer"])


def test_permissions_and_identity(db: Db) -> None:
    perms = lambda name: {r["permission_code"] for r in db.all(
        "SELECT permission_code FROM v_user_permission v JOIN app_user u ON u.id = v.user_id WHERE u.full_name = ?", (name,))}
    assert "purchase.review" in perms("Hanna Tesfaye") and "admin.access" not in perms("Hanna Tesfaye")
    assert "kds.update" in perms("Tigist Mengistu") and "pos.sell" not in perms("Tigist Mengistu")
    assert "pos.sell" in perms("Meron Girma") and "purchase.review" not in perms("Meron Girma")
    assert "fin.bill_pay" in perms("Mahlet Assefa")
    one = lambda m, e, l: db.scalar("SELECT canonical_id FROM legacy_id_map WHERE module = ? AND entity_type = ? AND legacy_id = ?", (m, e, l))
    hanna = db.scalar("SELECT id FROM app_user WHERE full_name = 'Hanna Tesfaye'")
    assert one("SALES", "user", "u-hanna") == one("MGR", "user", "BM-001") == one("HR", "user", "EMP-001") == hanna
    assert one("ADMIN", "menu_item", "DORO_WAT") == "doro-wat" and one("HR", "branch", "BR-PIASSA-02") == "BR-PIA"
    s.audit(db, s.Actor.load(db, hanna), "SYSTEM", "test.write", "test", None, "probe")
    try:
        if db.dialect == "postgres":
            with db.conn.transaction():          # savepoint, so the failed UPDATE doesn't poison the test transaction
                db.execute("UPDATE audit_log SET action = 'x'")
        else:
            db.execute("UPDATE audit_log SET action = 'x'")
        raise AssertionError("audit_log was updatable")
    except AssertionError:
        raise
    except Exception as e:  # noqa: BLE001
        assert "append-only" in str(e)


def test_restock_manager_to_purchases(db: Db) -> None:
    hanna = who(db, "Hanna Tesfaye")             # branch manager asks
    dawit = who(db, "Dawit Alemu")               # Purchases team buys
    sent = s.request_restock(db, hanna, BOLE, [{"itemId": "beef", "quantity": 20}, {"itemId": "onion", "quantity": 15, "note": "red ones"}],
                             note="for the weekend")
    assert [r["status"] for r in sent] == ["OPEN", "OPEN"] and len(s.restock_list(db, BOLE)) == 2
    beef = next(r for r in sent if r["itemId"] == "beef")
    onion = next(r for r in sent if r["itemId"] == "onion")
    assert onion["note"] == "red ones" and beef["note"] == "for the weekend" and beef["requestedByName"] == "Hanna Tesfaye"
    # asking again while it waits updates the same request
    again = s.request_restock(db, hanna, BOLE, [{"itemId": "beef", "quantity": 25}])
    assert again[0]["id"] == beef["id"] and again[0]["quantity"] == 25 and len(s.restock_list(db, BOLE)) == 2
    assert events(db, "restock"), "Purchases is told"

    # Purchases marks onions ordered, then buys part of the beef (no request named: linked by item)
    assert s.update_restock(db, dawit, onion["id"], "ORDERED")["status"] == "ORDERED"
    p1 = s.log_purchase(db, dawit, BOLE, "beef", 10, 650, vendor_name="Akaki Butchery")
    assert p1["restock_request_id"] == beef["id"]
    r = s.restock_list(db, BOLE, ids=[beef["id"]])[0]
    assert r["status"] == "OPEN" and r["bought"] == 10
    # the rest, named explicitly → done
    p2 = s.log_purchase(db, dawit, BOLE, "beef", 15, 650, vendor_name="Akaki Butchery", restock_request_id=beef["id"])
    assert s.restock_list(db, BOLE, ids=[beef["id"]])[0]["status"] == "DONE"
    # the manager rejects the second purchase → the request is open again
    s.review_purchase(db, hanna, p2["id"], "REJECT", "wrong cut")
    r = s.restock_list(db, BOLE, ids=[beef["id"]])[0]
    assert r["status"] == "OPEN" and r["bought"] == 10, r
    # deleting the first (within the undo window) takes it back to 0
    s.delete_record(db, dawit, "purchase", p1["id"], False)
    assert s.restock_list(db, BOLE, ids=[beef["id"]])[0]["bought"] == 0
    s.restore_record(db, dawit, "purchase", p1["id"], False)
    assert s.restock_list(db, BOLE, ids=[beef["id"]])[0]["bought"] == 10

    # can't get it: needs a reason; then the manager can reopen or cancel
    try:
        s.update_restock(db, dawit, onion["id"], "DECLINE", "")
        raise AssertionError("declined without a reason")
    except s.Invalid:
        pass
    d = s.update_restock(db, dawit, onion["id"], "DECLINE", "Merkato is closed today")
    assert d["status"] == "DECLINED" and d["reason"] == "Merkato is closed today" and d["handledByName"] == "Dawit Alemu"
    assert s.update_restock(db, hanna, onion["id"], "REOPEN")["status"] == "OPEN"
    assert s.update_restock(db, hanna, onion["id"], "CANCEL")["status"] == "CANCELLED"
    # a purchase of onions now doesn't attach to the cancelled request
    p3 = s.log_purchase(db, dawit, BOLE, "onion", 5, 60, vendor_name="Merkato Fresh Produce")
    assert p3["restock_request_id"] is None
    # a purchase in another unit (grams) counts in the item's unit
    s.log_purchase(db, dawit, BOLE, "beef", 15000, 0.65, unit="g", vendor_name="Akaki Butchery")
    assert s.restock_list(db, BOLE, ids=[beef["id"]])[0]["status"] == "DONE"


def test_dispatch_from_purchases(db: Db) -> None:
    dawit = who(db, "Dawit Alemu")               # Purchases team, Bole
    hanna = who(db, "Hanna Tesfaye")             # Bole's manager
    s.review_purchase(db, hanna, s.log_purchase(db, dawit, BOLE, "beef", 10, 650, vendor_name="Akaki Butchery")["id"], "APPROVE")
    d = s.request_dispatch(db, dawit, BOLE, "beef", 2, to_location="KITCHEN_LINE", note="for lunch", client_ref="c-1")
    again = s.request_dispatch(db, dawit, BOLE, "beef", 2, to_location="KITCHEN_LINE", note="for lunch", client_ref="c-1")
    assert again["id"] == d["id"], "a retried send is saved once"
    lst = s.dispatch_list(db, BOLE, "2000-01-01")
    assert [x["id"] for x in lst] == [d["id"]] and lst[0]["note"] == "for lunch" and lst[0]["requestedByName"] == "Dawit Alemu"
    assert lst[0]["destination"] == "KITCHEN_LINE" and lst[0]["status"] == "PENDING"
    assert d["id"] in [r["entity_id"] for r in db.all("SELECT entity_id FROM v_manager_queue WHERE branch_id = ?", (BOLE,))]
    assert not s.dispatch_list(db, PIA, "2000-01-01"), "only this branch's manager sees it"
    for bad in ({"to_location": "STORE_ROOM"}, {"to_location": "NOWHERE"}, {"to_branch_id": BOLE}, {"to_branch_id": "BR-XYZ"}, {},
                {"to_location": "BAR", "to_branch_id": PIA}):
        try:
            s.request_dispatch(db, dawit, BOLE, "beef", 1, **bad)
            raise AssertionError(f"accepted {bad}")
        except s.Invalid:
            pass
    # sent to a chosen manager: only this branch's managers; with one manager it goes to them
    assert d["assigned_to"] == hanna.user_id and lst[0]["assignedToName"] == "Hanna Tesfaye"
    assert [m["full_name"] for m in s.branch_managers(db, BOLE)] == ["Hanna Tesfaye"]
    piassa_mgr = db.scalar("SELECT id FROM app_user WHERE role_code = 'BRANCH_MANAGER' AND home_branch_id = ? LIMIT 1", (PIA,))
    try:
        s.request_dispatch(db, dawit, BOLE, "beef", 1, to_location="BAR", assigned_to=piassa_mgr)
        raise AssertionError("sent to another branch's manager")
    except s.Invalid:
        pass
    t = s.request_dispatch(db, dawit, BOLE, "beef", 1, to_branch_id=PIA)
    tl = next(x for x in s.dispatch_list(db, BOLE, "2000-01-01") if x["id"] == t["id"])
    assert tl["toBranchId"] == PIA and tl["toBranchName"]
    # only the sender cancels, only while pending
    try:
        s.cancel_dispatch(db, hanna, t["id"])
        raise AssertionError("someone else cancelled it")
    except s.ServiceError:
        pass
    s.cancel_dispatch(db, dawit, t["id"])
    assert t["id"] not in [x["id"] for x in s.dispatch_list(db, BOLE, "2000-01-01")]
    on = D(db.scalar("SELECT on_hand FROM branch_stock WHERE branch_id = ? AND item_id = 'beef'", (BOLE,)))
    try:
        s.decide_dispatch(db, dawit, d["id"], True)
        raise AssertionError("the clerk approved their own dispatch")
    except s.ServiceError as e:
        assert "manager" in str(e)
    s.decide_dispatch(db, hanna, d["id"], True)
    assert D(db.scalar("SELECT on_hand FROM branch_stock WHERE branch_id = ? AND item_id = 'beef'", (BOLE,))) == on - 2
    try:
        s.cancel_dispatch(db, dawit, d["id"])
        raise AssertionError("cancelled after the decision")
    except s.Conflict:
        pass
    x = next(x for x in s.dispatch_list(db, BOLE, "2000-01-01") if x["id"] == d["id"])
    assert x["status"] == "APPROVED" and x["approvedByName"] == "Hanna Tesfaye"


def test_restock_minimums(db: Db) -> None:
    hanna = who(db, "Hanna Tesfaye")
    db.execute("INSERT INTO branch_stock (org_id, branch_id, item_id, on_hand, reorder_point) VALUES ('STORE-01', ?, 'onion', 12, 20)", (BOLE,))
    assert db.scalar("SELECT is_low_stock FROM v_branch_stock_status WHERE branch_id = ? AND item_id = 'onion'", (BOLE,))
    out = s.set_minimums(db, hanna, BOLE, [{"itemId": "onion", "minimum": 10}, {"itemId": "oil", "minimum": 1}])
    assert {o["itemId"] for o in out} == {"onion", "oil"}
    assert not db.scalar("SELECT is_low_stock FROM v_branch_stock_status WHERE branch_id = ? AND item_id = 'onion'", (BOLE,)), "12 kg is above 10"
    assert D(db.scalar("SELECT reorder_point FROM branch_stock WHERE branch_id = ? AND item_id = 'oil'", (BOLE,))) == 1, "row created"
    assert s.set_minimums(db, hanna, BOLE, [{"itemId": "onion", "minimum": 10}]) == [], "unchanged → nothing"
    assert s.set_minimums(db, hanna, BOLE, [{"itemId": "onion", "minimum": 0}])[0]["minimum"] == 0, "0 is allowed"
    try:
        s.set_minimums(db, hanna, BOLE, [{"itemId": "onion", "minimum": -1}])
        raise AssertionError("negative accepted")
    except s.Invalid:
        pass


def test_owners_need_a_second_owner(db: Db) -> None:
    selam = who(db, "Selam Girma")                       # the Owner (the oldest System Admin became the Owner)
    assert selam.role == "OWNER"
    abebe = who(db, "Abebe Kebede")                      # a System Admin
    # alone: adding a co-owner happens at once
    c = own.request_change(db, selam, "ADD", full_name="Yared Tesfaye", username="yared.t", branch_id=BOLE, password="partner-pass-1")
    assert c["status"] == "APPLIED"
    yared_id = db.scalar("SELECT id FROM app_user WHERE username = 'yared.t'")
    assert db.scalar("SELECT role_code FROM app_user WHERE id = ?", (yared_id,)) == "OWNER"
    yared = s.Actor.load(db, yared_id, BOLE)
    # two Owners: adding a third waits for the other one
    c = own.request_change(db, selam, "ADD", target_user_id=abebe.user_id)
    assert c["status"] == "PENDING" and db.scalar("SELECT role_code FROM app_user WHERE id = ?", (abebe.user_id,)) == "ADMIN"
    assert own.waiting_for(db, yared) == 1 and own.waiting_for(db, selam) == 0
    fails(lambda: own.approve(db, selam, c["id"]), s.Forbidden)            # can't approve your own request
    fails(lambda: own.apply_after_wait(db, selam, c["id"]), s.Conflict)    # the 7 days haven't passed
    fails(lambda: own.request_change(db, selam, "ADD", target_user_id=abebe.user_id), s.Conflict)   # already waiting
    fails(lambda: own.approve(db, abebe, c["id"]), s.Forbidden)            # a System Admin can't decide
    assert own.approve(db, yared, c["id"])["status"] == "APPLIED"
    assert db.scalar("SELECT role_code FROM app_user WHERE id = ?", (abebe.user_id,)) == "OWNER"
    abebe = s.Actor.load(db, abebe.user_id, BOLE)
    # removing: the one being removed can agree; nobody can approve their own request
    r = own.request_change(db, selam, "REMOVE", target_user_id=abebe.user_id)
    assert own.reject(db, yared, r["id"], "we still need him")["status"] == "REJECTED"
    assert db.scalar("SELECT is_active FROM app_user WHERE id = ?", (abebe.user_id,))
    r = own.request_change(db, selam, "REMOVE", target_user_id=abebe.user_id)
    assert own.approve(db, abebe, r["id"])["status"] == "APPLIED"
    assert not db.scalar("SELECT is_active FROM app_user WHERE id = ?", (abebe.user_id,))
    # a partner who doesn't answer: after 7 days the one who asked can apply it
    r = own.request_change(db, selam, "RESET_PASSWORD", target_user_id=yared_id, password="new-pass-123")
    fails(lambda: own.cancel(db, yared, r["id"]), s.Forbidden)
    db.execute("UPDATE owner_change SET wait_until = '2000-01-01T00:00:00Z' WHERE id = ?", (r["id"],))
    assert own.apply_after_wait(db, selam, r["id"])["status"] == "APPLIED"
    assert "passwordHash" not in (db.scalar("SELECT payload FROM owner_change WHERE id = ?", (r["id"],)) or "")
    # the last Owner can't be removed; you can't reset your own password here
    r = own.request_change(db, selam, "REMOVE", target_user_id=selam.user_id)    # leaving: Yared agrees
    own.approve(db, yared, r["id"])
    fails(lambda: own.request_change(db, yared, "REMOVE", target_user_id=yared_id), s.Conflict)
    fails(lambda: own.request_change(db, yared, "RESET_PASSWORD", target_user_id=yared_id, password="xxxxxxxxx"), s.Invalid)
    # usernames are checked, also against waiting requests
    fails(lambda: own.request_change(db, yared, "ADD", full_name="X Y", username="hanna.t", branch_id=BOLE, password="12345678"), s.Conflict)


def test_ingredients_used_flow(db: Db) -> None:
    """Kitchen confirms what each dish really used: stock follows the cook, not the recipe; alerts carry the dish."""
    meron, kitchen = who(db, "Meron Girma"), who(db, "Tigist Mengistu")
    hanna = who(db, "Hanna Tesfaye")
    for item, have, minimum in (("chicken", 3, 2), ("onion", 10, 2)):
        if not db.update("branch_stock", {"branch_id": BOLE, "item_id": item}, {"on_hand": have, "reorder_point": minimum, "is_tracked": True}):
            db.insert("branch_stock", {"org_id": meron.org_id, "branch_id": BOLE, "item_id": item, "on_hand": have, "reorder_point": minimum,
                                       "is_tracked": True})
    o = s.create_order(db, meron, BOLE, "DINE_IN", [{"menu_item_id": "doro-wat", "quantity": 2}], table_number="4")
    t = s.send_to_kitchen(db, meron, o["id"])
    ing = s.ticket_ingredients(db, kitchen, t["id"])
    assert ing["needed"] and len(ing["dishes"]) == 1
    dish = ing["dishes"][0]
    exp = {i["itemId"]: i["expected"] for i in dish["ingredients"]}
    assert exp["chicken"] == 0.5 and exp["onion"] == 0.6, exp        # recipe × 2 portions
    assert ing["items"] and ing["units"]["kg"]["en"]
    s.kds_command(db, kitchen, t["id"], "status", {"status": "PREPARING"})
    out = s.kds_command(db, kitchen, t["id"], "status", {"status": "READY", "usage": [
        {"ticketItemId": dish["ticketItemId"], "itemId": "chicken", "actual": 1.5},          # the cook used more
        {"ticketItemId": dish["ticketItemId"], "itemId": "onion", "actual": 0.5},
    ]})
    assert out["ticket"]["status"] == "READY"
    assert D(db.scalar("SELECT on_hand FROM branch_stock WHERE branch_id = ? AND item_id = 'chicken'", (BOLE,))) == Decimal("1.5")
    assert D(db.scalar("SELECT on_hand FROM branch_stock WHERE branch_id = ? AND item_id = 'onion'", (BOLE,))) == Decimal("9.5")
    rows = db.all("SELECT * FROM dish_ingredient_usage WHERE ticket_id = ? ORDER BY inventory_item_id", (t["id"],))
    assert [(r["inventory_item_id"], float(r["expected_qty"]), float(r["actual_qty"])) for r in rows] == [("chicken", 0.5, 1.5), ("onion", 0.6, 0.5)]
    warn = {w["itemId"]: w for w in out["stockWarnings"]}
    assert warn["chicken"]["low"] and "onion" not in warn
    low = [e for e in events(db, "stock.low") if e["payload"].get("dish")]
    assert low and "used in Doro Wat #" in low[-1]["payload"]["message"], low
    assert low[-1]["payload"]["message"].startswith("Chicken stock low"), low[-1]["payload"]["message"]
    # the broadcast to other screens doesn't carry the kitchen-only warnings
    assert "stockWarnings" not in events(db, "kds.ticket")[-1]["payload"]
    # back and forth: nothing is deducted twice, and the step has nothing left to ask
    s.kds_command(db, kitchen, t["id"], "status", {"status": "PREPARING"})
    s.kds_command(db, kitchen, t["id"], "status", {"status": "READY", "usage": [
        {"ticketItemId": dish["ticketItemId"], "itemId": "chicken", "actual": 1}]})
    assert D(db.scalar("SELECT on_hand FROM branch_stock WHERE branch_id = ? AND item_id = 'chicken'", (BOLE,))) == Decimal("1.5")
    assert not s.ticket_ingredients(db, kitchen, t["id"])["dishes"]
    # a bad entry rolls everything back (the caller's transaction): the dish is not marked ready
    o2 = s.create_order(db, meron, BOLE, "TAKEOUT", [{"menu_item_id": "shiro", "quantity": 1}])
    t2 = s.send_to_kitchen(db, meron, o2["id"])
    d2 = s.ticket_ingredients(db, kitchen, t2["id"])["dishes"][0]
    fails(lambda: s.kds_command(db, kitchen, t2["id"], "status", {"status": "READY", "usage": [
        {"ticketItemId": d2["ticketItemId"], "itemId": "shiro", "actual": -1}]}), s.Invalid)
    # the manager sees which dish took it, and the owner sees it on the sale
    mgr = s.last_kitchen_use(db, BOLE)
    assert any(r["itemId"] == "chicken" and r["dish"] == "Doro Wat" and r["text"] == "1.5 pcs" for r in mgr), mgr
    assert len(s.usage_for_order(db, o["id"])) == 2
    # recipes can be changed
    s.set_recipe(db, hanna, "shiro", [{"itemId": "shiro", "quantity": 0.12}, {"itemId": "garlic", "quantity": 10, "unit": "g"}])
    assert s.recipe_of(db, "shiro") == [{"itemId": "garlic", "quantity": 10.0, "unit": "g"}, {"itemId": "shiro", "quantity": 0.12, "unit": "kg"}]
    assert s.fmt_qty(Decimal("0.5"), "kg") == "500g" and s.fmt_qty(Decimal("1.2"), "kg") == "1.2kg"


def test_new_ingredient_list(db: Db) -> None:
    from eirsha_api import catalogue as cat
    ids = {r["id"] for r in cat.rows()}
    assert len(ids) == len(cat.rows()), "duplicate ids"
    live = {r["id"] for r in db.all("SELECT id FROM inventory_item WHERE deleted_at IS NULL")}
    assert ids <= live, ids - live
    for old in cat.RETIRED:
        assert db.scalar("SELECT deleted_at FROM inventory_item WHERE id = ?", (old,)), old
    assert "kibbeh" in live and "detergent" in live                     # kept: renamed ingredient, non-ingredient supplies
    assert db.scalar("SELECT text FROM i18n_text WHERE key = 'inv.kibbeh' AND lang = 'en' AND org_id IS NULL") == "Butter (kibbeh)"
    assert db.scalar("SELECT text FROM i18n_text WHERE key = 'inv.beer-st-george' AND lang = 'am'") == "St. George"
    assert D(db.scalar("SELECT reorder_point FROM branch_stock WHERE branch_id = ? AND item_id = 'sd-coca-cola'", (BOLE,))) == 1
    assert db.scalar("SELECT main_category_code FROM inventory_item WHERE id = 'avocado'") == "VEGETABLES"
    m.ingredient_catalogue(db)                                          # safe to repeat
    m.starter_recipes(db)
    assert db.scalar("SELECT count(*) FROM recipe_component WHERE menu_item_id = 'doro-wat'") == 8


def test_dispatch_settles_purchases(db: Db) -> None:
    """Approving a dispatch approves the purchases of that item still waiting, so nothing stays pending."""
    dawit, hanna = who(db, "Dawit Alemu"), who(db, "Hanna Tesfaye")
    db.update("branch_stock", {"branch_id": BOLE, "item_id": "potato"}, {"on_hand": 0})
    p = s.log_purchase(db, dawit, BOLE, "potato", 20, 30, vendor_name="Merkato Fresh Produce")
    assert p["review_status"] == "PENDING"
    d = s.request_dispatch(db, dawit, BOLE, "potato", 8, to_location="KITCHEN_LINE")
    out = s.decide_dispatch(db, hanna, d["id"], True)
    assert out["status"] == "APPROVED" and out["approvedPurchases"] == [p["id"]]
    assert db.scalar("SELECT review_status FROM purchase WHERE id = ?", (p["id"],)) == "APPROVED"
    assert D(db.scalar("SELECT on_hand FROM branch_stock WHERE branch_id = ? AND item_id = 'potato'", (BOLE,))) == 12
    assert db.scalar("SELECT count(*) FROM bill_line WHERE purchase_id = ?", (p["id"],)) == 1    # Finance gets the bill as usual
    # rejecting leaves purchases alone (the stock was still bought)
    p2 = s.log_purchase(db, dawit, BOLE, "potato", 5, 30, vendor_name="Merkato Fresh Produce")
    d2 = s.request_dispatch(db, dawit, BOLE, "potato", 50, to_location="KITCHEN_LINE")
    s.decide_dispatch(db, hanna, d2["id"], False, "Too much")
    assert db.scalar("SELECT review_status FROM purchase WHERE id = ?", (p2["id"],)) == "PENDING"
    # owner details
    det = s.transaction_detail(db, hanna.org_id, "purchase", p["id"])
    assert det["status"]["code"] == "APPROVED" and det["status"]["decidedBy"]["name"] == "Hanna Tesfaye"
    assert det["lines"][0]["item"] == "Potatoes" and det["createdBy"]["name"] == "Dawit Alemu"


def test_reset_keeps_setup_and_one_login(db: Db) -> None:
    """The one-time reset: all history and every other account go; the setup and the kept login stay."""
    from eirsha_api import erase
    test_ingredients_used_flow(db)                     # orders, kitchen usage, stock movements, alerts …
    test_dispatch_settles_purchases(db)                # purchases, bills, dispatches
    keep = "selam.g"
    menu, items = db.scalar("SELECT count(*) FROM menu_item"), db.scalar("SELECT count(*) FROM inventory_item")
    recipes, vendors = db.scalar("SELECT count(*) FROM recipe_component"), db.scalar("SELECT count(*) FROM vendor")
    db.conn.commit()                                   # the reset opens its own transaction
    erase.erase_demo(db, keep, ("system.reset", "reset-test"), branches=True)
    for t in erase.HISTORY:
        if erase._has_table(db, t):
            assert db.scalar(f"SELECT count(*) FROM {t}") == 0, t
    assert [r["username"] for r in db.all("SELECT username FROM app_user")] == [keep]
    assert db.scalar("SELECT count(*) FROM menu_item") == menu and db.scalar("SELECT count(*) FROM inventory_item") == items
    assert db.scalar("SELECT count(*) FROM recipe_component") == recipes and db.scalar("SELECT count(*) FROM vendor") == vendors
    assert db.scalar("SELECT 1 FROM audit_log WHERE action = 'system.reset' AND entity_id = 'reset-test'")
    assert erase.RESETS == []                                  # done: nothing erases at start any more
    assert db.scalar("SELECT count(*) FROM audit_log WHERE action IN ('system.erase_demo', 'system.reset')") >= 1
    # the branches went too, with everything that belonged to them; the kept account belongs to no branch
    for t in ("branch", "branch_stock", "stock_location", "dining_table", "menu_item_branch_price", "receipt_config", "auth_session"):
        assert db.scalar(f"SELECT count(*) FROM {t}") == 0, t
    assert db.scalar("SELECT count(*) FROM money_account WHERE branch_id IS NOT NULL") == 0
    assert db.scalar("SELECT count(*) FROM money_account") > 0                       # head-office accounts stay
    kid = db.one("SELECT * FROM app_user")
    assert kid["home_branch_id"] is None
    assert db.scalar("SELECT count(*) FROM v_user_permission WHERE user_id = ? AND permission_code = 'admin.branches_manage'", (kid["id"],))
    # a branch added by hand gets everything it needs
    with db.tx():
        db.insert("branch", {"id": "br-new", "org_id": kid["org_id"], "code": "BOL", "name": "Bole", "is_active": True, "opened_on": "2026-11-20"})
        s.setup_branch(db, kid["org_id"], "br-new", "bol", "Bole")
        s.setup_branch(db, kid["org_id"], "br-new", "bol", "Bole")                   # safe to repeat
    assert db.scalar("SELECT count(*) FROM stock_location WHERE branch_id = 'br-new'") == 6
    assert db.scalar("SELECT count(*) FROM money_account WHERE branch_id = 'br-new'") == 2
    assert db.scalar("SELECT count(*) FROM branch_stock WHERE branch_id = 'br-new'") == items - 5    # every item but the 5 retired
    assert D(db.scalar("SELECT reorder_point FROM branch_stock WHERE branch_id = 'br-new' AND item_id = 'onion'")) == 10
    assert db.scalar("SELECT count(*) FROM v_branch_menu WHERE branch_id = 'br-new'") == menu        # the menu is there at once


test_reset_keeps_setup_and_one_login.own_tx = True    # type: ignore[attr-defined]


def test_branch_chooses_its_stock(db: Db) -> None:
    """Only the stock a branch uses gets low-stock alerts; a new branch uses nothing until its manager chooses."""
    hanna, kitchen, meron = who(db, "Hanna Tesfaye"), who(db, "Tigist Mengistu"), who(db, "Meron Girma")
    s.set_tracked(db, hanna, BOLE, ["chicken", "onion"])
    tracked = {r["item_id"] for r in db.all("SELECT item_id FROM branch_stock WHERE branch_id = ? AND is_tracked", (BOLE,))}
    assert tracked == {"chicken", "onion"}
    for item in ("chicken", "garlic"):                   # garlic: not used here
        if not db.update("branch_stock", {"branch_id": BOLE, "item_id": item}, {"on_hand": 1, "reorder_point": 2}):
            db.insert("branch_stock", {"org_id": hanna.org_id, "branch_id": BOLE, "item_id": item, "on_hand": 1, "reorder_point": 2})
    n = len(events(db, "stock.low"))
    s.apply_stock(db, kitchen, BOLE, "garlic", Decimal("-0.5"), "SALE_DEPLETION", alert={"dish": "x", "orderNumber": "1", "used": "0.5", "unit": "kg"})
    assert len(events(db, "stock.low")) == n                                  # untracked: no alert
    s.apply_stock(db, kitchen, BOLE, "chicken", Decimal("-0.5"), "SALE_DEPLETION", alert={"dish": "x", "orderNumber": "1", "used": "0.5", "unit": "pcs"})
    assert len(events(db, "stock.low")) == n + 1                              # tracked: alert
    # a branch set up by hand tracks nothing until chosen
    db.insert("branch", {"id": "br-x", "org_id": hanna.org_id, "code": "XX", "name": "X", "is_active": True, "opened_on": "2026-11-23"})
    s.setup_branch(db, hanna.org_id, "br-x", "XX", "X")
    assert db.scalar("SELECT count(*) FROM branch_stock WHERE branch_id = 'br-x' AND is_tracked") == 0
    s.set_tracked(db, hanna, BOLE, [])                                        # switch everything off
    assert db.scalar("SELECT count(*) FROM branch_stock WHERE branch_id = ? AND is_tracked", (BOLE,)) == 0
    fails(lambda: s.set_tracked(db, hanna, BOLE, ["no-such-item"]), s.NotFound)


def test_no_master_password_and_owner_not_on_payroll(db: Db) -> None:
    """24 Nov regressions: a master password / demo login, and the Owner on the payroll with an invented salary."""
    owner = db.one("SELECT * FROM app_user WHERE role_code = 'OWNER' LIMIT 1")
    try:
        from eirsha_api import auth
    except ModuleNotFoundError:          # fastapi isn't installed here: the password check is tested where it is
        auth = None
    if auth:
        for pw in ("12345678", "eirsha-demo-not-this", ""):
            assert not auth.verify_secret(pw, owner["password_hash"]), pw
        assert not auth.verify_secret("12345678", None)
    # the made-up records that change left behind are undone
    db.execute("DELETE FROM employee WHERE user_id = ?", (owner["id"],))
    db.insert("employee", {"user_id": owner["id"], "org_id": owner["org_id"], "employee_no": "EMP-OWN", "hire_date": "2024-01-01",
                           "pay_type": "MONTHLY", "hourly_rate": 96.15, "monthly_salary": 20000, "status": "ACTIVE"})
    db.insert("app_user", {"id": "U-DEMO", "org_id": owner["org_id"], "full_name": "Demo User", "username": "demo", "role_code": "OWNER",
                           "is_active": True, "failed_logins": 0})
    m.undo_demo_shortcuts(db)
    assert not db.scalar("SELECT 1 FROM employee WHERE user_id = ?", (owner["id"],))
    assert db.scalar("SELECT deleted_at FROM app_user WHERE id = 'U-DEMO'")
    m.ensure_all_employees(db)
    assert not db.scalar("SELECT 1 FROM employee WHERE user_id = ?", (owner["id"],))       # the Owner isn't staff
    month = s.business_date()[:7]
    hanna = who(db, "Hanna Tesfaye")
    s.calculate_payroll(db, hanna, month)
    assert not db.scalar("SELECT 1 FROM payslip WHERE employee_id = ?", (owner["id"],))


def test_auto_clock_in_and_absent_policy(db: Db) -> None:
    meron = who(db, "Meron Girma")
    d0 = date.fromisoformat(s.business_date())     # today in Addis Ababa, the day the sign-in clock-in looks at
    # 1. Early clock-in test: scheduled EVENING (14:00), arrives at 13:30 (30 min early)
    db.insert("schedule_entry", {"id": "sch-early", "org_id": "STORE-01", "branch_id": BOLE, "employee_id": meron.user_id,
                                 "work_date": d0.isoformat(), "shift_code": "EVENING", "status": "PUBLISHED"})
    at_early = datetime(d0.year, d0.month, d0.day, 13, 30, tzinfo=s.ADDIS)
    a_early = s.clock_in(db, meron, meron.user_id, at_early.isoformat())
    assert a_early["status"] == "CLOCKED_IN"
    assert a_early["late_minutes"] == 0
    assert s._dt(a_early["clock_in"]).astimezone(s.ADDIS).strftime("%H:%M") == "13:30"   # text on SQLite, a datetime on PostgreSQL

    # Reset attendance for next test
    db.execute("DELETE FROM attendance_record WHERE employee_id = ?", (meron.user_id,))

    # 2. Arrives within 30-min interval: arrives at 14:15 (15 min late)
    at_late = datetime(d0.year, d0.month, d0.day, 14, 15, tzinfo=s.ADDIS)
    a_late = s.clock_in(db, meron, meron.user_id, at_late.isoformat())
    assert a_late["status"] == "CLOCKED_IN"
    assert a_late["late_minutes"] == 15
    assert s._dt(a_late["clock_in"]).astimezone(s.ADDIS).strftime("%H:%M") == "14:15"

    # Reset attendance for next test
    db.execute("DELETE FROM attendance_record WHERE employee_id = ?", (meron.user_id,))

    # 3. Arrives > 30 min late: arrives at 14:45 (> 30 min late for 14:00 shift) -> marked ABSENT
    at_absent = datetime(d0.year, d0.month, d0.day, 14, 45, tzinfo=s.ADDIS)
    a_absent = s.clock_in(db, meron, meron.user_id, at_absent.isoformat())
    assert a_absent["status"] == "ABSENT"
    assert a_absent["clock_in"] is None

    # 4. Auto clock-in on login
    db.execute("DELETE FROM attendance_record WHERE employee_id = ?", (meron.user_id,))
    u = db.one("SELECT * FROM app_user WHERE id = ?", (meron.user_id,))
    s_clock = s.auto_clock_in_on_login(db, u, BOLE)
    assert s_clock is not None


def test_sign_in_clocks_in_only_with_a_shift_today(db: Db) -> None:
    """24 Nov: every sign-in clocked the person in, even on a day off or from home with no shift planned."""
    hanna = who(db, "Hanna Tesfaye")                       # branch manager
    today = s.business_date()
    db.execute("DELETE FROM schedule_entry WHERE employee_id = ? AND work_date = ?", (hanna.user_id, today))
    u = db.one("SELECT * FROM app_user WHERE id = ?", (hanna.user_id,))
    assert s.auto_clock_in_on_login(db, u, BOLE) is None
    assert not db.scalar("SELECT 1 FROM attendance_record WHERE employee_id = ? AND work_date = ?", (hanna.user_id, today))
    # with a shift today she is clocked in (or marked absent, if she signs in too late for it)
    db.insert("schedule_entry", {"id": "sch-hanna", "org_id": "STORE-01", "branch_id": BOLE, "employee_id": hanna.user_id,
                                 "work_date": today, "shift_code": "EVENING", "status": "PUBLISHED"})
    rec = s.auto_clock_in_on_login(db, u, BOLE)
    assert rec and rec["status"] in ("CLOCKED_IN", "ABSENT"), rec


# ---- sign-in routes (they need FastAPI; without it only the services above are tested)

def _routes():
    try:
        from fastapi import HTTPException
        from eirsha_api import auth
        from eirsha_api.routes import auth_routes
    except ModuleNotFoundError:
        return None
    return auth_routes, auth, HTTPException


def _status(f, http_exc) -> int:
    """The HTTP status a route answers with: 200, or the code of the error it raises."""
    try:
        f()
    except http_exc as e:
        return e.status_code
    return 200


def test_sign_in_has_no_shortcuts(db: Db) -> None:
    """24 Nov: "demo" / "12345678" signed anyone in as the Owner, and the "demo" / "W-101" staff codes crashed (500)."""
    r = _routes()
    if not r:
        return
    routes, _, http_exc = r
    for name, pw in (("demo", "12345678"), ("demo", "eirsha-demo"), ("DEMO ", "12345678")):
        assert _status(lambda: routes.login(routes.PasswordLogin(username=name, password=pw), db), http_exc) == 401, name
    for code, pin in (("demo", "1234"), ("W-101", "1111"), ("NOPE-999", "0000")):
        assert _status(lambda: routes.staff_pin_login(routes.PinLogin(staffCode=code, pin=pin), db), http_exc) == 401, code
    assert not db.scalar("SELECT 1 FROM auth_session")


test_sign_in_has_no_shortcuts.own_tx = True    # type: ignore[attr-defined]  (the routes open their own transactions)


def test_wrong_pins_lock_the_staff_code(db: Db) -> None:
    """Five wrong PINs lock the code for five minutes. A wrong PIN never opens a session, clocks anyone in or
    is logged as "Signed in" (24 Nov: all three happened, and the lock never held)."""
    r = _routes()
    if not r:
        return
    routes, auth, http_exc = r
    meron = who(db, "Meron Girma")                         # sales staff
    code = db.scalar("SELECT staff_code FROM app_user WHERE id = ?", (meron.user_id,))
    db.update("app_user", {"id": meron.user_id}, {"pin_hash": auth.hash_secret("4321")})
    db.insert("schedule_entry", {"id": "sch-pin", "org_id": "STORE-01", "branch_id": BOLE, "employee_id": meron.user_id,
                                 "work_date": s.business_date(), "shift_code": "EVENING", "status": "PUBLISHED"})

    def pin(p: str) -> int:
        return _status(lambda: routes.staff_pin_login(routes.PinLogin(staffCode=code, pin=p), db), http_exc)

    assert [pin("0000") for _ in range(5)] == [401] * 5
    assert db.scalar("SELECT locked_until FROM app_user WHERE id = ?", (meron.user_id,))
    assert pin("4321") == 429                              # locked: even the right PIN has to wait
    assert not db.scalar("SELECT 1 FROM auth_session WHERE user_id = ?", (meron.user_id,))
    assert not db.scalar("SELECT 1 FROM attendance_record WHERE employee_id = ?", (meron.user_id,))
    assert not db.scalar("SELECT 1 FROM audit_log WHERE actor_user_id = ? AND action = 'auth.sign_in'", (meron.user_id,))
    db.update("app_user", {"id": meron.user_id}, {"locked_until": None})     # five minutes later
    assert pin("4321") == 200
    assert db.scalar("SELECT 1 FROM auth_session WHERE user_id = ?", (meron.user_id,))


test_wrong_pins_lock_the_staff_code.own_tx = True    # type: ignore[attr-defined]


def test_sign_in_survives_a_failed_clock_in(db: Db) -> None:
    """24 Nov: the Accountant (no home branch) got error 500 at every sign-in on PostgreSQL. The automatic clock-in
    failed inside the database, the error was hidden, and the aborted transaction then broke the sign-in itself."""
    r = _routes()
    if not r:
        return
    routes, auth, _ = r
    acc = db.one("SELECT * FROM app_user WHERE role_code = 'ACCOUNTANT' AND deleted_at IS NULL ORDER BY id LIMIT 1")
    db.update("app_user", {"id": acc["id"]}, {"password_hash": auth.hash_secret("books-2026")})
    out = routes.login(routes.PasswordLogin(username=acc["username"], password="books-2026"), db)
    assert out["accessToken"] and "clockIn" not in out     # no shift today: signed in, not clocked in
    # a shift today and a clock-in that fails in the database: the sign-in still goes through
    db.insert("schedule_entry", {"id": "sch-acc", "org_id": acc["org_id"], "branch_id": BOLE, "employee_id": acc["id"],
                                 "work_date": s.business_date(), "shift_code": "DAY", "status": "PUBLISHED"})
    real = s.clock_in
    s.clock_in = lambda d, *a, **k: d.execute("INSERT INTO attendance_record (id) VALUES (NULL)")    # type: ignore[assignment]
    try:
        out = routes.login(routes.PasswordLogin(username=acc["username"], password="books-2026"), db)
    finally:
        s.clock_in = real
    assert out["accessToken"]
    assert db.scalar("SELECT count(*) FROM auth_session WHERE user_id = ?", (acc["id"],)) == 2


test_sign_in_survives_a_failed_clock_in.own_tx = True    # type: ignore[attr-defined]


# ---- two requests at the same moment

def _at_the_same_time(db: Db, n: int, fn, times: int = 1) -> list:
    """n workers start together, each on its own connection, each running fn in `times` transactions; returns
    what fn returned or the error it raised. (PostgreSQL. The SQLite test database is one in-memory connection,
    so there the workers run one after another, which is also what SQLite's write lock does.)"""
    import threading
    results: list = []

    def work(d: Db, gate: threading.Barrier | None) -> None:
        if gate:
            gate.wait()
        for _ in range(times):
            try:
                with d.tx():
                    results.append(fn(d))
            except Exception as e:  # noqa: BLE001 — the caller checks which errors are expected
                results.append(e)

    if db.dialect != "postgres":
        for _ in range(n):
            work(db, None)
        return results
    conns = [Db.postgres(os.environ["EIRSHA_TEST_PG"]) for _ in range(n)]
    gate = threading.Barrier(n)
    workers = [threading.Thread(target=work, args=(c, gate)) for c in conns]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    for c in conns:
        c.conn.close()
    return results


def test_one_payment_per_bill_at_a_time(db: Db) -> None:
    """Two payments for one bill at the same moment (the waiter's phone and the cashier, or a retry) were both
    accepted on PostgreSQL: a 720 ETB bill was recorded as 1,440 ETB."""
    meron = who(db, "Meron Girma")
    with db.tx():
        o = s.create_order(db, meron, BOLE, "TAKEOUT", [{"menu_item_id": "doro-wat", "quantity": 1}])
    pay = [{"method": "CASH", "amount": o["total_gross"]}]
    results = _at_the_same_time(db, 2, lambda d: s.pay_order(d, meron, o["id"], pay))
    assert sorted(type(x).__name__ for x in results) == ["Conflict", "dict"], results
    assert db.scalar("SELECT count(*) FROM order_payment WHERE order_id = ? AND status = 'CAPTURED'", (o["id"],)) == 1
    assert D(db.scalar("SELECT sum(amount) FROM order_payment WHERE order_id = ?", (o["id"],))) == D(o["total_gross"])


test_one_payment_per_bill_at_a_time.own_tx = True    # type: ignore[attr-defined]


def test_stock_changes_are_not_lost(db: Db) -> None:
    """Two changes to one stock item at the same moment: on PostgreSQL the second overwrote the first, so the
    on-hand count drifted away from the stock movements (and low-stock alerts with it)."""
    hanna = who(db, "Hanna Tesfaye")
    item = db.scalar("SELECT id FROM inventory_item WHERE org_id = 'STORE-01' AND deleted_at IS NULL ORDER BY id LIMIT 1")
    with db.tx():
        s.apply_stock(db, hanna, BOLE, item, Decimal("-1"), "WASTE")      # the item's stock row exists from here on
    before = D(db.scalar("SELECT on_hand FROM branch_stock WHERE branch_id = ? AND item_id = ?", (BOLE, item)))
    results = _at_the_same_time(db, 4, lambda d: s.apply_stock(d, hanna, BOLE, item, Decimal("-1"), "WASTE"), times=10)
    assert not [x for x in results if isinstance(x, Exception)], results
    after = D(db.scalar("SELECT on_hand FROM branch_stock WHERE branch_id = ? AND item_id = ?", (BOLE, item)))
    assert before - after == 40, (before, after)


test_stock_changes_are_not_lost.own_tx = True    # type: ignore[attr-defined]


def test_hr_shows_only_my_branch(db: Db) -> None:
    """A branch manager's HR app lists only their branch and its staff, and says which HR actions they may use."""
    try:
        from eirsha_api.auth import Principal
        from eirsha_api.routes import hr
    except ModuleNotFoundError:
        return                                        # FastAPI not installed: route not testable here

    def boot(actor: s.Actor) -> dict:
        perms = frozenset(r["permission_code"] for r in db.all(
            """SELECT permission_code FROM v_user_permission WHERE user_id = ?
               AND (branch_id = ? OR branch_id IS NULL OR (SELECT scope FROM role WHERE code = ?) = 'ORG')""",
            (actor.user_id, actor.branch_id, actor.role)))
        return hr.hr_bootstrap(Principal(actor, "test", perms), db)

    b = boot(who(db, "Hanna Tesfaye"))
    assert [x["id"] for x in b["branches"]] == [BOLE], b["branches"]
    assert b["employees"] and all(e["branchId"] == BOLE for e in b["employees"])
    assert all(a["employeeId"] in {e["id"] for e in b["employees"]} for a in b["attendance"])
    assert "hr.view" in b["permissions"] and "hr.staff_manage" not in b["permissions"]   # no Deactivate / Add employee
    a = boot(who(db, "Abebe Kebede"))                 # System Admin: every branch, and may manage staff
    assert len(a["branches"]) > 1 and "hr.staff_manage" in a["permissions"]
    assert len(a["employees"]) > len(b["employees"])


def fails(f, exc) -> None:
    """f must be refused with exc."""
    try:
        f()
    except exc:
        return
    raise AssertionError("allowed")


TESTS = [test_pos_to_kds_to_zreport, test_purchase_review_bill_withholding, test_waste_dispatch_expense,
         test_hr_attendance_payroll_finance, test_permissions_and_identity, test_restock_manager_to_purchases,
         test_dispatch_from_purchases, test_restock_minimums, test_owners_need_a_second_owner,
         test_ingredients_used_flow, test_new_ingredient_list, test_dispatch_settles_purchases,
         test_reset_keeps_setup_and_one_login, test_branch_chooses_its_stock,
         test_no_master_password_and_owner_not_on_payroll, test_auto_clock_in_and_absent_policy,
         test_sign_in_clocks_in_only_with_a_shift_today, test_sign_in_has_no_shortcuts, test_wrong_pins_lock_the_staff_code,
         test_sign_in_survives_a_failed_clock_in, test_one_payment_per_bill_at_a_time, test_stock_changes_are_not_lost,
         test_hr_shows_only_my_branch]

if __name__ == "__main__":
    failed = 0
    for t in TESTS:
        db = fresh_db()
        try:
            if getattr(t, "own_tx", False):
                t(db)
            else:
                with db.tx():
                    t(db)
            print(f"PASS {t.__name__}")
        except Exception:  # noqa: BLE001
            failed += 1
            print(f"FAIL {t.__name__}")
            traceback.print_exc()
    print(f"{len(TESTS) - failed}/{len(TESTS)} passed")
    sys.exit(1 if failed else 0)
