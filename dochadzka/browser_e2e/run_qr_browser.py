"""Real Chromium: employee mobile QR -> configured kiosk -> admin HR -> employee.

All interactions take place against the isolated GitHub Actions SQLite DB.
No production device keys, attendance records or QR tokens are touched.
"""
import asyncio
import json
import os
from playwright.async_api import async_playwright
from run_browser import login,admin_nav,BASE

async def main():
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(headless=True)
        a=await browser.new_context(viewport={"width":1320,"height":920},locale="sk-SK")
        w=await browser.new_context(viewport={"width":390,"height":844},
            has_touch=True,is_mobile=True,locale="sk-SK")
        admin=await a.new_page()
        employee=await w.new_page()
        js_errors=[]
        for page,label in ((admin,"admin"),(employee,"employee")):
            page.on("pageerror",lambda e,label=label:js_errors.append((label,str(e))))
            page.on("response",lambda r,label=label:js_errors.append(
                (label,"API HTTP "+str(r.status)+" "+r.url))
                if "/api/" in r.url and r.status>=500 else None)
        await login(admin,os.environ["BOOTSTRAP_ADMIN_USERNAME"],os.environ["BOOTSTRAP_ADMIN_PASSWORD"])
        await login(employee,"demo.zamestnanec",os.environ["DEMO_EMPLOYEE_PASSWORD"])
        token=await admin.evaluate("sessionStorage.getItem('attendance_token')")
        device=await admin.request.post(BASE+"/api/devices",
            headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"},
            data=json.dumps({"name":"BID Chrome QR E2E scanner", "location":"Isolated CI"}),
            timeout=15000)
        assert device.status==200,await device.text()
        dev=await device.json()
        kiosk=await a.new_page()
        await kiosk.goto(BASE+"/kiosk")
        await kiosk.evaluate("""([id,key])=>{
           sessionStorage.setItem('bid_device_id',String(id));
           sessionStorage.setItem('bid_device_key',key);
        }""",[dev["id"],dev["device_key"]])
        await kiosk.reload()
        await kiosk.locator("#qrScanInput").wait_for()
        assert await kiosk.locator("#qrCameraStart").count()==1
        print("BID_QR_KIOSK_CONFIGURED",flush=True)

        async def make_qr(kind):
            async with employee.expect_response(
                lambda r: r.url.endswith("/api/me/qr/state")
                          and r.request.method=="GET",
                timeout=15000) as state_receipt:
                await employee.locator('#mobileBottomNav [data-mobile-tab="qr"]').click()
            state_response=await state_receipt.value
            assert state_response.status==200,await state_response.text()
            fresh_state=await state_response.json()
            print("BID_QR_EMPLOYEE_STATE",fresh_state["state"],fresh_state.get("open_reason"),flush=True)
            await employee.locator("#qrCreate").wait_for(timeout=15000)
            if kind:
                # The employee cannot change the mandatory work/return reason
                # while offsite; selecting an already-selected disabled select
                # would hang Playwright, so assert the enforced value instead.
                if await employee.locator("#qrReason").is_disabled():
                    assert await employee.locator("#qrReason").input_value()==kind
                else:
                    await employee.locator("#qrReason").select_option(kind)
            async with employee.expect_response(
                lambda r: r.url.endswith("/api/me/qr/issue") and r.request.method=="POST",
                timeout=15000) as receipt:
                await employee.locator("#qrCreate").click()
            response=await receipt.value
            assert response.status==200,await response.text()
            item=await response.json()
            assert await employee.locator("#qrCodeImage").count()==1
            assert item["image_data_url"].startswith("data:image/png;base64,")
            return item

        async def scan(item):
            await kiosk.locator("#qrScanInput").fill(item["scan_payload"])
            # Previous positive feedback remains on screen, so wait for the
            # actual POST response rather than matching stale "zapísané".
            async with kiosk.expect_response(
                lambda r: r.url.endswith("/api/qr/terminal/scan")
                          and r.request.method=="POST",
                timeout=15000) as receipt:
                await kiosk.locator("#qrScanSubmit").click()
            response=await receipt.value
            assert response.status==200,await response.text()
            await kiosk.locator("#qrTerminalFeedback").filter(has_text="zapísané").wait_for(timeout=15000)
            return (await kiosk.locator("#qrTerminalFeedback").inner_text())

        # A freshly arriving employee must be able to select a wage reason
        # instead of seeing a disabled "Práca" dropdown.
        await employee.locator('#mobileBottomNav [data-mobile-tab="qr"]').click()
        await employee.locator("#qrReason").wait_for()
        assert await employee.locator("#qrReason").is_enabled(), "Fresh arrival category picker is disabled"
        assert await employee.locator('#qrReason option[value="doctor"]').count()==1
        assert await employee.locator('#qrReason option[value="accompany"]').count()==1
        assert await employee.locator('#qrReason option[value="doctor_unpaid"]').count()==0
        assert await employee.locator('#qrReason option[value="accompany_unpaid"]').count()==0
        print("BID_QR_SIMPLE_DOCTOR_ACCOMPANY_REASONS_OK",flush=True)
        await employee.locator("#qrReason").select_option("blood_donation")
        assert await employee.locator("#qrReason").input_value()=="blood_donation"
        print("BID_QR_FRESH_ARRIVAL_REASON_SELECTABLE_OK",flush=True)
        # Work IN. Already-seeded November demo punches end with OUT.
        item=await make_qr("work")
        assert item["action"]=="in"
        assert "Práca" in await scan(item)
        print("BID_QR_MOBILE_WORK_IN_OK",flush=True)

        item=await make_qr("doctor")
        assert item["action"]=="out"
        assert "Lekár" in await scan(item)
        print("BID_QR_MOBILE_DOCTOR_OUT_OK",flush=True)

        item=await make_qr(None)
        assert item["action"]=="in" and item["reason"]=="doctor",item
        assert "Lekár" in await scan(item)
        print("BID_QR_MOBILE_DOCTOR_RETURN_OK",flush=True)

        await admin_nav(admin,"qrTransitions")
        # Direct URL must open the correct HR history, not reset to Dashboard.
        await admin.reload()
        await admin.locator("#qrAdminReload").wait_for(timeout=15000)
        assert await admin.evaluate("location.hash")=="#qrTransitions"
        await admin.locator(".qr-audit-summary").wait_for(timeout=12000)
        assert int(await admin.locator(".qr-audit-summary strong").first.inner_text())>=3
        print("BID_QR_DIRECT_LINK_AUDIT_OK",flush=True)
        approval=admin.locator("#content [data-qr-approve]").first
        await approval.wait_for(timeout=15000)
        assert await admin.locator("#content [data-qr-classify]").count()>=1, "Admin HR paid/unpaid control missing"
        print("BID_QR_ADMIN_CLASSIFICATION_VISIBLE_OK",flush=True)
        admin.on("dialog",lambda d: asyncio.create_task(d.accept()))
        await approval.click()
        await admin.locator("#content .qr-history-table").get_by_text("Schválené HR").first.wait_for(timeout=20000)
        print("BID_QR_ADMIN_HR_APPROVAL_OK",flush=True)
        await employee.locator('#mobileBottomNav [data-mobile-tab="qr"]').click()
        await employee.locator(".qr-history-table").get_by_text("Schválené HR").first.wait_for(timeout=16000)
        print("BID_QR_EMPLOYEE_APPROVAL_VISIBLE_OK",flush=True)

        item=await make_qr("lunch")
        assert item["action"]=="break_start"
        await scan(item)
        item=await make_qr(None)
        assert item["action"]=="break_end" and item["reason"]=="lunch"
        await scan(item)
        print("BID_QR_LUNCH_START_END_OK",flush=True)
        await employee.locator('#mobileBottomNav [data-mobile-tab="qr"]').click()
        await employee.locator('select#qrReason option[value="blood_donation"]').wait_for(state="attached",timeout=10000)
        await employee.locator('select#qrReason option[value="service_errand"]').wait_for(state="attached",timeout=10000)
        print("BID_QR_SHARED_WAGE_CATEGORIES_OK",flush=True)

        if js_errors:raise AssertionError("Browser errors: "+str(js_errors[:10]))
        await browser.close()
        print("BID_QR_REAL_BROWSER_E2E_PASS",flush=True)

if __name__=="__main__":
    asyncio.run(main())
