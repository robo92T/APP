"""Real isolated, both-role QR->terminal->attendance->HR approval checks.

Do not run against live production. pytest conftest forces ephemeral SQLite.
"""
import base64
import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from main import app,SessionLocal,Employee,Account,Base
from auth import make_hash

TZ=ZoneInfo("Europe/Bratislava")
PASSWORD="QR-FLOW-TEST-ONLY-Password-2026!"

def post(c,path,headers=None,data=None):
    return c.post(path,headers=headers,json=data)

def login(c,user,password):
    r=post(c,"/api/auth/login",data={"username":user,"password":password})
    assert r.status_code==200,r.text
    return {"Authorization":"Bearer "+r.json()["access_token"]}

def issue(c,headers,action,reason):
    r=post(c,"/api/me/qr/issue",headers,{"action":action,"reason":reason})
    assert r.status_code==200,(action,reason,r.text)
    result=r.json()
    assert result["image_data_url"].startswith("data:image/png;base64,")
    assert base64.b64decode(result["image_data_url"].split(",")[1]).startswith(b"\x89PNG")
    assert result["expires_seconds"]==30
    return result

def scan(c,token,device,expect=200):
    r=post(c,"/api/qr/terminal/scan",device,{"scan_payload":token["scan_payload"]})
    assert r.status_code==expect,(expect,r.status_code,r.text)
    return r.json()

def test_qr_catalog_auth_and_employee_admin_terminal_full_roundtrip():
    # Keep an entirely separate fictitious employee; no mutation of seed data.
    with SessionLocal() as db:
        demo=Employee(name="QR Isolated Employee",start_date=date(2020,1,1),
          weekly_minutes=2400,work_days=5,annual_leave_weeks=5,active=True)
        db.add(demo);db.flush()
        employee_id=demo.id
        db.add(Account(username="qr.test.isolated",password_hash=make_hash(PASSWORD),
                       role="employee",employee_id=employee_id,active=True))
        db.commit()

    with TestClient(app) as c:
        adm=login(c,os.environ["BOOTSTRAP_ADMIN_USERNAME"],os.environ["BOOTSTRAP_ADMIN_PASSWORD"])
        emp=login(c,"qr.test.isolated",PASSWORD)
        catalog=c.get("/api/qr/catalog",headers=emp)
        assert catalog.status_code==200
        codes={item["code"] for item in catalog.json()["qr_reasons"]}
        assert {"work","lunch","doctor","accompany","service_errand","business_trip",
                "blood_donation","ocr","sick","training","paid_leave","unpaid"} <= codes
        assert {"blood_donation","service_errand"} <= {
               x["code"] for x in catalog.json()["absences"]}
        assert {"doctor_unpaid","accompany_unpaid"} <= {
               x["code"] for x in catalog.json()["absences"]}
        assert not {"doctor_unpaid","accompany_unpaid"} & codes
        assert not {"doctor_unpaid","accompany_unpaid"} & {
               x["code"] for x in catalog.json()["employee_absences"]}
        assert c.get("/api/qr/catalog").status_code==401
        assert c.get("/api/qr/admin/history",headers=emp).status_code==403

        newdev=post(c,"/api/devices",adm,{"name":"QR-Isolated-Automated-Terminal",
                                        "location":"Isolated CI, no physical camera"})
        assert newdev.status_code==200,newdev.text
        device={"X-Device-Id":str(newdev.json()["id"]),
                "X-Device-Key":newdev.json()["device_key"]}

        assert c.get("/api/me/qr/state",headers=emp).json()["state"]=="off"
        assert post(c,"/api/me/qr/issue",emp,
            {"action":"in","reason":"doctor_unpaid"}).status_code==422
        assert post(c,"/api/me/absences",emp,{
            "kind":"doctor_unpaid","start":"2027-06-08",
            "end":"2027-06-08","minutes":30,"note":"Test"}).status_code==422
        r=post(c,"/api/me/qr/issue",emp,{"action":"out","reason":"doctor"})
        assert r.status_code==409
        # Fresh arrival can select a reason other than the default 'work'.
        r=post(c,"/api/me/qr/issue",emp,{"action":"in","reason":"doctor"})
        assert r.status_code==200,r.text
        assert r.json()["reason"]=="doctor"
        # Lunch is different: it is only a break inside active work.
        r=post(c,"/api/me/qr/issue",emp,{"action":"in","reason":"lunch"})
        assert r.status_code==409

        # Admin can distinguish generated, unused and scanned codes.
        assert c.get("/api/qr/admin/audit",headers=emp).status_code==403
        empty_audit=c.get("/api/qr/admin/audit",headers=adm)
        assert empty_audit.status_code==200,empty_audit.text
        audit_before=empty_audit.json()["summary"]["generated"]
        # A first arrival is no longer locked to "Práca". Even if the
        # employee selects a wage reason, issuing alone creates no pay credit.
        initial=issue(c,emp,"in","training")
        assert initial["reason"]=="training"
        audit_after=c.get("/api/qr/admin/audit",headers=adm).json()
        assert audit_after["summary"]["generated"]==audit_before+1
        assert audit_after["summary"]["active"]>=1
        assert audit_after["issued"][0]["state"]=="active"
        assert "token_hash" not in str(audit_after)
        assert "scan_payload" not in str(audit_after)
        # A new QR invalidates the previously generated unused image.
        valid=issue(c,emp,"in","work")
        assert scan(c,initial,device,409)["detail"]
        assert post(c,"/api/qr/terminal/scan",emp,{"scan_payload":valid["scan_payload"]}).status_code==401
        actual=scan(c,valid,device)
        assert actual["accepted"] and actual["action"]=="in"
        assert scan(c,valid,device,409)["detail"]  # never a duplicate punch
        consumed_audit=c.get("/api/qr/admin/audit",headers=adm).json()
        assert any(x["id"]==valid["challenge_id"] and x["state"]=="used"
                   for x in consumed_audit["issued"])
        assert consumed_audit["summary"]["used"]>=1
        assert c.get("/api/me/qr/state",headers=emp).json()["state"]=="working"
        assert post(c,"/api/me/qr/issue",emp,{"action":"in","reason":"work"}).status_code==409

        # Out to doctor -> terminal scan -> same employee returns -> pending
        # HR absence; only admin approval adds potential payroll credit.
        out=issue(c,emp,"out","doctor")
        result=scan(c,out,device)
        assert result["action"]=="out" and result["absence_id"] is None
        status=c.get("/api/me/qr/state",headers=emp).json()
        assert status["open_reason"]=="doctor" and status["suggested_action"]=="in"
        assert post(c,"/api/me/qr/issue",emp,{"action":"in","reason":"work"}).status_code==409
        back=issue(c,emp,"in","doctor")
        returned=scan(c,back,device)
        absence_id=returned["absence_id"]
        assert absence_id and returned["review_status"]=="pending"
        own=c.get("/api/me/qr/history",headers=emp).json()
        assert any(x["absence_id"]==absence_id and x["status"]=="pending" for x in own)
        approvals=c.get("/api/absences",headers=adm).json()
        absence=next(x for x in approvals if x["id"]==absence_id)
        assert absence["kind"]=="doctor" and absence["minutes"]>=1
        assert absence["employee_id"]==employee_id and absence["status"]=="pending"
        assert c.post(f"/api/absences/{absence_id}/approve",headers=emp).status_code==403
        ok=c.post(f"/api/absences/{absence_id}/approve",headers=adm)
        assert ok.status_code==200,ok.text
        assert any(x["absence_id"]==absence_id and x["status"]=="approved"
                   for x in c.get("/api/me/qr/history",headers=emp).json())
        assert any(x["absence_id"]==absence_id and x["status"]=="approved"
                   for x in c.get("/api/qr/admin/history",headers=adm).json())

        # Lunch is a break_start/break_end pair and NEVER a paid leave.
        lunch=scan(c,issue(c,emp,"break_start","lunch"),device)
        assert lunch["action"]=="break_start" and lunch["absence_id"] is None
        state=c.get("/api/me/qr/state",headers=emp).json()
        assert state["state"]=="break"
        assert scan(c,issue(c,emp,"break_end","lunch"),device)["absence_id"] is None
        assert c.get("/api/me/qr/state",headers=emp).json()["state"]=="working"

        # Blood donation now works from the same dropdown and reports to HR.
        scan(c,issue(c,emp,"out","blood_donation"),device)
        blood=scan(c,issue(c,emp,"in","blood_donation"),device)
        blood_id=blood["absence_id"]
        assert blood_id
        blood_req=next(a for a in c.get("/api/absences",headers=adm).json() if a["id"]==blood_id)
        assert blood_req["kind"]=="blood_donation" and blood_req["status"]=="pending"
        assert c.post(f"/api/absences/{blood_id}/reject",headers=adm).status_code==200
        assert any(x["absence_id"]==blood_id and x["status"]=="rejected"
                   for x in c.get("/api/me/qr/history",headers=emp).json())

        # Service errands and OČR are recorded with their real wage/absence code,
        # but NEVER silently approved based solely on a scan.
        for kind in ("service_errand","ocr","accompany"):
            scan(c,issue(c,emp,"out",kind),device)
            outcome=scan(c,issue(c,emp,"in",kind),device)
            assert outcome["absence_id"] and outcome["review_status"]=="pending"
            row=next(a for a in c.get("/api/absences",headers=adm).json()
                     if a["id"]==outcome["absence_id"])
            assert row["kind"]==kind and row["status"]=="pending"
            if kind=="accompany":
                # Employee only says "accompany"; only HR may classify
                # that completed physical exit as unpaid before approval.
                classify_path=f"/api/qr/admin/absences/{outcome['absence_id']}/classify"
                assert post(c,classify_path,emp,{"treatment":"unpaid"}).status_code==403
                classified=post(c,classify_path,adm,{"treatment":"unpaid"})
                assert classified.status_code==200,classified.text
                assert classified.json()["kind"]=="accompany_unpaid"
                admin_transitions=c.get("/api/qr/admin/history",headers=adm).json()
                assert any(x["absence_id"]==outcome["absence_id"] and
                           x["reason"]=="accompany" and x["payroll_kind"]=="accompany_unpaid"
                           for x in admin_transitions)
                assert c.post(f"/api/absences/{outcome['absence_id']}/approve",headers=adm).status_code==200
                approved=c.get("/api/me/qr/history",headers=emp).json()
                assert any(x["absence_id"]==outcome["absence_id"] and
                           x["payroll_kind"]=="accompany_unpaid" and not x["credited"]
                           for x in approved)
                assert post(c,classify_path,adm,{"treatment":"paid"}).status_code==409
        # Expired QR cannot be used even if it is otherwise valid.
        expired=issue(c,emp,"out","work")
        with SessionLocal() as db:
            table=Base.metadata.tables["qr_challenge"]
            db.execute(update(table).where(table.c.id==expired["challenge_id"])
                       .values(expires_at=datetime.now(timezone.utc)-timedelta(seconds=5)))
            db.commit()
        assert scan(c,expired,device,409)["detail"]

        last=scan(c,issue(c,emp,"out","work"),device)
        assert last["action"]=="out"
        assert c.get("/api/me/qr/state",headers=emp).json()["state"]=="off"
        # Verify a non-"Práca" category on a fresh ARRIVAL really creates a
        # classified physical event, without fabricating a paid absence.
        new_arrival=scan(c,issue(c,emp,"in","service_errand"),device)
        assert new_arrival["accepted"] and new_arrival["reason"]=="service_errand"
        assert not new_arrival["absence_id"]
        assert c.get("/api/me/qr/state",headers=emp).json()["state"]=="working"
        print("BID_QR_E2E_PASS catalog+one-use+expiry+terminal+doctor+HR+mobile+QR-break+blood+service_errand+ocr+accompany")
    # Keep the existing shared conftest database intact for unrelated HR tests.
    from sqlalchemy import delete
    with SessionLocal() as db:
        for name in ("qr_challenge","qr_transition"):
            table=Base.metadata.tables[name]
            db.execute(delete(table).where(table.c.employee_id==employee_id))
        for name in ("event","absence","account"):
            table=Base.metadata.tables[name]
            db.execute(delete(table).where(table.c.employee_id==employee_id))
        db.execute(delete(Base.metadata.tables["employee"]).where(
            Base.metadata.tables["employee"].c.id==employee_id))
        db.commit()
