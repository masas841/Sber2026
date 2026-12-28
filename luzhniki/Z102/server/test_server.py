"""Loopback integration tests. No physical device, public website or production key is used."""
import asyncio
import contextlib
import datetime as dt
import hashlib
import io
import ipaddress
import json
from pathlib import Path
import re
import secrets
import ssl
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from aiohttp import ClientSession, WSServerHandshakeError
from aiohttp.test_utils import TestClient, TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

import cli
from config import Config
from control import Controller, MAX_IMAGE, now_ms
from server import admin_app, public_app, tls_context, bind_address


DEFAULT = dict(scene=4, dimmer=180, zoom=128, focus=128)
INPUT = dict(mode="qr", cooldown=3000, triggers=0, last="none", input=False)
ORIGIN = "https://127.0.0.1:18764"


def event(**values):
    return {"source": "camera", "id": secrets.token_hex(8), "time": now_ms(), **values}


def tls_pair(folder):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=1))
            .not_valid_after(now + dt.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                           critical=False)
            .sign(key, hashes.SHA256()))
    (folder / "test.key").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (folder / "test.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))


class SimulatedZ102:
    def __init__(self, socket):
        self.socket = socket
        self.values = DEFAULT.copy()

    async def report(self, op="hello", build=1, pending=False):
        if build >= 4 and "mode" not in self.values:
            self.values.update(INPUT)
        await self.socket.send_json(dict(op=op, build=build, pending=pending, uptime=20,
                                         frames=502, heap=100000, ip="127.0.0.1", **self.values))
        welcome = await self.read()
        if welcome["op"] != "welcome" or abs(now_ms() - welcome["time"]) > 3000:
            raise AssertionError("invalid welcome")

    async def read(self):
        message = await self.socket.receive_str(timeout=3)
        if len(message.encode()) > 1000:
            raise AssertionError("oversized message")
        return json.loads(message)

    async def ack(self, cmd, ok=True, reason=None):
        if ok and cmd["op"] in ("set", "mode"):
            self.values.update({k: cmd[k] for k in self.values if k in cmd})
        if ok and cmd["op"] == "trigger":
            self.values.update(scene=self.values["scene"] % 4 + 1, last=cmd["source"],
                               triggers=self.values["triggers"] + 1)
        await self.socket.send_json(dict(op="ack", id=cmd["id"], ok=ok,
                                         reason=reason or ("applied" if ok else "rejected"),
                                         **self.values))

    async def progress(self, cmd, offset):
        await self.socket.send_json(dict(op="progress", id=cmd["id"], offset=offset))


class TestServerProtocol(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = folder = Path(temporary.name)
        self.signer = ec.generate_private_key(ec.SECP256R1())
        (folder / "public.pem").write_bytes(self.signer.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        self.env = folder / ".env"
        self.env.write_text(f"DEVICE_TOKEN={secrets.token_hex(32)}\nADMIN_TOKEN={secrets.token_hex(32)}\n"
                            f"CAMERA_TOKEN={secrets.token_hex(32)}\n"
                            "OTA_PUBLIC_KEY=public.pem\nPUBLIC_ORIGIN=" + ORIGIN +
                            "\nSBER_URL=https://sber.example/path?tag=1&fixed=2\n", encoding="utf-8")
        env = patch.dict("os.environ", {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.cfg = Config.load(self.env)
        self.ctrl = Controller(self.cfg)
        self.public = TestClient(TestServer(public_app(self.ctrl)))
        self.admin = TestClient(TestServer(admin_app(self.ctrl)))
        for client in (self.public, self.admin):
            await client.start_server()
            self.addAsyncCleanup(client.close)
        self.a = {"Authorization": "Bearer " + self.cfg.admin_token}
        self.d = {"Authorization": "Bearer " + self.cfg.device_token}
        self.c = {"Authorization": "Bearer " + self.cfg.camera_token}

    async def connect(self, **kwargs):
        self.sim = SimulatedZ102(await self.public.ws_connect("/device", headers=self.d))
        await self.sim.report(**kwargs)

    async def landing(self, suffix=""):
        page = await self.public.get("/go" + suffix)
        self.assertEqual(page.headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", page.headers["Content-Security-Policy"])
        html = await page.text()
        self.assertIn("https://sber.example/path?tag=1&amp;fixed=2", html)
        self.assertNotIn("evil.example", html)
        self.assertIn("document.visibilityState", html)
        self.assertIn("setTimeout(go, 1200)", html)
        return re.search(r'body:"([-\w]{32})"', html)[1]

    async def scan(self, nonce, origin=ORIGIN):
        return await self.public.post("/go", data=nonce, headers={"Origin": origin})

    async def camera(self, payload=None):
        return await self.public.post("/event", headers=self.c, json=event() if payload is None else payload)

    async def mode(self, name, cooldown=3000):
        job = asyncio.create_task(self.admin_cli("mode", "--source", name, "--cooldown", str(cooldown)))
        msg = await self.sim.read()
        self.assertEqual((msg["op"], msg["mode"], msg["cooldown"]), ("mode", name, cooldown))
        await self.sim.ack(msg)
        code, reply = await job
        self.assertEqual((code, reply["mode"], reply["cooldown"]), (0, name, cooldown))

    async def admin_cli(self, *args):
        path = self.folder / "operator.env"
        path.write_text(f"ADMIN_PORT={self.admin.port}\nADMIN_TOKEN={self.cfg.admin_token}\n")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = await cli.execute(cli.get_args(["--env", str(path), *args]))
        return code, json.loads(output.getvalue())

    def sign(self, image, build=2):
        sha = hashlib.sha256(image).hexdigest()
        msg = f"OMZ102:1:{build}:{len(image)}:{sha}".encode()
        sig = self.signer.sign(msg, ec.ECDSA(hashes.SHA256())).hex()
        return dict(build=build, size=len(image), sha256=sha, signature=sig)

    async def test_offline_redirect_and_one_time_nonce(self):
        nonce = await self.landing("?return=https://evil.example")
        self.assertEqual((await self.scan(nonce, "https://evil.example")).status, 403)
        self.assertEqual((await self.scan(nonce)).status, 204)
        self.assertEqual((await self.scan(nonce)).status, 403)
        self.assertEqual((await self.admin_cli("set", "--scene", "2"))[1]["error"], "offline")
        head = await self.public.head("/go", allow_redirects=False)
        self.assertEqual(head.headers["Location"], self.cfg.sber)
        self.assertFalse(self.ctrl.online)
        self.assertEqual((await self.admin_cli("status"))[1]["device"], {})

    async def test_auth_and_isolation(self):
        self.assertEqual((await self.public.get("/admin/status", headers=self.a)).status, 404)
        self.assertEqual((await self.admin.get("/admin/status", headers=self.d)).status, 401)
        self.assertEqual((await self.admin.get("/admin/status",
                         headers={**self.a, "X-Forwarded-For": "127.0.0.1"})).status, 403)
        with self.assertRaises(WSServerHandshakeError):
            await self.public.ws_connect("/device", headers=self.a)
        with self.assertRaises(WSServerHandshakeError):
            await self.public.ws_connect("/device", headers={**self.d, "Origin": ORIGIN})
        await self.connect()
        with self.assertRaises(WSServerHandshakeError):
            await self.public.ws_connect("/device", headers=self.d)
        self.assertTrue((await self.admin_cli("status"))[1]["online"])

    async def test_previews_and_limits(self):
        await self.connect()
        preview = await self.public.get("/go", headers={"Purpose": "prefetch"}, allow_redirects=False)
        self.assertEqual(preview.status, 303)
        self.assertEqual(preview.headers["Location"], self.cfg.sber)
        for _ in range(30):
            self.assertEqual((await self.scan("0" * 32)).status, 403)
        self.assertEqual((await self.scan(await self.landing())).status, 429)
        self.assertEqual(self.ctrl.scans, 0)

    async def test_scan_wrap_cooldown_dedup(self):
        await self.connect()
        nonce = await self.landing()
        job = asyncio.create_task(self.scan(nonce))
        cmd = await self.sim.read()
        self.assertRegex(cmd["id"], "^[0-9a-f]{16}$")
        self.assertEqual(cmd["scene"], 1)
        self.assertTrue(0 < cmd["expires"] - now_ms() <= 2000)
        self.assertEqual((await self.scan(nonce)).status, 403)
        self.assertEqual((await self.scan(await self.landing())).status, 204)
        self.assertEqual((await self.admin_cli("reboot"))[1]["error"], "busy")
        await self.sim.ack({**cmd, "id": secrets.token_hex(8)})
        await self.sim.ack(cmd)
        self.assertEqual((await job).status, 204)
        self.assertEqual((await self.scan(await self.landing())).status, 204)
        self.assertEqual((self.ctrl.scans, self.ctrl.applied), (1, 1))
        self.ctrl.triggered_at = None
        job = asyncio.create_task(self.scan(await self.landing()))
        cmd = await self.sim.read()
        self.assertEqual(cmd["scene"], 2)
        await self.sim.ack(cmd)
        await job

    async def test_timeout_and_recovery(self):
        await self.connect()
        job = asyncio.create_task(self.scan(await self.landing()))
        await self.sim.read()
        self.assertEqual((await asyncio.wait_for(job, 4)).status, 204)
        self.assertTrue(self.ctrl.blocked)
        await self.sim.report("status")
        self.assertFalse(self.ctrl.blocked)
        job = asyncio.create_task(self.admin_cli("reboot"))
        self.assertEqual((await self.sim.read())["op"], "reboot")
        await self.sim.socket.close()
        self.assertEqual((await job)[1]["error"], "disconnected")

    async def test_optional_camera_token(self):
        stripped = re.sub(r"CAMERA_TOKEN=.*\n", "", self.env.read_text())
        self.env.write_text(stripped)
        plain = Config.load(self.env)
        self.assertIsNone(plain.camera_token)
        async with TestClient(TestServer(public_app(Controller(plain)))) as client:
            self.assertEqual((await client.post("/event", headers=self.c, json=event())).status, 404)
        for invalid in ("", "b" * 63, "g" * 64, "A" * 64, plain.device_token, plain.admin_token.lower()):
            self.env.write_text(stripped + f"CAMERA_TOKEN={invalid}\n")
            with self.assertRaises(ValueError):
                Config.load(self.env)

    async def test_event_auth_shape_clock_and_limit(self):
        for headers in ({}, self.a, self.d, {**self.c, "Origin": ORIGIN}):
            self.assertEqual((await self.public.post("/event", headers=headers, json=event())).status, 401)
        self.assertEqual((await self.admin.get("/admin/status", headers=self.c)).status, 401)
        with self.assertRaises(WSServerHandshakeError):
            await self.public.ws_connect("/device", headers=self.c)
        for payload in (event(id=10), event(id="C"*16), event(id="a"*15), event(extra=1),
                        event(source="qr"), event(time=True), {}, []):
            self.assertEqual((await self.camera(payload)).status, 400)
        for shift in (-7000, 7000):
            reply = await self.camera(event(time=now_ms()+shift))
            self.assertEqual((await reply.json())["error"], "stale_event")
        for data in ("{}" + " " * 255, '{"source":"camera","source":"camera"}'):
            r = await self.public.post("/event", data=data, headers={**self.c, "Content-Type":"application/json"})
            self.assertEqual(r.status, 400)
        for _ in range(120):
            r = await self.camera()
            if r.status == 429:
                break
            self.assertEqual(r.status, 503)
        self.assertEqual((await r.json())["error"], "rate_limited")

    async def test_build3_uses_only_absolute_qr_scene(self):
        await self.connect(build=3)
        self.assertEqual((await self.admin_cli("mode", "--source", "camera", "--cooldown", "2000"))[1],
                         {"error":"unsupported"})
        self.assertEqual((await (await self.camera()).json())["error"], "unsupported")
        qr = asyncio.create_task(self.scan(await self.landing()))
        cmd = await self.sim.read()
        self.assertEqual((cmd["op"], cmd["scene"]), ("set", 1))
        await self.sim.ack(cmd)
        self.assertEqual((await qr).status, 204)

    async def test_v4_mode_guards_and_local_sensor(self):
        await self.connect(build=4)
        for invalid in ({"mode": "bad", "cooldown": 1000}, {"mode": "qr"}, {"cooldown": 1500},
                        {"mode": "all", "cooldown": True}, {"mode": "camera", "cooldown": 999},
                        {"mode": "qr", "cooldown": 60001}, {"mode":"qr", "cooldown":1500, "op":"set"}):
            reply = await self.admin.post("/admin/mode", headers=self.a, json=invalid)
            self.assertEqual(reply.status, 400)
        for source in ("sensor", "camera"):
            await self.mode(source, 60000)
            self.assertEqual((await self.scan(await self.landing())).status, 204)
            self.assertEqual(self.ctrl.scans, 0)
            if source == "sensor":
                self.assertEqual((await (await self.camera()).json())["error"], "wrong_mode")
                self.sim.values.update(triggers=1, last="sensor", input=True, scene=1)
                await self.sim.report("status", build=4)
                self.assertTrue(self.ctrl.state["input"])
                self.assertEqual(self.ctrl.state["last"], "sensor")
        self.assertEqual((await self.camera()).status, 429)
        self.assertEqual(self.ctrl.state["scene"], 1)

    async def test_v4_trigger_ack_dedup_and_shared_pause(self):
        await self.connect(build=4)
        self.assertEqual((await (await self.camera()).json())["error"], "wrong_mode")
        await self.mode("all", 1000)
        payload = event()
        job = asyncio.create_task(self.camera(payload))
        cmd = await self.sim.read()
        self.assertEqual((cmd["op"], cmd["source"]), ("trigger", "camera"))
        self.assertNotIn("scene", cmd)
        self.assertTrue(0 < cmd["expires"] - now_ms() <= 2000)
        self.assertEqual((await (await self.camera(payload)).json())["error"], "duplicate")
        self.assertEqual((await (await self.camera()).json())["error"], "busy")
        await self.sim.ack(cmd)
        self.assertEqual(await (await job).json(), {"ok": True})
        self.assertEqual((await (await self.camera(payload)).json())["error"], "duplicate")
        self.assertEqual((await (await self.camera()).json())["error"], "cooldown")
        self.assertEqual((await self.scan(await self.landing())).status, 204)
        self.assertEqual(self.ctrl.scans, 0)
        self.ctrl.triggered_at -= 1
        qr = asyncio.create_task(self.scan(await self.landing()))
        cmd = await self.sim.read()
        self.assertEqual((cmd["op"], cmd["source"]), ("trigger", "qr"))
        self.assertNotIn("scene", cmd)
        await self.sim.ack(cmd)
        self.assertEqual((await qr).status, 204)
        self.assertEqual((self.ctrl.scans, self.ctrl.applied), (1, 1))
        self.assertEqual((self.ctrl.state["scene"], self.ctrl.state["triggers"], self.ctrl.state["last"]),
                         (2, 2, "qr"))

    async def test_v4_failed_ack_and_incomplete_state(self):
        await self.connect(build=4)
        await self.mode("camera")
        for reason, code in (("cooldown", 429), ("wrong_mode", 409), ("unsupported", 409)):
            job = asyncio.create_task(self.camera())
            await self.sim.ack(await self.sim.read(), False, reason)
            reply = await job
            self.assertEqual((reply.status, (await reply.json())["error"]), (code, reason))
            self.assertEqual(self.ctrl.state["triggers"], 0)
        job = asyncio.create_task(self.admin_cli("set", "--scene", "2"))
        cmd = await self.sim.read()
        await self.sim.socket.send_json(dict(op="ack", id=cmd["id"], ok=True, **DEFAULT))
        self.assertEqual((await job)[1]["error"], "missing_state")
        self.assertTrue(self.ctrl.blocked)
        await self.sim.report("status", build=4)
        self.assertFalse(self.ctrl.blocked)

    async def test_v4_invalid_status_rejected(self):
        for bad in (dict(mode="other"), dict(input=1), dict(last=["qr"]), dict(triggers=-1),
                    dict(cooldown=60001), dict(triggers=True)):
            ws = await self.public.ws_connect("/device", headers=self.d)
            await ws.send_json(dict(op="hello", build=4, pending=False, **DEFAULT, **{**INPUT, **bad}))
            await ws.receive(timeout=2)
            self.assertEqual(ws.close_code, 1008)
            self.assertFalse(self.ctrl.online)
            await ws.close()

    async def test_v4_ack_reflects_device_not_requested_values(self):
        await self.connect(build=4)
        change = asyncio.create_task(self.admin_cli("mode", "--source", "camera", "--cooldown", "5000"))
        msg = await self.sim.read()
        # A complete success response still has to acknowledge the requested change.
        await self.sim.socket.send_json(dict(op="ack", id=msg["id"], ok=True, **self.sim.values))
        self.assertEqual((await change)[1]["error"], "state_mismatch")
        self.assertEqual(self.ctrl.state["mode"], "qr")
        await self.mode("all")
        job = asyncio.create_task(self.camera())
        msg = await self.sim.read()
        self.sim.values.update(last="sensor", triggers=1, scene=1)
        await self.sim.socket.send_json(dict(op="ack", id=msg["id"], ok=True, **self.sim.values))
        self.assertEqual((await (await job).json())["error"], "state_mismatch")
        self.assertEqual(self.ctrl.state["last"], "sensor")
        self.assertEqual((await (await self.camera()).json())["error"], "cooldown")

    async def test_v4_sensor_wins_race_against_camera(self):
        await self.connect(build=4)
        await self.mode("all")
        job = asyncio.create_task(self.camera())
        msg = await self.sim.read()
        self.sim.values.update(input=True, last="sensor", triggers=1, scene=1)
        await self.sim.ack(msg, False, "cooldown")
        self.assertEqual((await job).status, 429)
        self.assertEqual((self.ctrl.state["scene"], self.ctrl.state["last"]), (1, "sensor"))
        self.assertEqual((await self.scan(await self.landing())).status, 204)
        self.assertEqual(self.ctrl.scans, 0)

    async def test_operator_set_reboot_and_validation(self):
        await self.connect()
        for fields in ({"scene": 5}, {"dimmer": True}, {"zoom": -1}, {"focus": 256}, {"op": "ota"}, {}):
            res = await self.admin.post("/admin/set", headers=self.a, json=fields)
            self.assertEqual(res.status, 400)
        job = asyncio.create_task(self.admin_cli("set", "--scene", "3", "--dimmer", "0",
                                                 "--zoom", "4", "--focus", "255"))
        cmd = await self.sim.read()
        self.assertEqual((cmd["scene"], cmd["zoom"], cmd["focus"], cmd["dimmer"]), (3, 4, 255, 0))
        self.assertTrue(0 < cmd["expires"] - now_ms() <= 5000)
        await self.sim.ack(cmd)
        self.assertEqual((await job)[0], 0)
        self.assertEqual((await self.admin_cli("status"))[1]["device"]["scene"], 3)
        job = asyncio.create_task(self.admin_cli("reboot"))
        cmd = await self.sim.read()
        await self.sim.ack(cmd)
        self.assertEqual((await job)[0], 0)
        await self.sim.report("status")
        self.assertTrue(self.ctrl.blocked)

    async def test_ota_flow_and_reconnect(self):
        await self.connect()
        image = secrets.token_bytes(1024 * 1024 + 617)
        manifest = self.sign(image)
        (self.folder / "firmware.bin").write_bytes(image)
        (self.folder / "manifest.json").write_text(json.dumps(manifest))
        job = asyncio.create_task(self.admin_cli("ota", str(self.folder / "manifest.json"),
                                                str(self.folder / "firmware.bin")))
        cmd = await self.sim.read()
        self.assertEqual(cmd["op"], "ota")
        self.assertTrue(0 < cmd["expires"] - now_ms() <= 15000)
        self.assertTrue(manifest.items() <= cmd.items())
        await self.sim.report("status")
        self.assertEqual((await self.admin_cli("status"))[1]["busy"], "ota")
        self.assertEqual((await self.admin_cli("set", "--scene", "3"))[1]["error"], "busy")
        self.assertEqual((await self.scan(await self.landing())).status, 204)
        for offset in range(0, len(image), 8192):
            await self.sim.progress(cmd, offset)
            chunk = await self.sim.socket.receive_bytes(timeout=3)
            self.assertEqual(chunk, struct.pack(">I", offset) + image[offset:offset + 8192])
        await self.sim.ack(cmd)
        self.assertEqual((await job)[0], 0)
        await self.sim.socket.close()
        await self.connect(build=2, pending=True)
        self.assertEqual((await self.admin_cli("reboot"))[1]["error"], "awaiting_status")
        await self.sim.report("status", build=2)
        self.assertFalse((await self.admin_cli("status"))[1]["device"]["pending"])

    async def test_ota_full_partition(self):
        self.assertEqual(MAX_IMAGE, 1966080)
        await self.connect()
        image = secrets.token_bytes(MAX_IMAGE)
        job = asyncio.create_task(self.admin.post("/admin/ota", data=io.BytesIO(image), headers={
            **self.a, "X-Manifest": json.dumps(self.sign(image))}))
        cmd = await self.sim.read()
        for offset in range(0, MAX_IMAGE, 8192):
            await self.sim.progress(cmd, offset)
            frame = await self.sim.socket.receive_bytes(timeout=3)
            self.assertEqual(frame, struct.pack(">I", offset) + image[offset:offset + 8192])
        await self.sim.ack(cmd)
        self.assertEqual((await job).status, 200)
        oversized = image + b"x"
        res = await self.admin.post("/admin/ota", data=io.BytesIO(oversized), headers={
            **self.a, "X-Manifest": json.dumps(self.sign(oversized))})
        self.assertIn(res.status, (400, 413))

    async def test_ota_invalid_or_stale(self):
        await self.connect()
        image = b"demo firmware"
        good = self.sign(image)
        for manifest, body, expected in [(good, image[::-1], 400), ({**good, "build": 3}, image, 400),
                ({**good, "extra": 0}, image, 400), (self.sign(image, 1), image, 409)]:
            res = await self.admin.post("/admin/ota", data=body, headers={
                **self.a, "X-Manifest": json.dumps(manifest)})
            self.assertEqual(res.status, expected)
        job = asyncio.create_task(self.admin.post("/admin/ota", data=image, headers={
            **self.a, "X-Manifest": json.dumps(good)}))
        cmd = await self.sim.read()
        await self.sim.progress(cmd, 3)
        await self.sim.socket.receive(timeout=3)
        self.assertEqual((await job).status, 502)

    async def test_lan_requires_tls_and_private_address(self):
        from dataclasses import replace
        self.assertEqual(bind_address("127.0.0.1",self.cfg),"127.0.0.1")
        with self.assertRaises(ValueError):
            bind_address("192.168.1.50",self.cfg)
        tls=replace(self.cfg,cert=Path("test.crt"),key=Path("test.key"))
        self.assertEqual(bind_address("192.168.1.50",tls),"192.168.1.50")
        for value in ("0.0.0.0","8.8.8.8","::","127.0.0.2"):
            with self.assertRaises(ValueError):
                bind_address(value,tls)

    async def test_direct_wss(self):
        tls_pair(self.folder)
        with self.env.open("a") as out:
            out.write("TLS_CERT_FILE=test.crt\nTLS_KEY_FILE=test.key\n")
        cfg = Config.load(self.env)
        tls = tls_context(cfg)
        server = TestServer(public_app(Controller(cfg)), scheme="https")
        await server.start_server(ssl=tls)
        self.addAsyncCleanup(server.close)
        trust = ssl.create_default_context(cafile=str(cfg.cert))
        async with ClientSession() as session:
            async with session.ws_connect(f"wss://127.0.0.1:{server.port}/device",
                                          ssl=trust, headers=self.d) as socket:
                await SimulatedZ102(socket).report()


if __name__ == "__main__":
    unittest.main()
