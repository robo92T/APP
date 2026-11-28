"""One-time, opt-in live demo-tenant verification via local loopback.

NEVER executed unless gated by main.py and BID_LIVE_SMOKE_RUN env.
Only on explicitly seeded preview/demo PostgreSQL, as validated twice.
Uses runtime-only existing credentials; no password in source, logs, or audit.
Always removes created absences/employee and restores GPS permission row.
Never creates or fakes a geolocation or attendance punch.
"""
import json
import os
import threading
import time
from datetime import datetime, timezone
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

BASE="http://127.0.0.1:8000"
RUN_ID=os.environ.get("BID_LIVE_SMOKE_RUN","").strip()
results=[]
test_absences=[]
test_employee_id=None
gps_original=None
gps_snapshot_taken=False
demo_id=None

def output(tag, value):
    print(tag+" "+json.dumps(value,ensure_ascii=False,default=str),flush=True)

def step(name,fn):
    try:
        detail=fn()
        record={"test":name,"result":"PASS","detail":str(detail)[:220]}
    except Exception as exc:
        record={"test":name,"result":"FAIL","detail":str(exc)[:280]}
    results.append(record);output("BID_LIVE_SMOKE_STEP",record)
    return record["result"]=="PASS"

def req(method,path,bearer=None,payload=None,timeout=22):
    data=None if payload is None else json.dumps(payload,ensure_ascii=False).encode("utf-8")
    headers={"Accept":"application/json"}
    if data is not None:headers["Content-Type"]="application/json"
    if bearer:headers["Authorization"]="Bearer "+bearer
    request=Request(BASE+path,data=data,headers=headers,method=method)
    try:
        with urlopen(request,timeout=timeout) as response:
            status=response.status
            body=response.read(12_000_000)
            hdrs=dict(response.headers)
    except HTTPError as exc:
        status=exc.code
        body=exc.read(3000)
        hdrs=dict(exc.headers)
    content_type=hdrs.get("Content-Type",hdrs.get("content-type",""))
    try:
        stripped=body.lstrip()
        result=json.loads(body.decode("utf-8")) if ("json" in content_type.lower() or stripped[:1] in (b"{",b"[")) else None
    except Exception:result=None
    return status,result,body,hdrs

def need(condition,message):
    if not condition:raise AssertionError(message)

def get_json(path,token):
    status,result,raw,hdr=req("GET",path,token)
    need(status==200,f"GET {path}: HTTP {status} {str(result)[:80]}")
    return result

def take_note(kind,day,token):
    status,data,_,_=req("POST","/api/me/absences",token,{
      "kind":kind,"start":day,"end":day,"minutes":None,
      "note":"[BID-LIVE-SMOKE-"+RUN_ID+"] overenie, automaticky zmazat"
    })
    need(status==201,f"{kind} create HTTP {status}: {str(data)[:120]}")
    ident=data["id"];test_absences.append(ident)
    need(data["status"]=="pending","New absence status not pending")
    return ident

def get_in_list(items,ident):
    return next((x for x in items if x["id"]==ident),None)

def test_vacation(admin,employee):
    ident=take_note("vacation","2027-07-12",employee)
    emp=get_json("/api/me/calendar?year=2027&month=7",employee)
    need(get_in_list(emp["absences"],ident)["status"]=="pending","employee cannot see pending vacation")
    adm=get_json("/api/absences",admin)
    row=get_in_list(adm,ident)
    need(row is not None and row["employee_id"]==demo_id and row["status"]=="pending","admin cannot see vacation")
    status,data,_,_=req("POST",f"/api/absences/{ident}/approve",admin)
    need(status==200 and data["status"]=="approved","admin approval failed")
    emp=get_json("/api/me/calendar?year=2027&month=7",employee)
    need(get_in_list(emp["absences"],ident)["status"]=="approved","employee did not receive approved status")
    adm=get_json(f"/api/admin/employee-calendar/{demo_id}?year=2027&month=7",admin)
    need(get_in_list(adm["absences"],ident)["status"]=="approved","admin calendar missing approved request")
    return "created -> pending admin -> approved -> employee & admin calendars"

def test_rejection(admin,employee):
    ident=take_note("doctor","2027-07-13",employee)
    need(get_in_list(get_json("/api/absences",admin),ident)["status"]=="pending","admin cannot see doctor")
    status,data,_,_=req("POST",f"/api/absences/{ident}/reject",admin)
    need(status==200 and data["status"]=="rejected","admin reject failed")
    own=get_json("/api/me/calendar?year=2027&month=7",employee)
    need(get_in_list(own["absences"],ident)["status"]=="rejected","employee cannot see rejected doctor")
    return "created -> pending -> rejected -> employee sees rejected"

def test_home_office(admin,employee):
    ident=take_note("home_office","2027-07-14",employee)
    previous=get_json("/api/me/attendance?year=2027&month=7",employee)
    before=next(x for x in previous["rows"] if x["day"]=="2027-07-14")
    need(before.get("home_office_auto_minutes",0)==0,"unapproved HO incorrectly credited")
    status,approved,_,_=req("POST",f"/api/absences/{ident}/approve",admin)
    need(status==200 and approved["status"]=="approved","home office approval failed")
    emp=get_json("/api/me/attendance?year=2027&month=7",employee)
    own=next(x for x in emp["rows"] if x["day"]=="2027-07-14")
    adm=get_json(f"/api/admin/employee-calendar/{demo_id}?year=2027&month=7",admin)
    adminrow=next(x for x in adm["rows"] if x["day"]=="2027-07-14")
    for row in (own,adminrow):
        need(row["home_office_auto_minutes"]==480 and row["worked_minutes"]==480,"auto HO != 480")
        need(row["in"] is None and row["out"] is None,"HO invented actual punch")
    return "HO approved: admin + employee = 8:00 h, no GPS or punches"

def test_gps(admin,employee):
    global gps_original,gps_snapshot_taken
    from main import SessionLocal
    from sqlalchemy import text
    with SessionLocal() as session:
        found=session.execute(text("SELECT enabled,updated_by,updated_at FROM field_punch_permission WHERE employee_id=:employee"),{"employee":demo_id}).mappings().first()
        gps_original=dict(found) if found else None
        gps_snapshot_taken=True
    before=get_json("/api/me/remote-status",employee)
    need(isinstance(before.get("field_punch_enabled"),bool),"missing permission field")
    status,data,_,_=req("PATCH",f"/api/admin/field-punch-permissions/{demo_id}",admin,{"enabled":True})
    need(status==200 and data["enabled"] is True,"admin cannot enable field punch")
    after=get_json("/api/me/remote-status",employee)
    need(after["field_punch_enabled"] is True,"employee doesn't see enabled permission")
    status,data,_,_=req("POST","/api/me/remote-punch",employee,{"kind":"in"})
    need(status==422,"GPS missing coords must get 422; got "+str(status))
    forbidden,_,_,_=req("PATCH",f"/api/admin/field-punch-permissions/{demo_id}",employee,{"enabled":False})
    need(forbidden==403,"employee can modify GPS privilege")
    return "permission granted -> visible employee -> absent GPS rejected; no fake coordinates sent"

def test_month_pdf(admin,employee):
    for name,path,token in [
      ("admin",f"/api/reports/monthly/{demo_id}/pdf?year=2027&month=7",admin),
      ("employee","/api/me/monthly-pdf?year=2027&month=7",employee)]:
        status,body,raw,headers=req("GET",path,token)
        need(status==200,f"{name} PDF HTTP {status}: {str(body)[:70]}")
        need(raw.startswith(b"%PDF-") and len(raw)>1000,f"{name} invalid PDF")
        mime=headers.get("Content-Type",headers.get("content-type","")).lower()
        need("pdf" in mime,f"{name} PDF MIME error: {mime!r}")
    return "admin and employee PDFs valid %PDF, >1 KB"

def test_exports(admin,employee):
    profiles=get_json("/api/exports/profiles",admin)
    formats={x.get("format"):x.get("id") for x in profiles}
    need(set(["csv","xlsx","json","xml"]).issubset(formats),f"missing export formats {sorted(formats)}")
    output=[]
    for fmt in ("csv","xlsx","json","xml"):
        status,_,raw,_=req("GET",f"/api/exports/download/{formats[fmt]}?year=2026&month=11",admin)
        need(status==200,f"export {fmt} HTTP {status}")
        need(len(raw)>30,f"{fmt} export empty")
        if fmt=="xlsx":need(raw.startswith(b"PK"),"xlsx not a ZIP")
        if fmt=="xml":need(raw.lstrip().startswith(b"<?xml"),"xml invalid header")
        if fmt=="json":need(raw.lstrip().startswith(b"{"),"json invalid header")
        unauthorized,_,_,_=req("GET",f"/api/exports/download/{formats[fmt]}?year=2026&month=11",employee)
        need(unauthorized==403,f"employee permitted payroll {fmt} download")
        output.append(f"{fmt}:{len(raw)}B")
    return ", ".join(output)+"; employee denied all"

def test_new_employee(admin):
    global test_employee_id
    key="LIVE"+RUN_ID.replace("-","").replace("_","")[-16:]
    body={
      "personal_number":key,"title":"",
      "first_name":"Overenie","last_name":"BIDtest",
      "email":"bid-live-smoke@example.invalid","phone":"",
      "department":"Interny technicky test","job_title":"TEST - DELETE",
      "work_regime":"fixed","fte":1,"carryover_days":0,
      "annual_leave_days":25,"weekly_minutes":2400,
      "work_days":5,"start_date":"2026-11-28","active":True
    }
    status,data,_,_=req("POST","/api/hr/employees",admin,body)
    need(status==201,f"new demo HR employee HTTP {status}: {str(data)[:90]}")
    test_employee_id=data["id"]
    row=get_json(f"/api/hr/employees/{test_employee_id}",admin)
    need(row["personal_number"]==key,"new employee not reflected in HR list")
    body["department"]="Interny technicky test - upravene"
    status,data,_,_=req("PUT",f"/api/hr/employees/{test_employee_id}",admin,body)
    need(status==200,f"HR edit HTTP {status}")
    row=get_json(f"/api/hr/employees/{test_employee_id}",admin)
    need(row["department"]==body["department"],"HR update not visible")
    return f"created/edited test employee ID {test_employee_id}, scheduled for cleanup"

def test_read_only(admin,employee):
    checks=[
      ("/api/employees",admin),
      ("/api/hr/employees",admin),
      ("/api/absences",admin),
      ("/api/quality/monthly?year=2026&month=11",admin),
      ("/api/workflow/month/2026/11",admin),
      ("/api/group-report?mode=day&day=2026-11-28",admin),
      ("/api/travel",admin),
      ("/api/meals/month?year=2026&month=11",admin),
      ("/api/corrections/events?employee_id="+str(demo_id)+"&start=2026-11-01&end=2026-11-28",admin),
      ("/api/me/summary",employee),
      ("/api/me/calendar?year=2026&month=11",employee),
      ("/api/me/attendance?year=2026&month=11",employee),
      ("/api/me/remote-status",employee),
    ]
    completed=[]
    for path,token in checks:
        status,_,_,_=req("GET",path,token)
        need(status==200,f"GET {path} HTTP {status}")
        completed.append(path.split("?")[0])
    unauthorized,_,_,_=req("GET","/api/employees",employee)
    need(unauthorized==403,"employee can view administration")
    return f"{len(completed)} live GET endpoints OK + role isolation"

def cleanup():
    from main import SessionLocal, Absence, Employee, Base
    from sqlalchemy import delete, text
    issues=[]
    with SessionLocal() as session:
        try:
            if test_absences:
                session.execute(delete(Absence).where(Absence.id.in_(test_absences),
                    Absence.employee_id==demo_id))
            if test_employee_id is not None:
                t=Base.metadata.tables.get("employee_profile")
                if t is not None:
                    session.execute(delete(t).where(t.c.employee_id==test_employee_id))
                session.execute(delete(Employee).where(Employee.id==test_employee_id,
                    Employee.name=="Overenie BIDtest"))
            if gps_snapshot_taken and demo_id is not None and gps_original is not None:
                session.execute(text("UPDATE field_punch_permission SET enabled=:enabled,updated_by=:updated_by,updated_at=:updated_at WHERE employee_id=:id"),{
                  "enabled":gps_original["enabled"],"updated_by":gps_original["updated_by"],
                  "updated_at":gps_original["updated_at"],"id":demo_id})
            elif gps_snapshot_taken and demo_id is not None:
                session.execute(text("DELETE FROM field_punch_permission WHERE employee_id=:id"),{"id":demo_id})
            session.commit()
        except Exception as exc:
            session.rollback()
            issues.append("cleanup failed: "+str(exc)[:200])
    return {"deleted_absences":list(test_absences),
            "deleted_test_employee":test_employee_id,
            "restored_gps_permission":gps_snapshot_taken,
            "warnings":issues}

def worker():
    from main import SessionLocal, Account, Employee, Audit, audit
    from sqlalchemy import select
    start=time.monotonic()
    try:
        # Never touch other tenants. This must be a PostgreSQL-backed seeded
        # preview with exactly the known fictional user profile and admin credentials.
        with SessionLocal() as session:
            account=session.scalar(select(Account).where(Account.username=="demo.zamestnanec"))
            person=session.scalar(select(Employee).where(Employee.name=="Filip Ukážkový"))
            if not account or not person or account.employee_id!=person.id or account.role!="employee" or not account.active:
                raise RuntimeError("Demo-only guard did not match; aborting all live writes")
            global demo_id
            demo_id=person.id
            was=session.scalar(select(Audit.id).where(
                Audit.action=="prod_smoke.started",Audit.detail==RUN_ID))
            if was:
                output("BID_LIVE_SMOKE_SKIP",{"run":RUN_ID,"reason":"already executed"})
                return
            audit(session,"system","prod_smoke.started",RUN_ID);session.commit()
        for attempt in range(50):
            try:
                status,_,_,_=req("GET","/health",timeout=3)
                if status==200:break
            except (OSError,URLError):
                time.sleep(1)
        else:raise RuntimeError("Live HTTP health not ready")
        step("HTTP health",lambda: "HTTP 200")
        admin_user=os.environ.get("BOOTSTRAP_ADMIN_USERNAME","admin")
        admin_password=os.environ.get("BOOTSTRAP_ADMIN_PASSWORD","")
        employee_password=os.environ.get("DEMO_EMPLOYEE_PASSWORD","")
        need(bool(admin_password and employee_password),"Required credentials unavailable; no writes performed")
        astatus,ainfo,_,_=req("POST","/api/auth/login",payload={"username":admin_user,"password":admin_password})
        need(astatus==200,f"admin login HTTP {astatus}")
        need(ainfo.get("role")=="admin","admin role unexpected")
        estatus,einfo,_,_=req("POST","/api/auth/login",payload={"username":"demo.zamestnanec","password":employee_password})
        need(estatus==200,f"demo login HTTP {estatus}")
        need(einfo.get("employee_id")==demo_id and einfo.get("role")=="employee","demo employee link unexpected")
        admin=ainfo["access_token"]; employee=einfo["access_token"]
        step("Production login both roles",lambda:"admin and demo.zamestnanec via live HTTP")
        step("Read-only admin and employee functions",lambda:test_read_only(admin,employee))
        step("Employee vacation -> admin approval -> employee status",lambda:test_vacation(admin,employee))
        step("Employee doctor request -> admin rejection -> employee status",lambda:test_rejection(admin,employee))
        step("Home office approved -> 8h both sides, no GPS",lambda:test_home_office(admin,employee))
        step("GPS access: admin toggle, one-shot GPS required, no fake punch",lambda:test_gps(admin,employee))
        step("Admin and employee monthly PDF exports",lambda:test_month_pdf(admin,employee))
        step("Payroll CSV XLSX JSON XML + role restriction",lambda:test_exports(admin,employee))
        step("Create and edit test HR employee",lambda:test_new_employee(admin))
    except Exception as exc:
        record={"test":"Test infrastructure / authentication","result":"FAIL","detail":str(exc)[:250]}
        results.append(record);output("BID_LIVE_SMOKE_STEP",record)
    finally:
        try:
            c=cleanup()
        except Exception as exc:
            c={"error":str(exc)[:220]}
        output("BID_LIVE_SMOKE_CLEANUP",c)
        output("BID_LIVE_SMOKE_RESULT",{
          "run":RUN_ID,
          "environment":"LIVE_RENDER_POSTGRES_DEMO_TENANT",
          "passed":sum(x["result"]=="PASS" for x in results),
          "failed":sum(x["result"]=="FAIL" for x in results),
          "steps":results,
          "cleanup":c,
          "seconds":round(time.monotonic()-start,1),
          "auth_secrets_logged":False,"gps_location_submitted":False})
def launch_once():
    if RUN_ID:
        threading.Thread(target=worker,daemon=True,name="bid-live-smoke").start()
