"""Persistent admin-controlled policy for reasons on manual attendance changes.

Default is strict for existing deployments. Changing the policy never changes
the creation/actor/time/before-after audit record; an optional reason may be empty.
This does not waive legal obligations for travel, payroll closing or approvals.
"""
from datetime import datetime, timezone

from fastapi import Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import Boolean, DateTime, Integer, String
from sqlalchemy.orm import Mapped, Session, mapped_column


def reason_required(session: Session) -> bool:
    table = __import__("sqlalchemy").inspect(session.bind).has_table("attendance_edit_settings")
    if not table:
        # Fail closed for databases being initialized.
        return True
    from sqlalchemy import text
    value = session.execute(text(
        "SELECT require_reason FROM attendance_edit_settings WHERE id = 1"
    )).scalar_one_or_none()
    return bool(value) if value is not None else True


def validate_reason(session: Session, value: str | None) -> str:
    result = (value or "").strip()
    if reason_required(session) and len(result) < 8:
        raise HTTPException(422, "Dôvod úpravy je povinný (najmenej 8 znakov). V nastaveniach dochádzky ho môže vypnúť administrátor.")
    if len(result) > 400:
        raise HTTPException(422, "Poznámka môže obsahovať najviac 400 znakov")
    return result


class SettingsUpdate(BaseModel):
    require_reason: bool


def install(app, Base, engine, db, require_role, audit):
    class AttendanceEditSettings(Base):
        __tablename__ = "attendance_edit_settings"
        id: Mapped[int] = mapped_column(Integer, primary_key=True)
        require_reason: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
        updated_by: Mapped[str] = mapped_column(String(80), default="", nullable=False)
        updated_at: Mapped[datetime] = mapped_column(
            DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
        )

    Base.metadata.create_all(engine)

    def state(session: Session):
        record = session.get(AttendanceEditSettings, 1)
        return {
            "require_reason": bool(record.require_reason) if record is not None else True,
            "updated_by": record.updated_by if record else None,
            "updated_at": record.updated_at if record else None,
            "note": "Zmeny sú stále auditované. Povinný dôvod sa vzťahuje na opravy pípnutí a ručné mzdové zložky, nie na právne zdôvodnenia uzávierok alebo služobných ciest."
        }

    @app.get("/api/admin/attendance-settings", dependencies=[Depends(require_role("admin", "hr"))])
    def get_settings(session: Session = Depends(db)):
        return state(session)

    @app.put("/api/admin/attendance-settings", dependencies=[Depends(require_role("admin"))])
    def update_settings(payload: SettingsUpdate, operator=Depends(require_role("admin")),
                        session: Session = Depends(db)):
        record = session.get(AttendanceEditSettings, 1)
        previous = bool(record.require_reason) if record else True
        if record is None:
            record = AttendanceEditSettings(id=1, require_reason=payload.require_reason)
            session.add(record)
        record.require_reason = payload.require_reason
        record.updated_by = operator.username
        record.updated_at = datetime.now(timezone.utc)
        audit(session, operator.username, "attendance.settings.require_reason",
              f"from={previous};to={payload.require_reason}")
        session.commit()
        return state(session)
