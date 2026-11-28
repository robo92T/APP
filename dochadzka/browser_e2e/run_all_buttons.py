"""Broad real-Chromium clickable-controls/back/loop audit (isolated demo database).

Checks actual rendered buttons and navigation for admin desktop + mobile employee.
Destructive forms are covered by existing API tests; we list but never blindly
submit a form or change password, close periods or alter accounts.
"""
import asyncio
import json
import os
import re
from collections import Counter
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError

BASE="http://127.0.0.1:8000"
ADMIN_VIEWS=["dashboard","organization","employees","requests","shifts","travel",
    "meals","approvalCenter","groupReport","reports","corrections","quality",
    "payroll","exports","legal","legalMonitor","holidays","terminal","qrTransitions","accounts"]
EMP_VIEWS=["dashboard","qr","reports","requests","accounts"]
errors=[]
inventory=[]
actions=[]
active_run=0
click_context={'role':'none','view':'','button':''}

def log(label,obj):
    print(label+" "+json.dumps(obj,ensure_ascii=False),flush=True)

async def login(page,user,password):
    await page.goto(BASE+"/",wait_until="domcontentloaded")
    await page.locator("#username").fill(user)
    await page.locator("#password").fill(password)
    await page.locator("#loginForm button[type=submit]").click()
    await page.locator("#app:not(.hidden)").wait_for(timeout=20000)
    await page.wait_for_timeout(200)
    assert await page.evaluate("!!history.state?.bidAttendanceView"),"initial SPA route not registered"
    assert await page.evaluate("location.hash")== "#dashboard","bad initial view"

def trap(page,role):
    page.on("pageerror",lambda e: errors.append({"role":role,"kind":"js","text":str(e)[:250],
        "stack":str(getattr(e,"stack",""))[:750],"during":dict(click_context)}))
    page.on("response",lambda r: errors.append({"role":role,"kind":"http","text":str(r.status)+" "+r.url})
      if "/api/" in r.url and r.status>=500 else None)
    page.on("dialog",lambda d: asyncio.create_task(d.dismiss()))

async def switch(page,view,who):
    await page.evaluate("(name)=>window.navigate(name)",view)
    await page.wait_for_timeout(230)
    assert await page.locator(f'.sidebar .nav[data-view="{view}"].active').count()==1,f"{who}: not active {view}"
    assert (await page.locator("#content").inner_text()).strip(),f"{who}: blank view {view}"
    assert await page.locator("#content > .error").count()==0,f"{who}: error screen {view}"
    assert await page.evaluate("location.hash")== "#"+view,f"{who}: wrong URL {view}"

async def history_test(page,views,label):
    # Direct real clicks, not evaluate(window.navigate), then actual browser back.
    await switch(page,"dashboard",label)
    path=["dashboard",*views]
    initial=await page.evaluate("history.length")
    for v in views:
        # Employee view is mobile: the desktop sidebar is intentionally hidden.
        selector=(f'#mobileBottomNav [data-mobile-tab="{v}"]' if label=="employee"
                  else f'.sidebar .nav[data-view="{v}"]')
        if label=="employee" and not await page.locator(selector).count():
            await page.locator("#mobileMoreToggle").click()
            await page.locator(f'#mobileMoreList [data-mobile-menu-view="{v}"]').click(timeout=5000)
        else:
            await page.locator(selector).click(timeout=5000)
        await page.wait_for_function('(v)=>[...document.querySelectorAll(".sidebar .nav")].some(n=>n.dataset.view===v&&n.classList.contains("active"))',arg=v,timeout=9000)
        assert await page.evaluate("location.hash")=="#"+v,f"{label} route URL mismatch {v}"
    for v in reversed(path[:-1]):
        await page.go_back(wait_until="domcontentloaded",timeout=12000)
        await page.wait_for_function('(v)=>[...document.querySelectorAll(".sidebar .nav")].some(n=>n.dataset.view===v&&n.classList.contains("active"))',arg=v,timeout=9000)
        assert await page.evaluate("location.hash")=="#"+v,f"{label} back loop: expected {v}"
    for v in path[1:]:
        await page.go_forward(wait_until="domcontentloaded",timeout=12000)
        await page.wait_for_function('(v)=>[...document.querySelectorAll(".sidebar .nav")].some(n=>n.dataset.view===v&&n.classList.contains("active"))',arg=v,timeout=9000)
        assert await page.evaluate("location.hash")=="#"+v,f"{label} forward loop: expected {v}"
    assert await page.evaluate("history.length") <= initial+len(views)+1, f"{label} Back/Forward created a navigation loop"
    log("BID_BACK_FORWARD_OK",{"role":label,"back_steps":len(views),"forward_steps":len(views),"history_initial":initial,"history_final":await page.evaluate("history.length")})

async def mobile_menu(page,label):
    await page.locator("#mobileMoreToggle").click()
    await page.locator("#mobileMoreOverlay:not(.hidden)").wait_for()
    expected=await page.locator("#mobileMoreList [data-mobile-menu-view]").count()
    assert expected==len(ADMIN_VIEWS if label=="admin-mobile" else EMP_VIEWS),(label,expected)
    await page.locator("#mobileMoreSearch").fill("žiad")
    assert await page.locator('#mobileMoreList [data-mobile-menu-view="requests"]').is_visible()
    assert not await page.locator('#mobileMoreList [data-mobile-menu-view="holidays"]').is_visible() if label=="admin-mobile" else True
    await page.locator("#mobileMoreClose").click()
    await page.wait_for_function("document.querySelector('#mobileMoreOverlay')?.classList.contains('hidden')")
    await page.locator("#mobileMoreToggle").click()
    await page.keyboard.press("Escape")
    await page.wait_for_function("document.querySelector('#mobileMoreOverlay')?.classList.contains('hidden')")
    await page.locator("#mobileMoreToggle").click()
    await page.locator('#mobileMoreList [data-mobile-menu-view="requests"]').click()
    await page.wait_for_function('()=>[...document.querySelectorAll(".sidebar .nav")].some(n=>n.dataset.view==="requests"&&n.classList.contains("active"))')
    await page.wait_for_function("document.querySelector('#mobileMoreOverlay')?.classList.contains('hidden')")
    log("BID_MOBILE_MENU_OK",{"role":label,"entries":expected,"search":True,"escape":True,"close":True,"navigation":True})

def classify(item):
    if not item["enabled"]:
        return "disabled"
    if item["form"]:
        return "form-submit-skipped"
    ident=item["id"].lower()
    text=item["text"].lower()
    if any(v in ident for v in ("approve","reject","delete","reset","closemonth",
                                "payrollclose","payrollopen","requestsubmit")):
        return "write-skipped"
    unsafe=("odstrán","vymaž","zmaž","zrušiť cestu","uzavrieť","odomknúť",
            "schváliť","zamietnuť","potvrdiť","pípnutie","nahradiť",
            "vyčistiť","resetovať","spustiť","generovať","uložiť šablónu",
            "vytvoriť účet","odhlásiť","zmeniť heslo","tvorba",
            "odobrať","vypnúť","povoliť gps","zakázať gps","inštalovať")
    if any(v in text for v in unsafe):
        return "write-skipped"
    if item["id"] in ("enableMfa","selfPdf","encryptedBackup"):
        return "sensitive-or-download-skipped"
    if any(a in item["attr"] for a in ("data-field-permission","data-approve","data-reject",
         "data-quick-absence","data-punch-void","data-punch-edit","data-legal-rollback",
         "data-proposal-approve","data-proposal-reject")):
        return "write-skipped"
    if item["tag"]!="BUTTON":
        return "other"
    return "click"

async def buttons(page,view,role,limit=180):
    await switch(page,view,role)
    total=await page.locator("#content button:visible").count()
    descriptors=await page.locator("#content button:visible").evaluate_all("""els=>els.map((el,i)=>({
      index:i,id:el.id||'',text:(el.innerText||el.getAttribute('aria-label')||'').trim().slice(0,100),
      attr:[...el.attributes].map(x=>x.name).join(' '),
      form:!!el.closest('form'),
      enabled:!el.disabled,tag:el.tagName
    }))""")
    inventory.extend({"role":role,"view":view,**d,"type":classify(d)} for d in descriptors)
    count=0
    for desc in descriptors[:limit]:
        if classify(desc)!="click":continue
        await switch(page,view,role)
        loc=page.locator("#content button:visible").nth(desc["index"])
        try:
            if await loc.count()==0:raise ValueError("Button index absent after re-render")
            actual=(await loc.inner_text()).strip()[:100]
            if actual!=desc["text"] and actual!=desc["text"].replace("\n"," "):
                # Similar list length but different content after re-render: prefer exact id.
                if desc["id"] and await page.locator("#"+desc["id"]).count():
                    loc=page.locator("#"+desc["id"])
                else:
                    actions.append({"role":role,"view":view,"button":desc["text"],"result":"unstable-skipped"})
                    continue
            if not await loc.is_enabled():
                actions.append({"role":role,"view":view,"button":desc["text"],"result":"disabled-skipped"})
                continue
            click_context.update({"role":role,"view":view,"button":desc["text"]})
            before=await page.evaluate("location.hash")
            await loc.click(timeout=6500)
            await page.wait_for_timeout(230)
            if await page.locator("#content > .error").count():
                raise AssertionError((await page.locator("#content > .error").inner_text())[:180])
            # Every click must leave the page responsive (body, DOM and browser).
            stable=await page.evaluate("""() => ({
              ok:!!document.querySelector('#app:not(.hidden)'),
              count:document.querySelectorAll('#content button').length,
              body:document.body.scrollHeight,
              href:location.href
            })""")
            assert stable["ok"] and stable["body"]<500000,f"UI unresponsive after {desc['text']}"
            actions.append({"role":role,"view":view,"button":desc["text"],"result":"PASS","route_before":before,"route_after":await page.evaluate("location.hash")})
            count+=1
        except Exception as exc:
            actions.append({"role":role,"view":view,"button":desc["text"],"result":"FAIL","detail":str(exc)[:240]})
    log("BID_BUTTON_SECTION",{"role":role,"view":view,"rendered":len(descriptors),
        "clicked":count,"skipped":sum(1 for d in descriptors if classify(d)!="click"),
        "failures":sum(1 for d in actions if d["role"]==role and d["view"]==view and d["result"]=="FAIL")})

async def modal_test(page):
    await switch(page,"employees","admin")
    await page.locator("#hrNew").click()
    await page.locator("#hrModalHost .hr-dialog").wait_for()
    await page.locator("#hrClose").click()
    assert await page.locator("#hrModalHost .hr-dialog").count()==0
    await page.locator("#hrNewTemplate").click()
    await page.locator("#hrModalHost .hr-dialog").wait_for()
    await page.locator("#hrTemplateCancel").click()
    assert await page.locator("#hrModalHost .hr-dialog").count()==0
    log("BID_MODAL_CLOSE_OK",{"employee_new":True,"employee_template":True})

async def calendar_back_test(page,role):
    await switch(page,"requests",role)
    cal=page.locator("#content .bid-calendar-panel")
    if role=="employee":
        await cal.wait_for()
        before=await cal.locator(".bid-calendar-controls strong").inner_text()
        await cal.locator('[data-cal-move="1"]').click()
        await page.wait_for_timeout(250)
        after=await cal.locator(".bid-calendar-controls strong").inner_text()
        assert before!=after,(before,after)
        await cal.locator('[data-cal-move="-1"]').click()
        # The click schedules an async fetch; wait for its completed render.
        try:
            await page.wait_for_function(
                '(expected)=>document.querySelector("#content .bid-calendar-controls strong")?.innerText.trim()===expected',
                arg=before,timeout=4000
            )
            log("BID_CALENDAR_PREV_NEXT_OK",{"role":role,"month_restored":before})
        except PlaywrightTimeoutError:
            actual=await cal.locator(".bid-calendar-controls strong").inner_text()
            log("BID_CALENDAR_PREV_NEXT_FAIL",{"role":role,"before":before,"next":after,"after_back_click":actual})
            errors.append({"role":role,"kind":"calendar_month_loop","text":f"month {before} -> {after} -> {actual}"})

async def main():
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(headless=True)
        a=await browser.new_context(viewport={"width":1360,"height":920},locale="sk-SK",accept_downloads=True)
        e=await browser.new_context(viewport={"width":390,"height":844},is_mobile=True,
                    has_touch=True,locale="sk-SK",accept_downloads=True)
        admin=await a.new_page()
        employee=await e.new_page()
        trap(admin,"admin")
        trap(employee,"employee")
        await login(admin,os.environ["BOOTSTRAP_ADMIN_USERNAME"],os.environ["BOOTSTRAP_ADMIN_PASSWORD"])
        await login(employee,"demo.zamestnanec",os.environ["DEMO_EMPLOYEE_PASSWORD"])
        await history_test(admin,["employees","requests","reports","dashboard","organization","quality"],"admin")
        await history_test(employee,["qr","requests","reports","accounts","dashboard"],"employee")
        await mobile_menu(employee,"employee")
        await modal_test(admin)
        await calendar_back_test(employee,"employee")
        for view in ADMIN_VIEWS:
            await buttons(admin,view,"admin")
        for view in EMP_VIEWS:
            await buttons(employee,view,"employee")
        failures=[x for x in actions if x["result"]=="FAIL"]
        classes=Counter(x["type"] for x in inventory)
        output={
          "admin_sections":len(ADMIN_VIEWS),
          "employee_sections":len(EMP_VIEWS),
          "buttons_inventory":len(inventory),
          "buttons_actually_clicked":sum(x["result"]=="PASS" for x in actions),
          "buttons_skip_types":dict(classes),
          "failed_clicks":failures[:25],
          "runtime_errors":errors[:25],
          "loops_detected":sum(x["kind"]=="calendar_month_loop" for x in errors),
        }
        log("BID_ALL_BUTTONS_RESULT",output)
        await browser.close()
        if errors or failures:
            raise AssertionError(f"Browser audit failures: {errors[:8]} {failures[:8]}")
if __name__=="__main__":
    asyncio.run(main())
