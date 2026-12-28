"""Loopback release test. Run python -B tests/e2e.py with Playwright Chromium installed.

Uses the shipped server and CLI as subprocesses, a real browser, and a simulated
Z102. Never uses production credentials, a signing key, or the real redirect URL.
The single JSON report goes to stdout. No changes to the OS certificate store.
"""
import asyncio
import base64
from contextlib import asynccontextmanager, ExitStack
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import sys
import tempfile
import time

from aiohttp import ClientSession, web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from playwright.async_api import async_playwright


ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "keys/public.pem"
MANIFEST = ROOT / "release/v7/manifest.json"
IMAGE = ROOT / "release/v7/firmware.bin"
HOST = "127.0.0.1"
REPORT = {"device": "simulated", "network": "loopback", "checks": []}


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def verify(public, meta, blob):
    digest = hashlib.sha256(blob).hexdigest()
    check(meta["build"] == 7 and meta["size"] == len(blob) and meta["sha256"] == digest,
          "Unexpected release metadata or SHA-256")
    public.verify(bytes.fromhex(meta["signature"]),
                  f"OMZ102:1:7:{len(blob)}:{digest}".encode(), ec.ECDSA(hashes.SHA256()))


def ephemeral_tls(directory):
    # Separate, short-lived test identity for loopback HTTPS and WSS.
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, HOST)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(minutes=30))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(HOST))]),
                           critical=False)
            .sign(key, hashes.SHA256()))
    pem, private = directory / "local.crt", directory / "local.key"
    pem.write_bytes(cert.public_bytes(ser.Encoding.PEM))
    private.write_bytes(key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))
    spki = key.public_key().public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)
    pin = base64.b64encode(hashlib.sha256(spki).digest()).decode()
    return pem, private, pin


def ports():
    with ExitStack() as stack:
        sockets = [stack.enter_context(socket.socket()) for _ in range(2)]
        for sock in sockets:
            sock.bind((HOST, 0))
        return [s.getsockname()[1] for s in sockets]


@asynccontextmanager
async def process(script, env, *args):
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-B", "-u", str(ROOT / "server" / script), "--env", "loopback.env",
        *map(str, args), env=env, cwd=env["TMP"], stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)
    try:
        yield proc
    finally:
        if proc.returncode is None:
            proc.terminate()
        await proc.wait()


@asynccontextmanager
async def landing(pem, private):
    async def destination(req):
        return web.Response(text="Z102 local landing", headers={"Cache-Control": "no-store"})

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(pem, private)
    app = web.Application()
    app.router.add_get("/destination", destination)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, HOST, 0, ssl_context=ctx).start()
        yield f"https://{HOST}:{runner.addresses[0][1]}/destination"
    finally:
        await runner.cleanup()


@asynccontextmanager
async def browser_page(origin, target, pin, tmp):
    disallowed = []
    async def restrict(route):
        if route.request.url in {origin + "/go", target}:
            await route.continue_()
        else:
            disallowed.append(True)
            await route.abort()

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, env=tmp, args=[
            "--no-proxy-server", "--disable-background-networking", "--disable-component-update",
            "--disable-sync", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            "--ignore-certificate-errors-spki-list=" + pin])
        try:
            ctx = await browser.new_context(service_workers="block")
            await ctx.route("**/*", restrict)
            page = await ctx.new_page()
            page.set_default_timeout(4500)
            yield page
            check(not disallowed, "Unexpected browser network request")
        finally:
            await browser.close()


async def scan(page, origin, target):
    methods = []
    def observe(request):
        if request.url == origin + "/go":
            methods.append(request.method)

    page.on("request", observe)
    started = time.monotonic()
    try:
        await page.goto(origin + "/go", wait_until="commit")
        await page.wait_for_url(target, wait_until="domcontentloaded")
        check(await page.locator("body").inner_text() == "Z102 local landing", "Wrong destination")
        check(methods == ["GET", "POST"], "Expected exactly one QR POST")
        return round((time.monotonic() - started) * 1000)
    finally:
        page.remove_listener("request", observe)


async def exercise(directory, target, tls, public, meta, image):
    pem, private, pin = tls
    port, admin = ports()
    origin = f"https://{HOST}:{port}"
    env = {k: v for k, v in os.environ.items() if k in {
        "PATH", "SystemRoot", "SYSTEMROOT", "WINDIR", "USERPROFILE", "APPDATA",
        "LOCALAPPDATA", "HOME", "LANG", "PLAYWRIGHT_BROWSERS_PATH"}}
    env.update(TMP=str(directory), TEMP=str(directory), TMPDIR=str(directory), PYTHONUTF8="1")
    device = secrets.token_hex(32)
    cfg = dict(env, PUBLIC_ORIGIN=origin, SBER_URL=target, DEVICE_TOKEN=device,
               CAMERA_TOKEN=secrets.token_hex(32),
               ADMIN_TOKEN=secrets.token_hex(32), ADMIN_PORT=str(admin), PORT=str(port),
               COOLDOWN_MS="2000", TLS_CERT_FILE=str(pem), TLS_KEY_FILE=str(private),
               OTA_PUBLIC_KEY=str(PUBLIC))
    operator = dict(env, ADMIN_PORT=cfg["ADMIN_PORT"], ADMIN_TOKEN=cfg["ADMIN_TOKEN"])
    trust = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    trust.load_verify_locations(cafile=str(pem))

    async def cli(*args, error=None):
        async with process("cli.py", operator, *args) as proc:
            stdout, _ = await asyncio.wait_for(proc.communicate(), 40)
            check(proc.returncode == (1 if error else 0), "Unexpected CLI exit code")
            reply = json.loads(stdout)
            check(reply.get("error") == error, "Unexpected CLI response")
            return reply

    state = dict(scene=1, dimmer=120, zoom=40, focus=30, build=3, pending=False)
    ids = set()

    async def hello(ws, op="hello"):
        await ws.send_json(dict(state, op=op))
        check((await ws.receive_json(timeout=4))["op"] == "welcome", "WSS welcome missing")

    async def command(ws, op):
        msg = await ws.receive_json(timeout=6)
        check(msg["op"] == op and msg["id"] not in ids, "Duplicate or unexpected command")
        check(msg["expires"] > time.time() * 1000, "Expired command")
        ids.add(msg["id"])
        return msg

    async def ack(ws, msg):
        await ws.send_json(dict(state, op="ack", id=msg["id"], ok=True))

    async def mode(ws, name):
        pending = asyncio.create_task(cli("mode", "--source", name, "--cooldown", 1000))
        msg = await command(ws, "mode")
        check(msg["mode"] == name and msg["cooldown"] == 1000, "Incorrect mode sent to device")
        state.update(mode=name, cooldown=1000)
        await ack(ws, msg)
        reply = await pending
        check(reply["mode"] == name and reply["cooldown"] == 1000, "Incorrect mode ACK")

    async def camera(event_id=None, error=None):
        headers = {"Authorization": "Bearer " + cfg["CAMERA_TOKEN"]}
        data = {"source": "camera", "id": event_id or secrets.token_hex(8),
                "time": time.time_ns() // 1_000_000}
        async with http.post(origin + "/event", headers=headers, ssl=trust, json=data,
                             allow_redirects=False) as response:
            result = await response.json()
            check(result["ok"] == (error is None) and result.get("error") == error
                  and (response.status == 200) == (error is None), "Unexpected camera response")

    async def advance(ws, source):
        msg = await command(ws, "trigger")
        check(msg["source"] == source and "scene" not in msg, "Expected a source-only trigger")
        check(msg["expires"] - time.time() * 1000 <= 2000, "Trigger TTL exceeded")
        state.update(scene=state["scene"] % 4 + 1, triggers=state["triggers"] + 1, last=source)
        await ack(ws, msg)

    async def receive_image(ws, interrupt=False):
        msg = await command(ws, "ota")
        check(all(msg[k] == v for k, v in meta.items()), "OTA manifest changed")
        data = bytearray()
        parts = 0
        while len(data) < len(image):
            await ws.send_json({"op": "progress", "id": msg["id"], "offset": len(data)})
            block = await ws.receive_bytes(timeout=6)
            check(int.from_bytes(block[:4], "big") == len(data), "Unexpected binary offset")
            check(block[4:] == image[len(data):len(data)+8192], "Invalid binary fragment")
            data.extend(block[4:])
            parts += 1
            if interrupt:
                await ws.close()
                return
        verify(public, meta, data)
        check(parts > 1, "Expected multi-frame OTA")
        REPORT.update(ota_bytes=len(data), ota_frames=parts, sha256=meta["sha256"])
        await ack(ws, msg)

    async with process("server.py", cfg) as server, ClientSession(trust_env=False) as http:
        line = await asyncio.wait_for(server.stdout.readline(), 10)
        check(f"{HOST}:{port} (TLS=True), admin {HOST}:{admin}".encode() in line,
              "Could not start TLS server")
        def connect():
            return http.ws_connect(f"wss://{HOST}:{port}/device", ssl=trust, compress=0,
                                   headers={"Authorization": "Bearer " + device})

        async with browser_page(origin, target, pin, env) as page:
            await scan(page, origin, target)
            check(not (await cli("status"))["online"], "Expected offline state")
            REPORT["checks"].append("offline_browser_redirect")
            async with connect() as ws:
                await hello(ws)
                pending = asyncio.create_task(cli("ota", MANIFEST, IMAGE, error="disconnected"))
                await receive_image(ws, interrupt=True)
                await pending
                REPORT["checks"].append("interrupted_ota")

            async with connect() as ws:
                await hello(ws)
                await cli("mode", "--source", "camera", "--cooldown", 3000, error="unsupported")
                await camera(error="unsupported")
                REPORT["checks"].append("v3_rejects_v7_commands")
                pending = asyncio.create_task(scan(page, origin, target))
                msg = await command(ws, "set")
                check(msg["scene"] == 2, "Incorrect initial scene")
                state.update(scene=2)
                await ack(ws, msg)
                REPORT["redirect_ms"] = await pending
                await scan(page, origin, target)
                status = await cli("status")
                check(status["scans"] == status["applied"] == 1 and status["device"]["scene"] == 2,
                      "QR applied more than once")
                REPORT["checks"].append("browser_qr_and_cooldown")

                fields = dict(scene=4, dimmer=137, zoom=63, focus=87)
                args = [v for k, value in fields.items() for v in ("--" + k, value)]
                pending = asyncio.create_task(cli("set", *args))
                msg = await command(ws, "set")
                check(all(msg[k] == v for k, v in fields.items()), "CLI set mismatch")
                state.update(fields)
                await ack(ws, msg)
                check((await pending)["ok"], "SET failed")
                REPORT["checks"].append("cli_set")

                await asyncio.sleep(2.05)
                pending = asyncio.create_task(scan(page, origin, target))
                msg = await command(ws, "set")
                check(msg["scene"] == 1, "QR wrap failed")
                REPORT["no_ack_redirect_ms"] = await pending
                check(1000 <= REPORT["no_ack_redirect_ms"] < 1950, "Page did not redirect on time")
                await asyncio.sleep(1.05)
                await ack(ws, msg)  # Deliberately late. No scene change should be recorded.
                status = await cli("status")
                check(status["awaiting_refresh"] and status["applied"] == 1 and
                      status["device"]["scene"] == 4, "Late ACK was accepted")
                await hello(ws, "status")
                REPORT["checks"].append("browser_timeout_and_late_ack")

                signature = bytearray.fromhex(meta["signature"])
                signature[-1] ^= 1
                bad = directory / "bad.json"
                bad.write_text(json.dumps(dict(meta, signature=signature.hex())), encoding="utf-8")
                await cli("ota", bad, IMAGE, error="invalid_command_or_signature")
                REPORT["checks"].append("invalid_signature")
                pending = asyncio.create_task(cli("ota", MANIFEST, IMAGE))
                await receive_image(ws)
                check((await pending)["ok"], "OTA not acknowledged")
                REPORT["checks"].append("same_wss_signed_binary_ota")

            state.update(build=7, pending=True, mode="qr", cooldown=3000, last="none",
                         input=False, triggers=0)
            async with connect() as ws:
                await hello(ws)
                status = await cli("status")
                check(status["online"] and status["device"]["build"] == 7, "Missing build 7")
                check(status["device"]["pending"],"Expected trial state")
                await cli("set", "--scene", "2", error="awaiting_status")
                state.update(pending=False)
                await hello(ws,"status")
                REPORT["checks"].append("pending_blocks_operator_until_verified")
                await cli("ota", MANIFEST, IMAGE, error="build_not_newer")
                await mode(ws, "sensor")
                await scan(page, origin, target)
                await camera(error="wrong_mode")
                state.update(scene=1, triggers=1, last="sensor", input=True)
                await hello(ws, "status")
                status = await cli("status")
                check(status["device"]["input"] and status["device"]["last"] == "sensor"
                      and status["scans"] == 2, "Local sensor or blocked QR state mismatch")
                REPORT["checks"].append("v7_sensor_only_and_browser_redirect")

                await mode(ws, "camera")
                await scan(page, origin, target)
                await asyncio.sleep(1.05)
                event_id = secrets.token_hex(8)
                pending = asyncio.create_task(camera(event_id))
                await advance(ws, "camera")
                await pending
                await camera(event_id, error="duplicate")
                await camera(error="cooldown")
                REPORT["checks"].append("v7_camera_https_trigger_dedup_and_cooldown")

                await mode(ws, "all")
                await asyncio.sleep(1.05)
                pending = asyncio.create_task(scan(page, origin, target))
                await advance(ws, "qr")
                await pending
                await camera(error="cooldown")
                status = await cli("status")
                check(status["scans"] == 3 and status["applied"] == 2 and
                      status["device"]["triggers"] == 3 and status["device"]["scene"] == 3,
                      "Shared trigger status mismatch")
                await mode(ws, "qr")
                await camera(error="wrong_mode")
                REPORT["checks"].append("v7_all_qr_and_shared_cooldown")
                pending = asyncio.create_task(cli("reboot"))
                await ack(ws, await command(ws, "reboot"))
                check((await pending)["ok"], "Reboot not acknowledged")
                REPORT["checks"].append("reconnect_build_check_and_reboot")


async def main():
    public = ser.load_pem_public_key(PUBLIC.read_bytes())
    meta = json.loads(MANIFEST.read_text(encoding="utf-8-sig"))
    image = IMAGE.read_bytes()
    check(image[:1] == b"\xe9", "Expected an ESP32 application image")
    verify(public, meta, image)
    with tempfile.TemporaryDirectory(dir=ROOT / "tests", prefix="local-") as name:
        directory = Path(name)
        tls = ephemeral_tls(directory)
        async with landing(*tls[:2]) as target:
            await asyncio.wait_for(exercise(directory, target, tls, public, meta, image), 100)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        # Never include subprocess logs, headers, keys or tokens in the report.
        REPORT.update(ok=False, error=type(exc).__name__)
        if isinstance(exc, AssertionError):
            REPORT["reason"] = str(exc)
    else:
        REPORT["ok"] = True
    print(json.dumps(REPORT, indent=2))
    sys.exit(0 if REPORT["ok"] else 1)
