"""One-time, 30-second QR attendance across admin, employee, mobile and kiosk.

Tokens are securely random; only their SHA-256 digest is persisted.
Terminals reuse the existing per-device credentials. Every accepted scan
atomically consumes exactly one token in PostgreSQL (and SQLite tests).
Physical events go to the legacy Event table; reasons and review links are
kept separately to preserve the established payroll/event calculations.
"""
import base64
import hashlib
import io
import math
import secrets
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional
from zoneinfo import ZoneInfo
import qrcode
from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, ForeignKey, Integer, String, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column
from attendance_catalog import public_catalog, QR_LABELS, QR_REASONS_SET, QR_LEGACY_REASONS, ABSENCE_LABELS, CREDITED_ABSENCE_KINDS

TZ=ZoneInfo("Europe/Bratislava")
TTL=timedelta(seconds=30)
MAX_PARTIAL=timedelta(hours=16)

class QRIssue(BaseModel):
    # Explicit event type means no "auto-toggle" ambiguity or wrong wage category.
    action:Literal["in","out","break_start","break_end"]
    reason:str=Field(max_length=32)

class QRScan(BaseModel):
    scan_payload:str=Field(min_length=30,max_length=160)

def utc(value):
    if value is None:return None
    if value.tzinfo is None:return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)

def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()

def install(app,Base,Employee,Event,Absence,engine,db,
            current_account,require_role,device_auth,audit,is_closed_range):
    class QRChallenge(Base):
        __tablename__="qr_challenge"
        id:Mapped[int]=mapped_column(primary_key=True)
        employee_id:Mapped[int]=mapped_column(ForeignKey("employee.id"),index=True)
        token_hash:Mapped[str]=mapped_column(String(64),unique=True,index=True)
        action:Mapped[str]=mapped_column(String(20))
        reason:Mapped[str]=mapped_column(String(32))
        expected_last_event_id:Mapped[Optional[int]]=mapped_column(Integer,nullable=True)
        issued_at:Mapped[datetime]=mapped_column(DateTime(timezone=True))
        expires_at:Mapped[datetime]=mapped_column(DateTime(timezone=True))
        consumed_at:Mapped[Optional[datetime]]=mapped_column(DateTime(timezone=True),nullable=True)
        consumed_device_id:Mapped[Optional[int]]=mapped_column(Integer,nullable=True)
    class QRTransition(Base):
        __tablename__="qr_transition"
        id:Mapped[int]=mapped_column(primary_key=True)
        employee_id:Mapped[int]=mapped_column(ForeignKey("employee.id"),index=True)
        event_id:Mapped[int]=mapped_column(ForeignKey("event.id"),unique=True)
        action:Mapped[str]=mapped_column(String(20))
        reason:Mapped[str]=mapped_column(String(32))
        at:Mapped[datetime]=mapped_column(DateTime(timezone=True),index=True)
        device_id:Mapped[int]=mapped_column(Integer)
        paired_with_id:Mapped[Optional[int]]=mapped_column(Integer,nullable=True)
        absence_id:Mapped[Optional[int]]=mapped_column(ForeignKey("absence.id"),nullable=True)
        status:Mapped[str]=mapped_column(String(24),default="recorded")
    Base.metadata.create_all(engine)

    def who(account,session):
        if account.employee_id is None or account.role not in ("employee","manager"):
            raise HTTPException(403,"QR prechod je len pre priradený zamestnanecký účet")
        employee=session.get(Employee,account.employee_id)
        now=datetime.now(TZ).date()
        if not employee or not employee.active or employee.start_date>now or (employee.end_date and employee.end_date<now):
            raise HTTPException(403,"Neaktívny pracovný pomer")
        return employee

    def last_event(session,employee_id):
        return session.scalar(select(Event).where(Event.employee_id==employee_id)
               .order_by(Event.at.desc(),Event.id.desc()).limit(1))

    def open_transition(session,employee_id):
        return session.scalar(select(QRTransition).where(
            QRTransition.employee_id==employee_id,
            QRTransition.status=="open",
            QRTransition.action.in_(("out","break_start")))
            .order_by(QRTransition.id.desc()).limit(1))

    def current_state(last):
        if not last or last.kind=="out":return "off"
        if last.kind=="break_start":return "break"
        if last.kind in ("in","break_end"):return "working"
        return "off"

    def check_action(session,employee_id,action,reason):
        last=last_event(session,employee_id)
        prior=open_transition(session,employee_id)
        # Allow completion of an existing legacy QR departure, but prohibit
        # employees from generating NEW paid/unpaid variants.
        return_legacy=(reason in QR_LEGACY_REASONS and action=="in" and
            prior is not None and last is not None and prior.event_id==last.id
            and prior.reason==reason)
        if reason not in QR_REASONS_SET and not return_legacy:
            raise HTTPException(422,"Neznámy dôvod prechodu; o platenom alebo neplatenom voľne rozhoduje HR")
        state=current_state(last)
        if state=="working":
            if action=="break_start" and reason=="lunch":return last,prior
            if action=="out" and reason not in ("lunch",):return last,prior
            raise HTTPException(409,"Počas práce možno len odísť alebo začať obed")
        if state=="break":
            if action=="break_end" and reason=="lunch":return last,prior
            raise HTTPException(409,"Najprv ukonči otvorenú prestávku")
        if state=="off":
            if action!="in":raise HTTPException(409,"Nie si v práci. Na nový deň použi Príchod")
            if prior and prior.action=="out" and last and prior.event_id==last.id:
                if reason!=prior.reason:raise HTTPException(409,"Návrat musí uzatvoriť pôvodný dôvod odchodu")
            elif reason=="lunch":
                raise HTTPException(409,"Obed možno začať iba počas práce. Pri príchode zvoľ skutočný dôvod alebo Práca")
            # A fresh arrival can carry any real, non-lunch reason selected
            # by the employee. It is an attendance classification, never
            # an approved leave or automatic payroll credit.
            return last,prior
        raise HTTPException(409,"Nesprávna postupnosť prechodu")

    def serial(t,session):
        p=session.get(Employee,t.employee_id)
        a=session.get(Absence,t.absence_id) if t.absence_id else None
        return {"id":t.id,"employee_id":t.employee_id,"employee_name":p.name if p else "",
                "event_id":t.event_id,"action":t.action,"reason":t.reason,
                "reason_label":QR_LABELS.get(t.reason,t.reason),
                "at":utc(t.at).astimezone(TZ).isoformat(),
                "device_id":t.device_id,"paired_with_id":t.paired_with_id,
                "absence_id":t.absence_id,"status":a.status if a else t.status,
                "payroll_kind":a.kind if a else None,
                "payroll_label":ABSENCE_LABELS.get(a.kind,a.kind) if a else None,
                "credited":bool(a and a.status=="approved" and a.kind in CREDITED_ABSENCE_KINDS),
                "note":"Schválenie mzdovej zložky je samostatný krok."}

    @app.get("/api/qr/catalog")
    def catalog(account=Depends(current_account)):
        return public_catalog()

    @app.get("/api/me/qr/state")
    def qr_state(account=Depends(current_account),session:Session=Depends(db)):
        employee=who(account,session)
        last=last_event(session,employee.id)
        opened=open_transition(session,employee.id)
        active=bool(opened and last and opened.event_id==last.id)
        state=current_state(last)
        reason=opened.reason if active else ("lunch" if state=="break" else "work")
        action="break_end" if state=="break" else ("in" if state=="off" else "out")
        return {"employee_id":employee.id,"state":state,
                "last_event":({"kind":last.kind,"at":utc(last.at).astimezone(TZ).isoformat()} if last else None),
                "open_reason":reason if active else None,
                "open_reason_label":QR_LABELS.get(reason) if active else None,
                "suggested_action":action,"suggested_reason":reason,
                "expires_seconds":30}

    @app.post("/api/me/qr/issue")
    def issue(data:QRIssue,account=Depends(current_account),session:Session=Depends(db)):
        employee=who(account,session)
        now=datetime.now(timezone.utc)
        day=now.astimezone(TZ).date()
        if is_closed_range(session,day,day):raise HTTPException(409,"Mesiac dochádzky je uzavretý")
        last,_=check_action(session,employee.id,data.action,data.reason)
        # Replacing the previous image invalidates outstanding codes from this user.
        session.execute(update(QRChallenge).where(
            QRChallenge.employee_id==employee.id,
            QRChallenge.consumed_at.is_(None),QRChallenge.expires_at>now).values(expires_at=now))
        token=secrets.token_urlsafe(32)
        payload="BIDQR1:"+token
        qr=qrcode.QRCode(version=None,error_correction=qrcode.constants.ERROR_CORRECT_M,
                          box_size=8,border=3)
        qr.add_data(payload);qr.make(fit=True)
        png=io.BytesIO()
        qr.make_image(fill_color="black",back_color="white").save(png,format="PNG")
        expires=now+TTL
        item=QRChallenge(employee_id=employee.id,token_hash=digest(token),action=data.action,
                 reason=data.reason,expected_last_event_id=(last.id if last else None),
                 issued_at=now,expires_at=expires)
        session.add(item);session.commit()
        return {"challenge_id":item.id,"action":data.action,"reason":data.reason,
                "reason_label":QR_LABELS[data.reason],"expires_at":expires.isoformat(),
                "expires_seconds":30,"image_data_url":"data:image/png;base64,"+
                  base64.b64encode(png.getvalue()).decode("ascii"),
                "scan_payload":payload}

    @app.post("/api/qr/terminal/scan")
    def scan(data:QRScan,device=Depends(device_auth),session:Session=Depends(db)):
        payload=data.scan_payload.strip()
        if not payload.startswith("BIDQR1:"):raise HTTPException(422,"Nerozpoznaný QR kód")
        token=payload[7:]
        if not 35<=len(token)<=64:raise HTTPException(422,"Neplatný QR kód")
        now=datetime.now(timezone.utc)
        challenge=session.scalar(select(QRChallenge).where(QRChallenge.token_hash==digest(token)))
        if challenge is None:raise HTTPException(404,"QR neexistuje")
        # Atomic compare-and-set: concurrent scans cannot consume one challenge twice.
        result=session.execute(update(QRChallenge).where(
             QRChallenge.id==challenge.id,QRChallenge.consumed_at.is_(None),
             QRChallenge.expires_at>now).values(consumed_at=now,consumed_device_id=device.id)
             .execution_options(synchronize_session=False))
        if result.rowcount!=1:
            session.rollback()
            raise HTTPException(409,"QR už bol použitý alebo mu uplynula platnosť")
        employee=session.get(Employee,challenge.employee_id)
        if not employee or not employee.active:
            session.rollback();raise HTTPException(403,"Zamestnanec nie je aktívny")
        local_day=now.astimezone(TZ).date()
        if employee.start_date>local_day or (employee.end_date and employee.end_date<local_day):
            session.rollback();raise HTTPException(403,"Mimo pracovného pomeru")
        if is_closed_range(session,local_day,local_day):
            session.rollback();raise HTTPException(409,"Mesiac je uzavretý")
        last,prior=check_action(session,employee.id,challenge.action,challenge.reason)
        if (last.id if last else None)!=challenge.expected_last_event_id:
            session.rollback();raise HTTPException(409,"Medzitým sa zmenil stav dochádzky; vytvor nový QR")
        # Never backdate a QR event to the phone clock or reuse a terminal offline queue.
        ev=Event(employee_id=employee.id,kind=challenge.action,at=now,
                 origin="qr",device_id=str(device.id))
        session.add(ev);session.flush()
        transition=QRTransition(employee_id=employee.id,event_id=ev.id,
                   action=challenge.action,reason=challenge.reason,at=now,device_id=device.id,
                   status="open" if challenge.action in ("out","break_start") and challenge.reason!="work" else "recorded")
        session.add(transition);session.flush()
        if challenge.action in ("in","break_end") and prior and last and prior.event_id==last.id:
            prior.status="returned"
            prior.paired_with_id=transition.id
            transition.paired_with_id=prior.id
            elapsed=now-utc(prior.at)
            if challenge.action=="in":
                if (prior.reason in (QR_REASONS_SET|QR_LEGACY_REASONS)-{"work","lunch"} and
                    elapsed>timedelta(0) and elapsed<=MAX_PARTIAL and
                    utc(prior.at).astimezone(TZ).date()==local_day):
                    # Only the admin can turn this pending request into payroll credit.
                    minutes=min(1440,max(1,math.ceil(elapsed.total_seconds()/60)))
                    request=Absence(employee_id=employee.id,kind=prior.reason,start=local_day,
                        end=local_day,minutes=minutes,status="pending",
                        note="QR prechod: "+utc(prior.at).astimezone(TZ).strftime("%H:%M")+
                             "–"+now.astimezone(TZ).strftime("%H:%M")+"; schválenie HR")
                    session.add(request);session.flush()
                    prior.absence_id=request.id
                    transition.absence_id=request.id
                    audit(session,device.name,"qr.absence.propose",f"transition={prior.id};absence={request.id}")
                else:
                    prior.status="needs_request"
                    transition.status="needs_request"
        device.last_seen=now
        audit(session,device.name,"qr.scan",f"event={ev.id};employee={employee.id};action={challenge.action};reason={challenge.reason}")
        session.commit()
        return {"accepted":True,"event_id":ev.id,"employee":employee.name,
                "action":challenge.action,"reason":challenge.reason,
                "label":QR_LABELS[challenge.reason],
                "absence_id":transition.absence_id,"review_status":("pending" if transition.absence_id else transition.status),
                "server_time":now.astimezone(TZ).isoformat()}

    @app.get("/api/me/qr/history")
    def own_history(limit:int=Query(default=25,ge=1,le=100),account=Depends(current_account),
                    session:Session=Depends(db)):
        employee=who(account,session)
        items=session.scalars(select(QRTransition).where(
             QRTransition.employee_id==employee.id).order_by(QRTransition.id.desc()).limit(limit)).all()
        return [serial(x,session) for x in items]

    class QRPayrollClassification(BaseModel):
        treatment:Literal["paid","unpaid"]

    @app.post("/api/qr/admin/absences/{absence_id}/classify")
    def classify_qr_absence(absence_id:int,data:QRPayrollClassification,
             operator=Depends(require_role("admin","hr")),session:Session=Depends(db)):
        """HR decides payroll treatment after QR scan, before approval.
        Keep physical QR reason unchanged for audit and preserve past records."""
        absence=session.get(Absence,absence_id)
        if not absence:raise HTTPException(404,"Neprítomnosť neexistuje")
        if absence.status!="pending":
            raise HTTPException(409,"Klasifikovať možno iba neschválenú žiadosť")
        if operator.employee_id==absence.employee_id:
            raise HTTPException(403,"Vlastné mzdové zaradenie nemôžeš potvrdiť")
        if is_closed_range(session,absence.start,absence.end):
            raise HTTPException(409,"Mzdový mesiac je uzavretý")
        transit=session.scalar(select(QRTransition).where(
            QRTransition.absence_id==absence_id,QRTransition.action=="out").limit(1))
        if not transit:
            raise HTTPException(404,"Žiadosť nevznikla z QR odchodu")
        if transit.reason not in ("doctor","accompany","doctor_unpaid","accompany_unpaid"):
            raise HTTPException(422,"Platené/neplatené zaradenie je tu dostupné len pre lekára a sprevádzanie")
        base="doctor" if transit.reason.startswith("doctor") else "accompany"
        previous=absence.kind
        absence.kind=base if data.treatment=="paid" else base+"_unpaid"
        audit(session,operator.username,"qr.absence.classify",
             f"absence={absence_id};old={previous};new={absence.kind}")
        session.commit()
        return {"absence_id":absence.id,"kind":absence.kind,
                "kind_label":ABSENCE_LABELS[absence.kind],"status":absence.status,
                "treatment":data.treatment}

    @app.get("/api/qr/admin/history",dependencies=[Depends(require_role("admin","hr"))])
    def admin_history(limit:int=Query(default=100,ge=1,le=250),
                      employee_id:Optional[int]=None,session:Session=Depends(db)):
        query=select(QRTransition)
        if employee_id:query=query.where(QRTransition.employee_id==employee_id)
        items=session.scalars(query.order_by(QRTransition.id.desc()).limit(limit)).all()
        return [serial(x,session) for x in items]

    @app.get("/api/qr/admin/audit",dependencies=[Depends(require_role("admin","hr"))])
    def admin_audit(limit:int=Query(default=100,ge=1,le=250),
                    employee_id:Optional[int]=Query(default=None,ge=1),
                    session:Session=Depends(db)):
        """HR audit of generated (used and unused) codes; never return QR token/hash.

        Generation is not an attendance event. Only an authenticated terminal
        consumption creates an event and appears in admin/history.
        """
        from sqlalchemy import func
        now=datetime.now(timezone.utc)
        conditions=[QRChallenge.employee_id==employee_id] if employee_id else []
        filter_stmt=select(QRChallenge).where(*conditions)
        total=session.scalar(select(func.count(QRChallenge.id)).where(*conditions)) or 0
        used=session.scalar(select(func.count(QRChallenge.id)).where(
            *conditions,QRChallenge.consumed_at.is_not(None))) or 0
        active=session.scalar(select(func.count(QRChallenge.id)).where(
            *conditions,QRChallenge.consumed_at.is_(None),QRChallenge.expires_at>now)) or 0
        items=session.scalars(filter_stmt.order_by(QRChallenge.id.desc()).limit(limit)).all()
        def info(x):
            p=session.get(Employee,x.employee_id)
            was_used=x.consumed_at is not None
            is_active=not was_used and utc(x.expires_at)>now
            return {"id":x.id,"employee_id":x.employee_id,
                    "employee_name":p.name if p else "Neznámy zamestnanec",
                    "action":x.action,"reason":x.reason,
                    "reason_label":QR_LABELS.get(x.reason,x.reason),
                    "issued_at":utc(x.issued_at).astimezone(TZ).isoformat(),
                    "expires_at":utc(x.expires_at).astimezone(TZ).isoformat(),
                    "consumed_at":utc(x.consumed_at).astimezone(TZ).isoformat() if was_used else None,
                    "device_id":x.consumed_device_id,
                    "state":"used" if was_used else ("active" if is_active else "expired")}
        return {"summary":{"generated":total,"used":used,
                           "active":active,"expired_or_invalidated":max(0,total-used-active)},
                "issued":list(map(info,items)),
                "note":"Vygenerovanie QR nie je zápis dochádzky. Históriu pípnutí tvorí iba úspešné skenovanie na termináli."}

    return QRChallenge,QRTransition
