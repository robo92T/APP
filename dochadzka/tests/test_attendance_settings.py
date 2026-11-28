"""Reason policy is persisted, admin-only, and never disables the attendance audit trail."""
import os

from fastapi.testclient import TestClient


def test_reason_policy_toggle_keeps_audit_and_is_reversible():
    from main import app
    with TestClient(app) as client:
        response = client.post("/api/auth/login", json={
            "username": os.environ["BOOTSTRAP_ADMIN_USERNAME"],
            "password": os.environ["BOOTSTRAP_ADMIN_PASSWORD"],
        })
        assert response.status_code == 200, response.text
        headers = {"Authorization": "Bearer " + response.json()["access_token"]}
        people = client.get("/api/employees", headers=headers).json()
        employee_id = people[0]["id"]
        settings_url = "/api/admin/attendance-settings"

        original = client.get(settings_url, headers=headers)
        assert original.status_code == 200, original.text
        old_policy = original.json()["require_reason"]
        assert isinstance(old_policy, bool)
        assert client.get(settings_url).status_code == 401
        assert client.put(settings_url, json={"require_reason": False}).status_code == 401

        try:
            strict = client.put(settings_url, headers=headers, json={"require_reason": True})
            assert strict.status_code == 200, strict.text
            assert strict.json()["require_reason"] is True

            short_event = client.post("/api/corrections/manual", headers=headers, json={
                "employee_id": employee_id, "kind": "in",
                "occurred_at": "2029-03-05T08:00:00+01:00", "reason": ""
            })
            assert short_event.status_code == 422, short_event.text
            strict_wage = client.post("/api/wage-components", headers=headers, json={
                "employee_id": employee_id, "day": "2029-03-06",
                "kind": "doctor", "mode": "all_day", "note": ""
            })
            assert strict_wage.status_code == 422, strict_wage.text

            disabled = client.put(settings_url, headers=headers, json={"require_reason": False})
            assert disabled.status_code == 200, disabled.text
            assert disabled.json()["require_reason"] is False
            assert client.get(settings_url, headers=headers).json()["require_reason"] is False

            event = client.post("/api/corrections/manual", headers=headers, json={
                "employee_id": employee_id, "kind": "in",
                "occurred_at": "2029-03-05T08:00:00+01:00", "reason": ""
            })
            assert event.status_code == 200, event.text
            event_id = event.json()["id"]
            amended = client.post(f"/api/corrections/{event_id}", headers=headers, json={
                "kind": "in", "occurred_at": "2029-03-05T08:10:00+01:00", "reason": ""
            })
            assert amended.status_code == 200, amended.text
            voided = client.post(f"/api/corrections/{event_id}/void", headers=headers, json={
                "reason": ""
            })
            assert voided.status_code == 200, voided.text
            revisions = client.get(f"/api/corrections/history/{event_id}", headers=headers)
            assert revisions.status_code == 200, revisions.text
            assert [r["action"] for r in revisions.json()] == ["create", "correct", "void"]
            assert all(r["actor"] for r in revisions.json())
            assert all(r["reason"] == "" for r in revisions.json())

            wage = client.post("/api/wage-components", headers=headers, json={
                "employee_id": employee_id, "day": "2029-03-06",
                "kind": "doctor", "mode": "all_day", "note": ""
            })
            assert wage.status_code == 201, wage.text
            assert wage.json()["note"] == ""
            cancel = client.post(
                f"/api/wage-components/{wage.json()['id']}/cancel",
                headers=headers, json={"reason": ""}
            )
            assert cancel.status_code == 200, cancel.text
            assert cancel.json()["cancellation_reason"] == ""
            assert cancel.json()["cancelled_by"]

        finally:
            restored = client.put(
                settings_url, headers=headers, json={"require_reason": old_policy}
            )
            assert restored.status_code == 200, restored.text
            assert restored.json()["require_reason"] == old_policy


def test_editor_preferences_persist_and_invalid_type_is_rejected():
    from main import app
    with TestClient(app) as client:
        auth=client.post("/api/auth/login",json={
            "username":os.environ["BOOTSTRAP_ADMIN_USERNAME"],
            "password":os.environ["BOOTSTRAP_ADMIN_PASSWORD"]})
        assert auth.status_code==200,auth.text
        headers={"Authorization":"Bearer "+auth.json()["access_token"]}
        url="/api/admin/attendance-settings"
        before=client.get(url,headers=headers).json()
        try:
            changed=client.put(url,headers=headers,json={
                "require_reason":before["require_reason"],
                "default_add_type":"wage",
                "highlight_warnings":False})
            assert changed.status_code==200,changed.text
            assert changed.json()["default_add_type"]=="wage"
            assert changed.json()["highlight_warnings"] is False
            reloaded=client.get(url,headers=headers).json()
            assert reloaded["default_add_type"]=="wage"
            assert reloaded["highlight_warnings"] is False
            invalid=client.put(url,headers=headers,json={
                "require_reason":True,"default_add_type":"other"})
            assert invalid.status_code==422
            assert client.get(url,headers=headers).json()["default_add_type"]=="wage"
        finally:
            client.put(url,headers=headers,json={
                "require_reason":before["require_reason"],
                "default_add_type":before["default_add_type"],
                "highlight_warnings":before["highlight_warnings"]})


def test_wage_replacement_is_atomic_and_keeps_old_revision():
    from main import app
    with TestClient(app) as client:
        auth=client.post("/api/auth/login",json={
            "username":os.environ["BOOTSTRAP_ADMIN_USERNAME"],
            "password":os.environ["BOOTSTRAP_ADMIN_PASSWORD"]})
        assert auth.status_code==200,auth.text
        headers={"Authorization":"Bearer "+auth.json()["access_token"]}
        employees=client.get("/api/employees",headers=headers).json()
        employee_id=employees[0]["id"]
        day="2029-04-04"
        old=client.post("/api/wage-components",headers=headers,json={
            "employee_id":employee_id,"day":day,"kind":"doctor","mode":"time_range",
            "starts_at":"2029-04-04T08:00:00+02:00",
            "ends_at":"2029-04-04T10:00:00+02:00",
            "note":"Pôvodné vyšetrenie podľa podkladov"})
        assert old.status_code==201,old.text
        old_id=old.json()["id"]
        payload={
            "employee_id":employee_id,"day":day,"kind":"accompany","mode":"time_range",
            "starts_at":"2029-04-04T09:00:00+02:00",
            "ends_at":"2029-04-04T11:00:00+02:00",
            "note":"Opravené sprevádzanie podľa podkladov"}
        mismatch=client.post(f"/api/wage-components/{old_id}/replace",headers=headers,
                             json={**payload,"day":"2029-04-05"})
        assert mismatch.status_code==422,mismatch.text
        original=client.get(
            "/api/wage-components?year=2029&month=4&employee_id="+str(employee_id),
            headers=headers).json()
        assert next(row for row in original if row["id"]==old_id)["active"] is True
        updated=client.post(f"/api/wage-components/{old_id}/replace",headers=headers,json=payload)
        assert updated.status_code==200,updated.text
        before,after=updated.json()["old"],updated.json()["new"]
        assert before["id"]==old_id and before["active"] is False
        assert before["cancelled_by"]
        assert after["active"] is True and after["id"]!=old_id
        assert after["kind"]=="accompany"
        entries=client.get(
            "/api/wage-components?year=2029&month=4&employee_id="+str(employee_id),
            headers=headers).json()
        assert next(row for row in entries if row["id"]==old_id)["active"] is False
        assert next(row for row in entries if row["id"]==after["id"])["active"] is True
        again=client.post(f"/api/wage-components/{old_id}/replace",headers=headers,json=payload)
        assert again.status_code==404
