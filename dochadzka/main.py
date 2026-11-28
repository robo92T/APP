"""SK Dochadzka: modular attendance MVP; not a certified payroll engine."""
import os
import secrets
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from zoneinfo import ZoneInfo
import holidays
from legal_calendar import is_workday
from fastapi import FastAPI, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, String, Integer, DateTime, Date, ForeignKey, Boolean, select, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, Session, sessionmaker

DB_URL = os.getenv("DATABASE_URL", "sqlite:///./attendance.db")
if DB_URL.startswith("postgres://"):
    DB_URL = "postgresql://" + DB_URL[len("postgres://"):]
if DB_URL.startswith("postgresql://"):
    DB_URL = "postgresql+psycopg://" + DB_URL[len("postgresql://"):]
DATABASE_IS_PERSISTENT = DB_URL.startswith("postgresql+psycopg://") or (
    DB_URL.startswith("sqlite") and os.getenv("SQLITE_PERSISTENT_DISK", "").lower() == "true"
)
engine = create_engine(
    DB_URL, pool_pre_ping=True,
    connect_args={"check_same_thread": False, "timeout": 30} if DB_URL.startswith("sqlite") else {}
)
SessionLocal = sessionmaker(engine, expire_on_commit=False)
TZ = ZoneInfo("Europe/Bratislava")
app = FastAPI(title="SK Dochádzka", version="0.1.0", description="API pre dochádzku, absencie, schvaľovanie a Raspberry Pi RFID")
@app.middleware("http")
async def prevent_separate_attendance_on_retired_preview(request: Request, call_next):
    """Stale installed PWA must not write to the retired preview's local DB."""
    if (os.getenv("CANONICAL_WEB_URL", "").strip().rstrip("/")
            == "https://sk-dochadzka-portal.onrender.com"
            and request.url.path.startswith("/api/")):
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=410, content={
            "detail": "Táto testovacia adresa bola presunutá. Otvorte https://sk-dochadzka-portal.onrender.com/ a nainštalujte mobilnú aplikáciu odtiaľ."
        })
    return await call_next(request)
class Base(DeclarativeBase): pass
class Employee(Base):
    __tablename__ = "employee"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    card_uid: Mapped[Optional[str]] = mapped_column(String(128), unique=True)
    weekly_minutes: Mapped[int] = mapped_column(Integer, default=2400)
    work_days: Mapped[int] = mapped_column(Integer, default=5)
    annual_leave_weeks: Mapped[int] = mapped_column(Integer, default=4)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[Optional[date]] = mapped_column(Date)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
class Event(Base):
    __tablename__ = "event"
    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employee.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    origin: Mapped[str] = mapped_column(String(30), default="web")
    device_id: Mapped[Optional[str]] = mapped_column(String(80))
class Absence(Base):
    __tablename__ = "absence"
    id: Mapped[int] = mapped_column(primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employee.id"), index=True)
    kind: Mapped[str] = mapped_column(String(40))
    start: Mapped[date] = mapped_column(Date)
    end: Mapped[date] = mapped_column(Date)
    minutes: Mapped[Optional[int]] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    note: Mapped[str] = mapped_column(String(400), default="")
class Audit(Base):
    __tablename__ = "audit"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(120))
    detail: Mapped[str] = mapped_column(String(500))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
Base.metadata.create_all(engine)
def db():
    with SessionLocal() as session: yield session
def admin(request: Request, session: Session = Depends(db)):
    user = _current_account(request, session)
    if user.role not in ('admin','hr'):
        raise HTTPException(403, 'Nedostatočné oprávnenie')
    return user
def require_auditor(request:Request,session:Session=Depends(db)):
    user=_current_account(request,session)
    if user.role not in ("admin","hr","auditor"):
        raise HTTPException(403,"Nedostatočné oprávnenie")
    return user
def terminal(x_terminal_key: Optional[str] = Header(None)):
    key = os.getenv("TERMINAL_API_KEY")
    if not key or not secrets.compare_digest(x_terminal_key or "", key):
        raise HTTPException(401, "Neplatný kľúč terminálu")
def audit(db: Session, actor: str, action: str, detail: str):
    db.add(Audit(actor=actor,action=action,detail=detail))
class EmployeeCreate(BaseModel):
    name: str = Field(min_length=2,max_length=160)
    card_uid: Optional[str] = None
    weekly_minutes: int = Field(default=2400,ge=60,le=3600)
    work_days: int = Field(default=5,ge=1,le=7)
    annual_leave_weeks: int = Field(default=4,ge=4,le=10)
    start_date: date
class PunchRequest(BaseModel):
    card_uid: str
    device_id: str = "rpi-01"
    kind: str = "toggle"
class AbsenceCreate(BaseModel):
    employee_id: int
    kind: str
    start: date
    end: date
    minutes: Optional[int] = Field(default=None,ge=1,le=1440)
    note: str = Field(default="",max_length=400)
KINDS = {"vacation","doctor","accompany","doctor_unpaid","accompany_unpaid","sick","ocr","maternity","paternity","parental","unpaid","paid_leave","business_trip","home_office","training","wedding","funeral","blood_donation","other"}
@app.get("/health")
def health():
    # A probe must check the backing datastore, not just the Python HTTP process.
    try:
        with engine.connect() as connection: connection.execute(text("SELECT 1"))
    except Exception:
        raise HTTPException(503,"Databáza nie je dostupná")
    response={"status":"ok","database":"postgresql" if DATABASE_IS_PERSISTENT and not DB_URL.startswith("sqlite") else "sqlite",
            "persistent":DATABASE_IS_PERSISTENT}
    if os.getenv("APP_ENV")=="preview" and os.getenv("DEMO_SEED")=="10":
        with SessionLocal() as session:
            response["demo_employees"]=session.scalar(select(__import__("sqlalchemy").func.count(Employee.id)))
            response["demo_mode"]=True
    return response
@app.get("/api/employees", dependencies=[Depends(admin)])
def employees(db: Session = Depends(db)):
    return [{"id":e.id,"name":e.name,"weekly_minutes":e.weekly_minutes,"work_days":e.work_days,"annual_leave_weeks":e.annual_leave_weeks,"start_date":e.start_date,"active":e.active} for e in db.scalars(select(Employee)).all()]
@app.get("/api/employees/overview", dependencies=[Depends(admin)])
def employee_overview(year: int = Query(default=2026, ge=2020, le=2100), month: int = Query(default=11, ge=1, le=12), db: Session = Depends(db)):
    """Administrative employee matrix. Totals exclude open punches and do not infer payroll eligibility."""
    from calendar import monthrange
    begin = date(year, month, 1)
    end = date(year, month, monthrange(year, month)[1])
    start_utc = datetime.combine(begin, datetime.min.time(), TZ).astimezone(timezone.utc)
    end_utc = datetime.combine(end + timedelta(days=1), datetime.min.time(), TZ).astimezone(timezone.utc)
    people = db.scalars(select(Employee).order_by(Employee.name)).all()
    result = []
    for employee in people:
        events = db.scalars(select(Event).where(
            Event.employee_id == employee.id, Event.at >= start_utc, Event.at < end_utc
        ).order_by(Event.at, Event.id)).all()
        begin_at = None
        break_at = None
        break_minutes = 0
        worked = 0
        first_in = None
        last_out = None
        warnings = []
        for event in events:
            at = event.at.replace(tzinfo=timezone.utc) if event.at.tzinfo is None else event.at.astimezone(timezone.utc)
            if event.kind == "in":
                if begin_at is not None:
                    warnings.append("duplicitný príchod")
                else:
                    begin_at, break_at, break_minutes = at, None, 0
                    if first_in is None:
                        first_in = at
            elif event.kind == "break_start":
                if begin_at is not None and break_at is None:
                    break_at = at
                else:
                    warnings.append("prestávka bez príchodu")
            elif event.kind == "break_end":
                if break_at is not None:
                    break_minutes += max(0, int((at - break_at).total_seconds() // 60))
                    break_at = None
                else:
                    warnings.append("koniec prestávky bez začiatku")
            elif event.kind == "out":
                if begin_at is None:
                    warnings.append("odchod bez príchodu")
                else:
                    if break_at is not None:
                        break_minutes += max(0, int((at-break_at).total_seconds()//60))
                    worked += max(0, int((at - begin_at).total_seconds() // 60) - break_minutes)
                    last_out = at
                    begin_at, break_at, break_minutes = None, None, 0
        if begin_at is not None:
            warnings.append("neukončený príchod")
        absences = db.scalars(select(Absence).where(
            Absence.employee_id == employee.id, Absence.status == "approved",
            Absence.start <= end, Absence.end >= begin
        )).all()
        per_day = employee.weekly_minutes / max(1,employee.work_days)
        absence_totals = {}
        for absence in absences:
            overlap_start = max(begin,absence.start)
            overlap_end = min(end,absence.end)
            minutes = (absence.minutes if overlap_start == overlap_end and absence.minutes is not None
                else round(per_day * sum(1 for _ in working_dates(overlap_start,overlap_end))))
            absence_totals[absence.kind] = absence_totals.get(absence.kind,0) + minutes
        # A reference work fund, not a contractual shift roster.
        reference_plan = round(per_day * sum(1 for d in working_dates(begin,end) if d >= employee.start_date and (employee.end_date is None or d <= employee.end_date)))
        result.append({
            "id": employee.id, "name": employee.name,
            "card_assigned": bool(employee.card_uid),
            "weekly_minutes": employee.weekly_minutes,
            "work_days": employee.work_days,
            "annual_leave_weeks": employee.annual_leave_weeks,
            "start_date": employee.start_date,
            "active": employee.active,
            "first_in": first_in.astimezone(TZ).isoformat() if first_in else None,
            "last_out": last_out.astimezone(TZ).isoformat() if last_out else None,
            "worked_minutes": worked,
            "reference_plan_minutes": reference_plan,
            "indicative_balance_minutes": worked + sum(absence_totals.get(k,0) for k in ("vacation","doctor","accompany","paid_leave","wedding","funeral","blood_donation","training","business_trip")) - reference_plan,
            "vacation_minutes": absence_totals.get("vacation",0),
            "doctor_minutes": absence_totals.get("doctor",0),
            "accompany_minutes": absence_totals.get("accompany",0),
            "sick_minutes": absence_totals.get("sick",0),
            "ocr_minutes": absence_totals.get("ocr",0),
            "warnings": warnings
        })
    return {"period": f"{year:04d}-{month:02d}", "note": "Fond a saldo sú orientačné; pri individuálnych zmenách a pracovných prekážkach vyžadujú kontrolu.", "employees": result}

@app.post("/api/employees", dependencies=[Depends(admin)])
def add_employee(data: EmployeeCreate, db: Session = Depends(db)):
    if data.card_uid and db.scalar(select(Employee).where(Employee.card_uid==data.card_uid)): raise HTTPException(409,"Karta už existuje")
    e = Employee(**data.model_dump()); db.add(e); db.flush()
    audit(db,"admin","employee.create",str(e.id)); db.commit()
    return {"id":e.id}
@app.post("/api/terminal/punch", dependencies=[Depends(terminal)])
def punch(data: PunchRequest, db: Session = Depends(db)):
    e = db.scalar(select(Employee).where(Employee.card_uid==data.card_uid,Employee.active==True))
    if not e: raise HTTPException(404,"Neznáma alebo neaktívna karta")
    last = db.scalar(select(Event).where(Event.employee_id==e.id).order_by(Event.at.desc(),Event.id.desc()).limit(1))
    now = datetime.now(timezone.utc)
    if last and (now-last.at.replace(tzinfo=timezone.utc) if last.at.tzinfo is None else now-last.at).total_seconds()<10:
        raise HTTPException(429,"Opakované načítanie karty")
    kind = data.kind
    if kind=="toggle": kind = "out" if last and last.kind in ("in","break_end") else "in"
    if kind not in {"in","out","break_start","break_end"}: raise HTTPException(400,"Neplatná udalosť")
    ev = Event(employee_id=e.id,kind=kind,at=now,origin="rfid",device_id=data.device_id)
    db.add(ev);audit(db,data.device_id,"punch",f"{e.id}:{kind}");db.commit()
    return {"employee":e.name,"kind":kind,"time":now.astimezone(TZ).isoformat()}
@app.post("/api/absences", dependencies=[Depends(admin)])
def add_absence(data: AbsenceCreate, db: Session = Depends(db)):
    if data.kind not in KINDS: raise HTTPException(400,"Neznámy druh neprítomnosti")
    if data.kind=="home_office" and data.minutes is not None:
        raise HTTPException(422,"Home office je celodenný automatický 8-hodinový záznam bez pípania")
    if data.end < data.start: raise HTTPException(400,"Koniec pred začiatkom")
    if is_closed_range(db,data.start,data.end): raise HTTPException(409,"Zvolené obdobie obsahuje uzavretý mesiac")
    if not db.get(Employee,data.employee_id): raise HTTPException(404,"Zamestnanec neexistuje")
    a=Absence(**data.model_dump());
    if a.kind in ("sick","ocr"): a.status="approved"
    db.add(a);db.flush();audit(db,"admin","absence.create",str(a.id));db.commit()
    return {"id":a.id,"status":a.status}
@app.post("/api/absences/{absence_id}/approve", dependencies=[Depends(admin)])
def approve(absence_id:int, actor=Depends(admin),db:Session=Depends(db)):
    a=db.get(Absence,absence_id)
    if not a: raise HTTPException(404,"Neprítomnosť neexistuje")
    if actor.employee_id==a.employee_id:raise HTTPException(403,"Vlastnú žiadosť nemožno schváliť")
    if is_closed_range(db,a.start,a.end):raise HTTPException(409,"Zvolené obdobie je uzavreté")
    if a.status != "pending":raise HTTPException(409,"Žiadosť už nie je v stave čaká")
    if a.kind=="home_office" and a.minutes is not None:
        raise HTTPException(422,"Home office musí byť schválený ako celodenný (automaticky 8 hodín)")
    a.status="approved";audit(db,actor.username,"absence.approve",str(a.id));db.commit()
    return {"status":a.status}
@app.post("/api/absences/{absence_id}/reject", dependencies=[Depends(admin)])
def reject_absence(absence_id:int,actor=Depends(admin),db:Session=Depends(db)):
    a=db.get(Absence,absence_id)
    if not a:raise HTTPException(404,"Neprítomnosť neexistuje")
    if actor.employee_id==a.employee_id:raise HTTPException(403,"Vlastnú žiadosť nemožno vybaviť")
    if is_closed_range(db,a.start,a.end):raise HTTPException(409,"Zvolené obdobie je uzavreté")
    if a.status!="pending":raise HTTPException(409,"Žiadosť už nie je v stave čaká")
    a.status="rejected"
    audit(db,actor.username,"absence.reject",str(a.id))
    db.commit()
    return {"status":a.status}
@app.get("/api/absences", dependencies=[Depends(admin)])
def absences(employee_id:Optional[int]=None,year:Optional[int]=None,db:Session=Depends(db)):
    q=select(Absence)
    if employee_id: q=q.where(Absence.employee_id==employee_id)
    if year:q=q.where(Absence.start<=date(year,12,31),Absence.end>=date(year,1,1))
    return [{"id":a.id,"employee_id":a.employee_id,"kind":a.kind,"start":a.start,"end":a.end,"minutes":a.minutes,"status":a.status,"note":a.note} for a in db.scalars(q).all()]
def is_closed_range(session:Session,start:date,end:date)->bool:
    d=date(start.year,start.month,1)
    while d<=end:
        if session.execute(text("SELECT 1 FROM month_close WHERE year=:year AND month=:month"),{"year":d.year,"month":d.month}).first():
            return True
        d=date(d.year+1,1,1) if d.month==12 else date(d.year,d.month+1,1)
    return False

def working_dates(start:date,end:date):
    day=start
    while day<=end:
        if is_workday(day):yield day
        day+=timedelta(days=1)
@app.get("/api/calendar/{year}", dependencies=[Depends(admin)])
def calendar(year:int):
    return [{"date":str(d),"name":n,"day_off":not is_workday(d)} for d,n in sorted(holidays.country_holidays("SK",years=[year]).items())]
@app.get("/api/balances/{employee_id}/{year}", dependencies=[Depends(admin)])
def balances(employee_id:int,year:int,db:Session=Depends(db)):
    e=db.get(Employee,employee_id)
    if not e: raise HTTPException(404,"Zamestnanec neexistuje")
    # Standard five-day model. Annual entitlement/proration needs HR validation.
    daily=Decimal(e.weekly_minutes)/Decimal(e.work_days)
    approved=db.scalars(select(Absence).where(Absence.employee_id==e.id,Absence.status=="approved",Absence.start<=date(year,12,31),Absence.end>=date(year,1,1))).all()
    def used(kind):
        total=Decimal(0)
        for a in approved:
            if a.kind!=kind:continue
            a_start=max(a.start,date(year,1,1)); a_end=min(a.end,date(year,12,31))
            total+=Decimal(a.minutes) if a.minutes is not None and a_start==a_end else daily*sum(1 for _ in working_dates(a_start,a_end))
        return int(total)
    doctor=used("doctor");accompany=used("accompany");vacation=used("vacation")
    return {"employee_id":e.id,"year":year,"daily_minutes_reference":float(daily),"vacation":{"illustrative_full_year_minutes":int(daily*e.work_days*e.annual_leave_weeks),"used_minutes":vacation,"requires_hr_confirmation":True},"doctor":{"statutory_reference_minutes":int(daily*7),"used_minutes":doctor,"remaining_reference_minutes":max(0,int(daily*7)-doctor)},"accompany":{"statutory_reference_minutes":int(daily*7),"used_minutes":accompany,"remaining_reference_minutes":max(0,int(daily*7)-accompany)},"note":"7 dní sa počíta podľa zákona na nevyhnutne potrebný čas; osobitné nároky, krátenie a odlišné rozvrhy treba vyhodnotiť individuálne."}
@app.get("/api/timesheet/{employee_id}", dependencies=[Depends(admin)])
def timesheet(employee_id:int,start:date,end:date,db:Session=Depends(db)):
    if (end-start).days>366 or end<start:raise HTTPException(400,"Maximálne 367 kalendárnych dní")
    e=db.get(Employee,employee_id)
    if not e:raise HTTPException(404,"Zamestnanec neexistuje")
    begin=datetime.combine(start,datetime.min.time(),TZ).astimezone(timezone.utc)
    finish=datetime.combine(end+timedelta(days=1),datetime.min.time(),TZ).astimezone(timezone.utc)
    events=db.scalars(select(Event).where(Event.employee_id==employee_id,Event.at>=begin,Event.at<finish).order_by(Event.at,Event.id)).all()
    pairs=[]; current=None;break_at=None; break_minutes=0; warnings=[]
    for ev in events:
        at=ev.at.replace(tzinfo=timezone.utc) if ev.at.tzinfo is None else ev.at
        if ev.kind=="in":
            if current: warnings.append(f"Duplicitný príchod {at.isoformat()}")
            current=at;break_at=None;break_minutes=0
        elif ev.kind=="break_start":
            if not current or break_at:warnings.append(f"Neplatná prestávka {at.isoformat()}")
            else:break_at=at
        elif ev.kind=="break_end":
            if break_at:break_minutes+=max(0,int((at-break_at).total_seconds()//60));break_at=None
            else:warnings.append(f"Koniec prestávky bez začiatku {at.isoformat()}")
        elif ev.kind=="out":
            if current:
                if break_at:break_minutes+=max(0,int((at-break_at).total_seconds()//60))
                gross=max(0,int((at-current).total_seconds()//60))
                pairs.append({"in":current.astimezone(TZ).isoformat(),"out":at.astimezone(TZ).isoformat(),"gross_minutes":gross,"break_minutes":break_minutes,"net_minutes":max(0,gross-break_minutes)})
                current=None;break_at=None;break_minutes=0
            else:warnings.append(f"Odchod bez príchodu {at.isoformat()}")
    if current:warnings.append("Neuzavretý príchod – nepočíta sa do odpracovaného času")
    net=sum(p["net_minutes"] for p in pairs)
    return {"employee_id":e.id,"from":start,"to":end,"pairs":pairs,"total_worked_minutes":net,"warnings":warnings,"note":"Saldo, nočná práca a príplatky vyžadujú konkrétny plán zmien; nie sú týmto reportom vypočítané."}
@app.get("/api/audit", dependencies=[Depends(require_auditor)])
def audits(limit:int=Query(default=100,ge=1,le=500),db:Session=Depends(db)):
    return [{"at":x.at,"actor":x.actor,"action":x.action,"detail":x.detail} for x in db.scalars(select(Audit).order_by(Audit.id.desc()).limit(limit)).all()]

# Authentication and frontend are installed after the database and route models.
from auth import install as install_auth
Account, _current_account, require_role = install_auth(app, Base, Employee, engine, db, audit)
if os.getenv("APP_ENV") == "preview" and os.getenv("BOOTSTRAP_ADMIN_USERNAME") and os.getenv("BOOTSTRAP_ADMIN_PASSWORD"):
    # Diagnostic only: do not log the username or password.
    from auth import verify_password
    with SessionLocal() as _check_session:
        _account = _check_session.scalar(select(Account).where(
            Account.username == os.getenv("BOOTSTRAP_ADMIN_USERNAME", "")))
        _matches = bool(_account and verify_password(
            os.getenv("BOOTSTRAP_ADMIN_PASSWORD", ""), _account.password_hash))
        print("BID_PREVIEW_ADMIN_PASSWORD_VERIFIED=" + str(_matches), flush=True)

from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, RedirectResponse
from pathlib import Path
STATIC_DIR = Path(__file__).parent / "frontend"
if STATIC_DIR.is_dir():
    app.mount("/assets", StaticFiles(directory=str(STATIC_DIR)), name="assets")
    def canonical_redirect(path: str = "/"):
        """Move retired preview pages onto the one canonical backend and database."""
        target = os.getenv("CANONICAL_WEB_URL", "").strip().rstrip("/")
        if not target:
            return None
        if target != "https://sk-dochadzka-portal.onrender.com":
            raise HTTPException(503, "Neplatná kanonická adresa dochádzky")
        return RedirectResponse(url=target + path, status_code=307)
    @app.get("/", include_in_schema=False)
    def home():
        return canonical_redirect("/") or FileResponse(STATIC_DIR / "index.html")
    @app.head("/", include_in_schema=False)
    def home_head():
        return canonical_redirect("/") or FileResponse(STATIC_DIR / "index.html")
    @app.get("/kiosk",include_in_schema=False)
    def kiosk_page():
        return canonical_redirect("/kiosk") or FileResponse(STATIC_DIR / "kiosk.html")
    from pwa_icons import icon_png
    from fastapi.responses import Response
    @app.get("/pwa-icon-{size}.png",include_in_schema=False)
    def pwa_icon(size:int):
        from fastapi import HTTPException
        if size not in (180,192,512):
            raise HTTPException(404,"Unknown icon size")
        return Response(content=icon_png(size),media_type="image/png",
                        headers={"Cache-Control":"public,max-age=604800"})
    @app.get("/manifest.webmanifest",include_in_schema=False)
    def pwa_manifest(): return FileResponse(STATIC_DIR / "manifest.webmanifest",media_type="application/manifest+json")
    @app.get("/sw.js",include_in_schema=False)
    def service_worker(): return FileResponse(STATIC_DIR / "sw.js",media_type="application/javascript",headers={"Service-Worker-Allowed":"/","Cache-Control":"no-cache"})

from scheduling import install as install_scheduling
Shift=install_scheduling(app,Base,Employee,Event,Absence,engine,db,admin,audit,require_role)

from remote_work import install as install_remote_work
install_remote_work(app,Base,engine,Employee,Event,Absence,db,_current_account,require_role,audit,is_closed_range)

from mobile_api import install as install_mobile_api
install_mobile_api(app,Employee,Event,Absence,Shift,db,_current_account,audit,require_role)

from nfc_assignment import install as install_nfc_assignment
install_nfc_assignment(app,Employee,db,require_role,audit)

from hr_profiles import install as install_hr_profiles
install_hr_profiles(app,Base,Employee,engine,db,require_role,audit)

from organization import install as install_organization
OrgUnit,OrgMembership=install_organization(app,Base,Employee,engine,db,require_role,audit)

from pdf_reports import install as install_pdf_reports
install_pdf_reports(app,Employee,Event,Absence,db,require_role,_current_account)

from premiums import install as install_premiums
install_premiums(app,Employee,Event,Shift,Base,db,require_role)

from payroll import install as install_payroll
MonthClose=install_payroll(app,Base,Employee,Absence,engine,db,require_role,audit,__import__("pdf_reports").build_rows,Event,Shift)

from secure_backup import install as install_secure_backup
install_secure_backup(app,Base,db,require_role,audit)

from devices import install as install_devices
install_devices(app,Base,Employee,Event,engine,db,require_role,audit,is_closed_range)

from legal_monitor import install as install_legal_monitor
get_approved_legal_rules=install_legal_monitor(app,Base,engine,db,require_role,audit)

from legal_entitlements import install as install_legal_entitlements
install_legal_entitlements(app,Base,Employee,Absence,Shift,engine,db,require_role,audit,get_approved_legal_rules)

from exports_v2 import install as install_export_profiles
install_export_profiles(app,Base,Employee,Event,Absence,Shift,engine,db,require_role,audit,__import__("pdf_reports").build_rows)

from quality_checks import install as install_quality_checks
install_quality_checks(app,Employee,Event,Base,db,require_role)

from event_corrections import install as install_event_corrections
install_event_corrections(app,Base,Employee,Event,engine,db,require_role,audit,is_closed_range)

from backup_worker import install as install_backup_worker
install_backup_worker(app,Base,engine,db,require_role,audit,DATABASE_IS_PERSISTENT)

from wage_components import install as install_wage_components
WageComponent=install_wage_components(app,Base,Employee,engine,db,require_role,audit,is_closed_range)

from group_report import install as install_group_report
install_group_report(app,Employee,Event,Absence,Shift,WageComponent,Base,db,require_role)

from aktion_workflows import install as install_aktion_workflows
install_aktion_workflows(app,Base,Employee,Absence,engine,db,_current_account,require_role,audit,is_closed_range)

from travel import install as install_travel
TravelOrder,TravelMeal=install_travel(app,Base,Employee,Event,Absence,Shift,engine,db,require_role,audit,is_closed_range,get_approved_legal_rules)

# Explicitly-gated fake preview dataset. No seed on any production/PostgreSQL DB.
from demo_seed import seed_preview
seed_preview(Base,engine,Employee,Event,Absence,Shift,audit)
if os.getenv("APP_ENV") == "preview" and os.getenv("DEMO_SEED") == "10":
    with SessionLocal() as _demo_session:
        print("BID_PREVIEW_DB_ENGINE=" + engine.dialect.name, flush=True)
        print("BID_PREVIEW_DB_PERSISTENT=" + str(DATABASE_IS_PERSISTENT), flush=True)
        print("BID_PREVIEW_TEST_EMPLOYEES=" +
              str(_demo_session.query(Employee).count()), flush=True)
    # Optional fake employee account so the self-service calendar can be tested without admin access.
    # Never create or reset real accounts. An existing account is always left unchanged.
    _demo_password = os.getenv("DEMO_EMPLOYEE_PASSWORD", "")
    _demo_test_storage = (not DATABASE_IS_PERSISTENT or (
        engine.dialect.name == "postgresql"
        and engine.url.database == "sk_dochadzka_db"
        and os.getenv("ALLOW_DEMO_SEED_ON_POSTGRES") == "true"))
    if len(_demo_password) >= 12 and _demo_test_storage:
        from auth import make_hash
        with SessionLocal() as _demo_session:
            _demo_emp = _demo_session.scalar(select(Employee).where(
                Employee.name == "Filip Ukážkový"))
            _demo_account = _demo_session.scalar(select(Account).where(
                Account.username == "demo.zamestnanec"))
            if _demo_emp and not _demo_account:
                _demo_account = Account(
                    username="demo.zamestnanec",
                    role="employee",
                    employee_id=_demo_emp.id,
                    active=True,
                    password_hash=make_hash(_demo_password))
                _demo_session.add(_demo_account)
                _demo_session.flush()
                from sqlalchemy import insert
                _demo_session.execute(insert(Base.metadata.tables["password_policy"]).values(
                    account_id=_demo_account.id, must_change=False))
                audit(_demo_session, "system", "demo.employee.account.create", "fictional employee")
                _demo_session.commit()
            elif _demo_emp and _demo_account and (
                    _demo_account.role != "employee"
                    or _demo_account.employee_id != _demo_emp.id
                    or not _demo_account.active):
                # Demo-only repair: preserve passwords, MFA and existing employee records.
                _demo_account.role = "employee"
                _demo_account.employee_id = _demo_emp.id
                _demo_account.active = True
                audit(_demo_session, "system", "demo.employee.account.link", "fictional employee")
                _demo_session.commit()
            _demo_link_ok = bool(
                _demo_emp and _demo_account and _demo_account.active
                and _demo_account.role == "employee"
                and _demo_account.employee_id == _demo_emp.id)
            print("BID_PREVIEW_EMPLOYEE_ACCOUNT_READY=" + str(_demo_link_ok),flush=True)
            print("BID_PREVIEW_EMPLOYEE_ACCOUNT_LINK_OK=" + str(_demo_link_ok),flush=True)

# One-shot production-verification hook only for the already-seeded *fictional*
# preview PostgreSQL. Never expose a web endpoint, never run in real deployments,
# and never run unless the operator explicitly supplies an environment run ID.
if (os.getenv("BID_LIVE_SMOKE_RUN", "").strip()
    and os.getenv("APP_ENV") == "preview"
    and os.getenv("DEMO_SEED") == "10"
    and os.getenv("ALLOW_DEMO_SEED_ON_POSTGRES") == "true"
    and engine.dialect.name == "postgresql"
    and engine.url.database == "sk_dochadzka_db"):
    from production_smoke import launch_once as _launch_live_smoke_once
    _launch_live_smoke_once()
