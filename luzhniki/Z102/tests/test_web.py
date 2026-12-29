"""Run python -B tests/test_web.py. Ephemeral loopback stub, no credentials or device required."""
import asyncio
import hashlib
import gzip
import re
import json
import os
from pathlib import Path
import tempfile

from aiohttp import web
from playwright.async_api import async_playwright, expect


PAGE = Path(__file__).resolve().parents[1] / "firmware" / "web" / "index.html"
SHOTS = Path(os.getenv("Z102_WEB_SHOTS", tempfile.gettempdir()))
TEST_PIN = "08461235"
TOKEN = "fe" * 32
IMAGE = b"\xe9" + bytes(1535)
MANIFEST = dict(build=17, size=len(IMAGE), sha256=hashlib.sha256(IMAGE).hexdigest(),
                signature="ab" * 70)


def initial():
    return dict(build=16, whiteSec=0, color1=0,color2=1,color3=2,color4=5, angle1=0, angle2=90, angle3=180, angle4=270, scene=1, dimmer=0, zoom=128, focus=128, mode="sensor", cooldown=3000,
                uartBytes=66300,uartErr=2,uartOver=1,uartBad=7,uartGaps=5,uartMaxMs=743,
                netAttempts=4,wssFails=1,wssDrops=2,wssLast="heartbeat_timeout",
                kind="radar", input=False, triggers=42, last="sensor", active=False, configured=False,
                ip="0.0.0.0", wss=False, host="", port=443, phy=1, frames=19876, uptime=552,
                busy=False, pending=False, zone=dict(xmin=-750, xmax=750, ymin=500, ymax=2000),
                link=dict(source="uart",wireMs=11,bleMs=-1,wireFrames=2210,bleFrames=0,
                          switches=0,peer="",status="off",rssi=0),
                radar=dict(online=True, armed=False, occupied=True, frames=2210,
                           frameMs=34, seenMs=34, targetFrames=1153, gaps=0,
                           trail=[[34+90*i,-380-i*39,1180+i*13,0,0,1460-i*14,790+i*37] for i in range(33)],
                           targets=[dict(slot=1,x=-380, y=1180, speed=30), dict(slot=3,x=1460, y=790, speed=-8)]))


class MockBoard:
    def reset(self):
        self.data = initial()
        self.calls = []
        self.failure = None
        self.state_error = None
        self.violations = []
        self.polls = 0

    async def api(self, req):
        action = req.match_info["op"]
        if req.query_string or req.method == "POST" and req.headers.get("X-OM") != "1":
            self.violations.append(action)
            raise web.HTTPForbidden()
        if action == "login":
            if await req.json() != {"pin": TEST_PIN}:
                return web.json_response({"ok": False}, status=401)
            resp = web.json_response({"ok": True})
            resp.set_cookie("om", "demo", httponly=True, samesite="Strict")
            return resp
        if req.cookies.get("om") != "demo":
            return web.json_response({"ok": False}, status=401)
        if req.method == "GET" and action == "state":
            self.polls += 1
            if self.state_error:
                return web.json_response(dict(ok=False,error=self.state_error),status=503)
            return web.json_response(self.data)
        if req.method != "POST":
            self.violations.append(action)
            raise web.HTTPBadRequest()
        if self.failure:
            status, code = self.failure
            self.failure = None
            return web.json_response(dict(ok=False, error=code), status=status)
        if action == "ota":
            if (req.content_type != "application/octet-stream" or await req.read() != IMAGE
                    or any(req.headers.get("X-" + k) != str(MANIFEST[k]) for k in ("build", "sha256", "signature"))):
                self.violations.append(action)
                raise web.HTTPBadRequest()
            self.data["build"] = MANIFEST["build"]
            payload = {}
        else:
            if req.content_type != "application/json":
                self.violations.append(action)
                raise web.HTTPBadRequest()
            payload = await req.json()
            if action in ("mode", "set"):
                self.data.update(payload)
            elif action == "backup":
                assert set(payload)=={"peer"}
                peer=payload["peer"]
                assert not peer or peer=="HLK-LD2450_9CA4"
                self.data["link"].update(peer=peer, status="streaming" if peer else "off",
                                         bleMs=22 if peer else -1,bleFrames=100 if peer else 0)
            elif action == "standalone":
                self.data.update(active=payload["enable"], dimmer=180 if payload["enable"] else 0)
            elif action == "network":
                if payload.pop("token") != TOKEN:
                    self.violations.append(action)
                self.data.update(configured=True, active=True, **payload)
            elif action not in ("logout", "reboot"):
                self.violations.append(action)
                raise web.HTTPBadRequest()
        self.calls.append((action, payload))
        response = web.json_response({"ok": True})
        if action in ("network", "standalone", "ota", "reboot", "logout", "backup"):
            response.del_cookie("om")
        return response


async def run_case(browser, board, origin, width, height):
    board.reset()
    mobile = width < 800
    context = await browser.new_context(viewport=dict(width=width, height=height),
                                        has_touch=mobile, is_mobile=mobile, service_workers="block")
    errors = []

    async def guard(route):
        if route.request.url.startswith(origin + "/"):
            return await route.continue_()
        errors.append("Unexpected non-local request")
        await route.abort()

    await context.route("**/*", guard)
    page = await context.new_page()
    page.set_default_timeout(4000)
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    accept = False

    async def dialog(d):
        await (d.accept() if accept else d.dismiss())

    page.on("dialog", dialog)
    node = page.locator

    async def shot(section):
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth"), section
        assert not await page.evaluate("document.querySelector('#pin').value.length")
        await page.evaluate("scrollTo(0,0)")
        if not os.getenv("Z102_WEB_SHOTS"): return
        await page.screenshot(path=SHOTS / f"{section}-{width}.png", full_page=True)

    async def login():
        await node("#pin").fill(TEST_PIN)
        await node("#signin").click()
        await expect(node("#app")).to_be_visible()
        await expect(node("#pin")).to_have_value("")

    async def reconnect():
        await expect(node("#restart")).to_be_visible()
        await node("#again").click()
        await login()

    try:
        await page.goto(origin)
        await expect(node("#login")).to_be_visible()
        await shot("login")
        await node("#pin").fill("00000000")
        await node("#signin").click()
        await expect(node("#loginError")).to_have_text("Проверьте PIN-код.")
        await login()
        await expect(node("#points circle")).to_have_count(4)
        await expect(node("#trail path")).to_have_count(20)
        await expect(node("#coords")).to_contain_text("1,24 м")
        await expect(node("#coords")).to_contain_text("-0,08 м/с")
        await expect(node("#coords .track span").last).to_have_text("3")
        await shot("radar")
        board.state_error="report_size"
        await expect(node("#blocked")).to_contain_text("буфер")
        await expect(node("#online")).to_have_text("Нет статуса")
        board.state_error=None
        await expect(node("#online")).to_have_text("На связи")
        board.data["link"]["status"]="unavailable"
        await expect(node("#backupForm")).to_be_hidden()
        await expect(node("#input")).to_have_text("IO13")
        board.data["link"]["status"]="off"
        await expect(node("#backupForm")).to_be_visible()
        await expect(node("#backupBadge")).to_have_text("Выключен")
        await expect(node("#peer")).to_have_value("HLK-LD2450_9CA4")
        old=len(board.calls)
        await node("#peer").fill("HLK-LD2450")
        await node("#backupOn").click()
        await expect(node("#notice")).to_contain_text("полное имя")
        await node("#peer").fill("HLK-LD2450_9CA4")
        await node("#backupOn").click()
        assert len(board.calls)==old
        accept=True
        await node("#backupOn").click()
        await reconnect()
        await expect(node("#backupBadge")).to_have_text("Готов")
        await expect(node("#backupOn")).to_be_disabled()
        board.data["link"].update(source="ble",wireMs=590,switches=1,rssi=-55)
        await expect(node("#input")).to_have_text("Bluetooth")
        await expect(node("#route")).to_contain_text("Bluetooth")
        await expect(node("#backupBadge")).to_have_text("В работе")
        await shot("ble")
        board.data["link"].update(source="uart",wireMs=42,switches=2)
        await expect(node("#input")).to_have_text("IO13")
        await node("#backupOff").click()
        await reconnect()
        await expect(node("#backupBadge")).to_have_text("Выключен")
        accept=False
        polls = board.polls
        await asyncio.sleep(1.05)
        rate = board.polls - polls
        assert 6 <= rate <= 11, rate
        print(f"Map {width}: {rate} reads in 1.05 s")
        radar = board.data["radar"]
        live = dict(radar)
        radar.update(targets=[],seenMs=730,occupied=False,armed=True,trail=[[730,0,0,0,0,1460,790],[3000,0,1,0,0,0,0]])
        await expect(node("#radarHint")).to_contain_text("0,7 с назад")
        await expect(node("#points circle")).to_have_count(0)
        await expect(node("#trail path")).to_have_count(1)
        await expect(node("#coords")).to_be_hidden()
        radar.update(online=False,frameMs=984,trail=[])
        await expect(node("#radarState")).to_have_text("Нет кадров")
        await expect(node("#trail path")).to_have_count(0)
        await expect(node("#radarHint")).to_contain_text("Проверьте питание")
        await shot("lost")
        radar.update(live)
        radar.update(targets=[dict(slot=2,x=0,y=4900,speed=0)],gaps=1,occupied=False)
        await expect(node("#radarHint")).to_contain_text("Весь обзор")
        await node("#scale").click()
        await expect(node("#radarHint")).to_contain_text("за пределами")
        await expect(node("#loss")).to_have_text("Обрывов 1")
        await node("#scale").click()
        radar.update(live)
        await expect(node("#points circle")).to_have_count(4)
        await expect(node('[data-mode]')).to_have_count(0)
        await node("#xmin").fill("740")
        await expect(node("#saveMode")).to_be_disabled()
        await node("#xmin").fill("-950")
        await node("#cooldown").fill("1000")
        board.data["triggers"] = 43
        await expect(node("#triggers")).to_have_text("43")
        await expect(node("#xmin")).to_have_value("-950")
        await node("#saveMode").click()
        await expect(node("#actual")).to_contain_text("Датчик")
        assert board.calls[-1] == ("mode", dict(mode="sensor", kind="radar", cooldown=1000,
                                               zone=dict(xmin=-950, xmax=750, ymin=500, ymax=2000)))
        await expect(node("#kind")).to_have_value("radar")
        await expect(node("#modeNote")).to_contain_text("зону радара")
        await node("#kind").select_option("contact")
        await expect(node("#modeNote")).to_contain_text("IO13")
        await node("#draw").click()
        await node("#plot").evaluate("el=>el.scrollIntoView({block:'center'})")
        bounds = await node("#plot").bounding_box()
        await page.mouse.move(bounds["x"] + bounds["width"] * .3, bounds["y"] + bounds["height"] * .2)
        await page.mouse.down()
        await page.mouse.move(bounds["x"] + bounds["width"] * .7, bounds["y"] + bounds["height"] * .7, steps=4)
        await page.mouse.up()
        assert int(await node("#xmin").input_value()) < -1500
        await node("#saveMode").click()
        await expect(node("#actual")).to_contain_text("Датчик")
        assert board.data["kind"] == "contact"
        await node('[data-page="light"]').click()
        await expect(node("#dimmer")).to_be_disabled()
        await node('[data-scene="3"]').click()
        await expect(node('[data-scene="3"]')).to_have_attribute("aria-pressed", "true")
        assert board.calls[-1] == ("set", {"scene": 3})
        await node('[data-page="system"]').click()
        previous = len(board.calls)
        await node("#standalone").click()
        assert len(board.calls) == previous
        accept = True
        await node("#standalone").click()
        await reconnect()
        await shot("system")
        await node('[data-page="light"]').click()
        await expect(node("#dimmer")).to_have_value("180")
        await shot("light")
        board.data.update(whiteSec=82,busy=True)
        await expect(node("#blocked")).to_contain_text("Белый свет · 82 с")
        await expect(node("#currentScene")).to_have_text("Белый свет")
        await expect(node("#lightState")).to_contain_text("Без гобо")
        await expect(node("#dimmer")).to_be_disabled()
        await expect(node('[data-scene="3"]')).to_be_disabled()
        board.data.update(whiteSec=0,busy=False)
        await expect(node("#dimmer")).to_be_enabled()
        await node("#angle3").fill("181")
        count=len(board.calls)
        await node('[data-preview="3"]').click()
        assert len(board.calls)==count
        await node("#angle3").press("Escape")
        await expect(node("#angle3")).to_have_value("180")
        await expect(node("#color3")).to_have_value("2")
        await node("#color3").select_option("5")
        await node("#color3").press("Escape")
        await expect(node("#color3")).to_have_value("2")
        await node("#color3").select_option("4")
        await node("#angle3").press("ArrowUp")
        await expect(node("#angle3")).to_have_value("183")
        await node('[data-preview="3"]').click()
        await expect(node("#notice")).to_contain_text("Гобо 3 · настройки сохранены")
        await expect(node("#angle3")).to_have_value("183")
        await expect(node("#color3")).to_have_value("4")
        assert board.calls[-1]==("set",{"scene":3,"angle3":183,"color3":4})
        await expect(node("#angle1")).to_have_value("0")
        await node("#focus").fill("150")
        await node("#rzoom").fill("50")
        await node("#applyLight").click()
        await expect(node("#lightState")).to_contain_text("фокус 150")
        assert board.calls[-1] == ("set", {"focus": 150, "zoom": 50})
        for failure, fragment in [((409, "busy"), "занята"), ((429, "limited"), "попыток"),
                                  ((400, "invalid"), "данные")]:
            board.failure = failure
            await node('[data-scene="2"]').click()
            await expect(node("#notice")).to_contain_text(fragment)
        await node('[data-page="system"]').click()
        await node("#host").fill("wss://bad.test")
        await expect(node("#netInfo")).to_contain_text("heartbeat_timeout")
        await expect(node("#uartInfo")).to_contain_text("743 мс")
        await node("#token").fill(TOKEN)
        await node("#saveNetwork").click()
        await expect(node("#notice")).to_contain_text("IPv4")
        await node("#host").fill("unit.test")
        await node("#port").fill("17443")
        await node("#phy").select_option("0")
        previous = len(board.calls)
        accept = False
        await node("#saveNetwork").click()
        assert len(board.calls) == previous
        accept = True
        await node("#saveNetwork").click()
        await reconnect()
        await expect(node("#token")).to_have_value("")
        assert board.calls[-1] == ("network", dict(host="unit.test", port=17443, phy=0))
        await expect(node("#powerCard")).to_be_hidden()
        await node("#image").set_input_files(dict(name="firmware.bin", mimeType="application/octet-stream", buffer=IMAGE))
        for build in (16, 17):
            manifest = dict(MANIFEST, build=build)
            await node("#manifest").set_input_files(dict(name="manifest.json", mimeType="application/json",
                                                        buffer=json.dumps(manifest).encode()))
            await node("#ota").click()
            if build == 16:
                await expect(node("#notice")).to_contain_text("новее")
        await reconnect()
        await expect(node("#build")).to_contain_text("v17")
        assert board.calls[-1] == ("ota", {})
        await node("#reboot").click()
        await reconnect()
        assert board.calls[-1] == ("reboot", {})
        board.data["pending"] = True
        await expect(node("#reboot")).to_be_disabled()
        board.data["pending"] = False
        await expect(node("#reboot")).to_be_enabled()
        await context.clear_cookies()
        await expect(node("#login")).to_be_visible()
        await login()
        await node("#exit").click()
        await expect(node("#login")).to_be_visible()
        assert not errors and not board.violations, (errors, board.violations)
        assert not await page.evaluate("localStorage.length + sessionStorage.length")
        print(f"{width}x{height}: OK ({board.polls} status reads, {len(board.calls)} writes)")
    finally:
        await context.close()


async def run():
    # Browser source budget 50 KiB. Only the gzip asset is linked on ESP32.
    assert PAGE.stat().st_size <= 50 * 1024
    ids=re.findall(r'\bid="([^"]+)"', PAGE.read_text(encoding="utf-8").split("<script>")[0])
    assert len(set(ids))==len(ids), "Duplicate element ID"
    SHOTS.mkdir(parents=True, exist_ok=True)
    board = MockBoard()
    app = web.Application()

    async def index(req):
        firmware=PAGE.parents[1] / "src"
        csp = re.search(r'"Content-Security-Policy","([^"]+)"',(firmware/"local.h").read_text(encoding="utf-8"))[1]
        blob = bytes(int(b,16) for b in re.findall("0x([a-f0-9]{2})",(firmware/"web_asset.h").read_text(encoding="utf-8")))
        assert len(blob)<=18*1024 and gzip.decompress(blob)==PAGE.read_bytes()
        build=re.search(r"#define BUILD_ID (\d+)",(firmware/"identity.h").read_text()).group(1)
        image=Path(os.environ.get("Z102_WEB_IMAGE",PAGE.parents[2]/"release"/("v"+build)/"firmware.bin"))
        assert blob in image.read_bytes()
        return web.Response(body=blob, content_type="text/html", charset="utf-8",
                            headers={"Content-Encoding":"gzip","Content-Security-Policy":csp})

    app.router.add_get("/", index)
    app.router.add_route("*", "/api/{op}", board.api)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        origin = "http://127.0.0.1:" + str(runner.addresses[0][1])
        with tempfile.TemporaryDirectory(dir=SHOTS) as tmp:
            env = {k: v for k, v in os.environ.items() if k.upper() in {
                "PATH", "SYSTEMROOT", "WINDIR", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
                "HOME", "LANG", "PLAYWRIGHT_BROWSERS_PATH"}}
            env.update(TEMP=tmp, TMPDIR=tmp, TMP=tmp)
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(headless=True, env=env, args=[
                    "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
                    "--disable-sync", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
                try:
                    for w, h in ((1366, 850), (320, 680), (390, 844)):
                        await run_case(browser, board, origin, w, h)
                finally:
                    await browser.close()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(run())
