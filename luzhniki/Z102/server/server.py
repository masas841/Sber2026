"""QR landing and isolated loopback operator API for one Z102."""
import argparse
import asyncio
from collections import OrderedDict
import html
import ipaddress
from pathlib import Path
import re
import secrets
import signal
import ssl
import time

from aiohttp import web

from config import Config
from control import Controller, Failure, MAX_IMAGE, check_image, decode, now_ms, valid_fields, valid_mode


HOST = "127.0.0.1"
PAGE = (Path(__file__).parent / "go.html").read_text(encoding="utf-8")
PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
           "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY"}


def authorize(request, token):
    auth = request.headers.getall("Authorization", [])
    if (len(auth) != 1 or not secrets.compare_digest(auth[0].encode(), ("Bearer " + token).encode())
            or request.query_string or "Origin" in request.headers):
        raise web.HTTPUnauthorized()


def source(request, direct_tls):
    # Proxy MUST overwrite X-Real-IP, not append a value sent by the client.
    raw = request.remote if direct_tls else request.headers.get("X-Real-IP", request.remote)
    try:
        addr = ipaddress.ip_address(raw)
        return str(addr if addr.version == 4 else ipaddress.ip_network((addr, 64), strict=False))
    except ValueError:
        return "unknown"


class Gate:
    def __init__(self):
        self.nonces = OrderedDict()
        self.counters = OrderedDict()
        self.camera_ids = OrderedDict()

    def allow(self, action, ip, limit):
        key = action, ip
        now = time.monotonic()
        start, count = self.counters.get(key, (now, 0))
        if now >= start + 60:
            start, count = now, 0
        if count >= limit:
            return False
        self.counters[key] = start, count + 1
        if len(self.counters) > 4096:
            self.counters.popitem(last=False)
        return True

    def issue(self, ip):
        nonce = secrets.token_urlsafe(24)
        self.nonces[nonce] = time.monotonic() + 60, ip
        if len(self.nonces) > 2048:
            self.nonces.popitem(last=False)
        return nonce

    def consume(self, nonce, ip):
        exp, bound = self.nonces.pop(nonce, (0, None))
        return exp > time.monotonic() and ip == bound

    def new_camera_event(self, event_id):
        # A separate authenticated rate limit bounds this cache to two windows.
        now = time.monotonic()
        while self.camera_ids and next(iter(self.camera_ids.values())) <= now:
            self.camera_ids.popitem(last=False)
        if event_id in self.camera_ids:
            return False
        self.camera_ids[event_id] = now + 60
        return True


def public_app(ctrl):
    cfg = ctrl.cfg
    gate = Gate()
    event_gate = Gate()

    async def landing(req):
        ip = source(req, cfg.cert)
        if (req.method != "GET" or "prefetch" in (req.headers.get("Sec-Purpose", "") +
                req.headers.get("Purpose", "")).lower() or not gate.allow("get", ip, 60)):
            return web.Response(status=303, headers={**PRIVATE, "Location": cfg.sber})
        tag = secrets.token_urlsafe(16)
        body = (PAGE.replace("@TAG@", tag).replace("@NONCE@", gate.issue(ip))
                .replace("@SBER@", html.escape(cfg.sber, quote=True)))
        policy = (f"default-src 'none'; script-src 'nonce-{tag}'; style-src 'nonce-{tag}'; "
                  "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        return web.Response(text=body, content_type="text/html",
                            headers={**PRIVATE, "Content-Security-Policy": policy})

    async def trigger(req):
        ip = source(req, cfg.cert)
        if (req.headers.get("Origin") != cfg.origin
                or req.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
                or req.content_type != "text/plain" or req.content_length != 32
                or "Content-Encoding" in req.headers):
            raise web.HTTPForbidden()
        if not gate.allow("post", ip, 30):
            raise web.HTTPTooManyRequests()
        try:
            nonce = (await asyncio.wait_for(req.read(), timeout=2)).decode("ascii")
        except (UnicodeError, asyncio.TimeoutError):
            raise web.HTTPBadRequest()
        if not gate.consume(nonce, ip):
            raise web.HTTPForbidden()
        try:
            await ctrl.command("trigger", {"source": "qr"})
        except Failure:
            pass  # The visitor never learns device state, including offline or busy.
        return web.Response(status=204, headers=PRIVATE)

    async def camera(req):
        authorize(req, cfg.camera_token)

        def reject(reason, status):
            return web.json_response({"ok": False, "error": reason}, status=status, headers=PRIVATE)

        if not event_gate.allow("event", "camera", 120):
            return reject("rate_limited", 429)
        if (req.content_type != "application/json" or "Content-Encoding" in req.headers
                or not 1 <= (req.content_length or 0) <= 256):
            return reject("invalid_event", 400)
        try:
            payload = decode(await asyncio.wait_for(req.read(), timeout=2))
        except (ValueError, RecursionError, asyncio.TimeoutError):
            return reject("invalid_event", 400)
        if (set(payload) != {"source", "id", "time"} or payload["source"] != "camera"
                or type(payload["id"]) is not str or not re.fullmatch("[0-9a-f]{16}", payload["id"])
                or type(payload["time"]) is not int):
            return reject("invalid_event", 400)
        if abs(now_ms() - payload["time"]) > 5000:
            return reject("stale_event", 400)
        if not event_gate.new_camera_event(payload["id"]):
            return reject("duplicate", 409)
        try:
            reply = await ctrl.command("trigger", {"source": "camera"})
        except Failure as exc:
            return reject(exc.reason, exc.status)
        if not reply["ok"]:
            reason = reply.get("reason")
            if reason not in ("cooldown", "wrong_mode", "unsupported", "busy"):
                reason = "rejected"
            return reject(reason, 429 if reason == "cooldown" else 409)
        return web.json_response({"ok": True}, headers=PRIVATE)

    async def device(req):
        authorize(req, cfg.device_token)
        return await ctrl.socket(req)

    async def stop(app):
        if ctrl.ws is not None:
            await ctrl.ws.close(code=1001)

    app = web.Application(client_max_size=MAX_IMAGE+1 if cfg.console_token else 1024)
    if cfg.console_token:
        from remote_ui import install
        install(app, ctrl, Gate(), source)
    app.router.add_get("/go", landing)
    app.router.add_post("/go", trigger)
    if cfg.camera_token:
        app.router.add_post("/event", camera)
    app.router.add_get("/device", device, allow_head=False)
    app.on_shutdown.append(stop)
    return app


def admin_app(ctrl):
    async def admin(req):
        if (req.remote != HOST or "Forwarded" in req.headers
                or any(k.lower().startswith("x-forwarded-") for k in req.headers)):
            raise web.HTTPForbidden()
        authorize(req, ctrl.cfg.admin_token)
        op = req.path.rsplit("/", 1)[-1]
        if op == "status":
            return web.json_response(ctrl.report(), headers=PRIVATE)
        if "Content-Encoding" in req.headers:
            raise web.HTTPBadRequest()
        if ctrl.busy:
            return web.json_response({"error": "busy"}, status=409)
        try:
            if op == "ota":
                if req.content_type != "application/octet-stream":
                    raise ValueError()
                manifest = decode(req.headers.get("X-Manifest", ""))
                image = await asyncio.wait_for(req.read(), 20)
                check_image(ctrl.cfg.public_key, manifest, image)
                reply = await ctrl.command(op, manifest, image)
            else:
                if req.content_type != "application/json" or not 1 <= (req.content_length or 0) <= 1000:
                    raise ValueError()
                fields = decode(await asyncio.wait_for(req.read(), 5))
                if ((op == "set" and not valid_fields(fields)) or (op == "mode" and not valid_mode(fields))
                        or (op == "reboot" and fields)):
                    raise ValueError()
                reply = await ctrl.command(op, fields)
        except (ValueError, RecursionError, asyncio.TimeoutError):
            return web.json_response({"error": "invalid_command_or_signature"}, status=400)
        except Failure as exc:
            return web.json_response({"error": exc.reason}, status=exc.status)
        return web.json_response(reply, status=200 if reply["ok"] else 409, headers=PRIVATE)

    app = web.Application(client_max_size=MAX_IMAGE + 1)
    app.router.add_get("/admin/status", admin, allow_head=False)
    for op in ("set", "mode", "input", "reboot", "ota"):
        app.router.add_post("/admin/" + op, admin)
    return app


def tls_context(cfg):
    if not cfg.cert:
        return None
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cfg.cert, cfg.key)
    return ctx


def bind_address(value, cfg):
    if value == HOST:
        return value
    addr=ipaddress.IPv4Address(value)
    if not cfg.cert or not cfg.key or not any(addr in ipaddress.ip_network(net) for net in
            ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
        raise ValueError("LAN доступен только на конкретном частном IPv4 с настроенным TLS")
    return str(addr)


async def run(cfg, public_host=HOST):
    public_host=bind_address(public_host, cfg)
    ctrl = Controller(cfg)
    runners = []
    stop = asyncio.Event()
    try:
        for app, port, tls in [(admin_app(ctrl), cfg.admin_port, None),
                               (public_app(ctrl), cfg.port, tls_context(cfg))]:
            runner = web.AppRunner(app, access_log=None, shutdown_timeout=4, auto_decompress=False)
            await runner.setup()
            runners.append(runner)
            await web.TCPSite(runner, public_host if port==cfg.port else HOST, port, ssl_context=tls).start()
        print(f"QR/Z102 {public_host}:{cfg.port} (TLS={bool(cfg.cert)}), admin {HOST}:{cfg.admin_port}", flush=True)
        try:
            asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
        except NotImplementedError:
            pass
        await stop.wait()
    finally:
        for runner in reversed(runners):
            await runner.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--env", type=Path, default=Path(".env"))
    parser.add_argument("--lan-ip",default=HOST,help="Private LAN IPv4 for /go, /device and optional /event with TLS")
    args=parser.parse_args()
    try:
        asyncio.run(run(Config.load(args.env),args.lan_ip))
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
