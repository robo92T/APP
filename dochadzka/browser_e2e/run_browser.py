"""Headless Chromium UI smoke and employee->admin->employee request round-trip.

All browser interactions use local ephemeral test database, never live BID records.
"""
import asyncio
import os
from playwright.async_api import async_playwright

BASE="http://127.0.0.1:8000"
ADMIN_VIEWS=["dashboard","organization","employees","requests","shifts","travel",
             "meals","approvalCenter","groupReport","reports","corrections","quality",
             "payroll","exports","legal","legalMonitor","holidays","terminal","qrTransitions","accounts","settings"]

async def login(page,username,password):
    await page.goto(BASE+"/",wait_until="domcontentloaded")
    await page.locator("#username").fill(username)
    await page.locator("#password").fill(password)
    await page.locator("#loginForm button[type=submit]").click()
    await page.locator("#app:not(.hidden)").wait_for(timeout=25000)
    await page.wait_for_timeout(500)

async def admin_nav(page,view):
    await page.locator('.sidebar .nav[data-view="'+view+'"]').click()
    await page.wait_for_timeout(700)
    assert await page.locator("#content").count(),f"Admin view missing: {view}"
    error=page.locator("#content > .error")
    if await error.count() and await error.is_visible():
        raise AssertionError(f"Admin view {view}: {(await error.inner_text())[:300]}")
    print("ADMIN_VIEW_OK",view,flush=True)

async def main():
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(headless=True)
        a=await browser.new_context(viewport={"width":1360,"height":920},locale="sk-SK")
        w=await browser.new_context(viewport={"width":390,"height":844},is_mobile=True,
                                    has_touch=True,locale="sk-SK")
        admin=await a.new_page()
        employee=await w.new_page()
        failures=[]
        for page,label in [(admin,"admin"),(employee,"employee")]:
            page.on("pageerror",lambda e,label=label: failures.append((label,str(e))))
            page.on("response",lambda response,label=label: failures.append(
                (label,"HTTP "+str(response.status)+" "+response.url))
                if "/api/" in response.url and response.status>=500 else None)
        await login(admin,os.environ["BOOTSTRAP_ADMIN_USERNAME"],os.environ["BOOTSTRAP_ADMIN_PASSWORD"])
        await login(employee,"demo.zamestnanec",os.environ["DEMO_EMPLOYEE_PASSWORD"])

        # Dashboard summary tiles must be actual tappable navigation buttons.
        await admin.locator('#content button.stat-action[data-go="requests"]').click()
        await admin.locator("#pageTitle").filter(has_text="Neprítomnosti").wait_for(timeout=10000)
        print("ADMIN_DASHBOARD_TILE_OK",flush=True)
        await admin_nav(admin,"dashboard")
        # Navigate all 19 administrator sections to catch broken module links.
        for view in ADMIN_VIEWS:
            await admin_nav(admin,view)

        # Admin can disable mandatory notes while backend audit remains enabled.
        await admin_nav(admin,"settings")
        toggle=admin.locator("#settingRequireReason")
        assert await toggle.is_checked()
        await toggle.uncheck()
        await admin.locator("#settingDefaultAddType").select_option("wage")
        await admin.locator("#settingHighlightWarnings").uncheck()
        await admin.locator("#settingSaveReason").click()
        await admin.locator("#settingReasonStatus").filter(has_text="nepovinná").wait_for(timeout=15000)
        await admin_nav(admin,"corrections")
        assert not await admin.locator('#correctAddForm [name="reason"]').evaluate('(node)=>node.required')
        await admin_nav(admin,"groupReport")
        await admin.locator('#grWageForm [name="note"]').wait_for(timeout=15000)
        assert not await admin.locator('#grWageForm [name="note"]').evaluate('(node)=>node.required')
        await admin_nav(admin,"settings")
        assert await admin.locator("#settingDefaultAddType").input_value()=="wage"
        assert not await admin.locator("#settingHighlightWarnings").is_checked()
        await toggle.check()
        await admin.locator("#settingDefaultAddType").select_option("punch")
        await admin.locator("#settingHighlightWarnings").check()
        await admin.locator("#settingSaveReason").click()
        await admin.locator("#settingReasonStatus").filter(has_text="zapnutý").wait_for(timeout=15000)
        print("ADMIN_REASON_SETTINGS_TOGGLE_OK",flush=True)

        # Inline group-report editing must open a full daily employee month view.
        await admin_nav(admin,"groupReport")
        await admin.locator("#grMonth").click()
        await admin.locator('#grDate[type="month"]').wait_for(timeout=15000)
        await admin.locator("#grDate").fill("2026-11")
        await admin.locator("#grDate").dispatch_event("change")
        await admin.locator('#grTable [data-gr-cell][data-gr-field="worked_min"]').first.wait_for(timeout=20000)
        await admin.locator('#grTable [data-gr-cell][data-gr-field="worked_min"]').first.click()
        await admin.locator("#grPersonalTable tbody tr").first.wait_for(timeout=20000)
        assert await admin.locator("#grPersonalTable tbody tr").count()>=20
        await admin.locator("#grAddRecord").wait_for(timeout=20000)
        assert not await admin.locator("#grPersonPunchForm").is_visible()
        assert not await admin.locator("#grPersonWageForm").is_visible()
        assert not await admin.locator("#grPersonAbsenceForm").is_visible()
        await admin.locator("#grAddRecord").click()
        await admin.locator("#grAddRecordType").select_option("wage")
        await admin.locator("#grAddContinue").click()
        await admin.locator("#grPersonWageForm").wait_for(timeout=20000)
        assert not await admin.locator("#grPersonPunchForm").is_visible()
        assert not await admin.locator("#grPersonAbsenceForm").is_visible()
        await admin.locator("#grFormCancel").click()
        assert not await admin.locator("#grPersonWageForm").is_visible()
        await admin.locator('#grPersonalTable [data-person-day]').first.click()
        await admin.locator("#grAddRecord").wait_for(timeout=20000)
        await admin.locator("#grClose").click()
        print("ADMIN_GROUP_INLINE_EDITOR_OK",flush=True)

        # Verify employee UI: mobile bottom bar and calendar are touch operable.
        await employee.locator('#mobileBottomNav [data-mobile-tab="requests"]').click()
        await employee.locator("#bid-request-form").wait_for(timeout=12000)
        assert not await employee.locator('.sidebar .nav[data-view="employees"]').is_visible()
        await employee.locator('#bid-request-form [name="kind"]').select_option("vacation")
        await employee.locator('#bid-request-form [name="start"]').fill("2027-06-08")
        await employee.locator('#bid-request-form [name="end"]').fill("2027-06-08")
        await employee.locator('#bid-request-form [name="note"]').fill("UI end-to-end demonstration")
        await employee.locator('#bid-request-form button[type=submit]').click()
        await employee.locator(".bid-request-success").wait_for(timeout=20000)
        status=await employee.locator(".bid-request-success").inner_text()
        assert "Žiadosť" in status and "Čaká" in status,status
        print("EMPLOYEE_SUBMIT_OK",flush=True)

        await admin_nav(admin,"requests")
        row=admin.locator("#content tbody tr").filter(has_text="2027-06-08").filter(has_text="Filip Ukážkový")
        assert await row.count()==1,f"New request not found or duplicated, matches: {await row.count()}"
        assert "pending" in await row.inner_text()
        await row.locator("[data-approve]").click()
        await admin.locator("#content tbody tr").filter(has_text="2027-06-08").filter(has_text="Filip Ukážkový").locator(".pill.approved").wait_for(timeout=20000)
        print("ADMIN_APPROVAL_OK",flush=True)

        # Employee refreshes own requests, which must now display approved.
        await employee.locator('#mobileBottomNav [data-mobile-tab="requests"]').click()
        await employee.locator('.bid-request-history-item').filter(has_text="2027-06-08").locator('.bid-day-tag-approved').wait_for(timeout=20000)
        await employee.locator('[data-cal-day="2027-06-08"]').click()
        assert "Schválené" in await employee.locator("#bid-requests-detail").inner_text()
        print("EMPLOYEE_APPROVAL_VISIBLE_OK",flush=True)

        # Admin monthly calendar shows same employee/day as employee report.
        await admin_nav(admin,"reports")
        await admin.locator("#empSelect").select_option(label="Filip Ukážkový")
        await admin.locator("#reportFrom").fill("2027-06-01")
        await admin.locator("#reportFrom").dispatch_event("change")
        # Desktop Reports keeps the calendar and adds a full editable month-by-day table underneath.
        await admin.locator('#adminMonthlyTable .gr-personal-grid tbody tr').first.wait_for(timeout=20000)
        assert await admin.locator('#adminMonthlyTable .gr-personal-grid tbody tr').count()==30
        assert await admin.locator('#adminMonthlyTable #grPersonMonth').input_value()=="2027-06"
        assert await admin.locator('#adminMonthlyTable [data-person-col="doctor_min"]').count()==1
        await admin.locator('#adminMonthlyTable .gr-personal-cell[data-person-day="2027-06-08"][data-person-field="first_in"]').click()
        await admin.locator('#adminMonthlyTable #grAddRecord').wait_for(timeout=20000)
        assert not await admin.locator('#adminMonthlyTable #grPersonPunchForm').is_visible()
        assert "2027-06-08" in await admin.locator('#adminMonthlyTable #grPersonDayEditor').inner_text()
        await admin.locator('#adminMonthlyTable #grAddRecord').click()
        await admin.locator('#adminMonthlyTable #grAddRecordType').select_option("punch")
        await admin.locator('#adminMonthlyTable #grAddContinue').click()
        await admin.locator('#adminMonthlyTable #grPersonPunchForm').wait_for(timeout=20000)
        assert not await admin.locator('#adminMonthlyTable #grPersonWageForm').is_visible()
        assert not await admin.locator('#adminMonthlyTable #grPersonAbsenceForm').is_visible()
        print("ADMIN_REPORT_INLINE_MONTH_TABLE_OK",flush=True)
        await admin.locator('[data-cal-day="2027-06-08"]').wait_for(timeout=20000)
        await admin.locator('[data-cal-day="2027-06-08"]').click()
        assert "jún" in (await admin.locator("#bid-admin-day").inner_text()).lower()
        print("ADMIN_CALENDAR_DAY_OK",flush=True)

        await employee.locator('#mobileBottomNav [data-mobile-tab="reports"]').click()
        await employee.locator(".bid-calendar-panel").wait_for(timeout=16000)
        print("EMPLOYEE_CALENDAR_OK",flush=True)

        if failures:
            raise AssertionError("Browser JavaScript errors: "+str(failures[:8]))
        await browser.close()

if __name__=="__main__":
    asyncio.run(main())
