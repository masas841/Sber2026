"""Single-device protocol. Only the websocket handler reads the socket."""
import asyncio
import hashlib
import json
import re
import secrets
import struct
import time
from contextlib import suppress

from aiohttp import web, WSMsgType
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec


LIMITS = {"scene": (1, 4), "dimmer": (0, 255), "zoom": (0, 255), "focus": (0, 255)}
ANGLES = ("angle1","angle2","angle3","angle4")
COLORS = ("color1","color2","color3","color4")
SOURCES = ("qr", "sensor", "camera")
MODES = (*SOURCES, "all")
MAX_IMAGE = 0x1E0000  # one OTA partition, bytes


def now_ms():
    return time.time_ns() // 1_000_000


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def decode(raw):
    obj = json.loads(raw, object_pairs_hook=unique_object)
    if type(obj) is not dict:
        raise ValueError("expected object")
    return obj


def valid_fields(fields):
    return bool(fields) and all(type(v) is int and
        ((k in LIMITS and LIMITS[k][0]<=v<=LIMITS[k][1]) or
         (k in COLORS and 0<=v<=5) or (k in ANGLES and 0<=v<=360 and v%3==0)) for k,v in fields.items())


def valid_white(fields):
    if type(fields) is not dict:return False
    if fields.get("action")=="stop":return len(fields)==1
    return (set(fields)=={"action","dimmer","zoom","focus"}
            and fields["action"] in ("start","adjust")
            and all(type(fields[k]) is int and 0<=fields[k]<=255 for k in ("dimmer","zoom","focus"))
            and (fields["action"]=="adjust" or fields["dimmer"]>0))


def valid_mode(fields):
    return (set(fields) == {"mode", "cooldown"} and fields["mode"] in MODES
            and type(fields["cooldown"]) is int and 1000 <= fields["cooldown"] <= 60000)


def valid_zone(zone):
    return (type(zone) is dict and set(zone)=={"xmin","xmax","ymin","ymax"}
            and all(type(v) is int for v in zone.values())
            and -6000 <= zone["xmin"] <= zone["xmax"]-100 <= 5900
            and 0 <= zone["ymin"] <= zone["ymax"]-100 <= 5900)


def valid_input(settings):
    return (type(settings) is dict and set(settings)=={"kind","mode","cooldown","zone"}
            and settings["kind"] in ("contact","radar") and valid_zone(settings["zone"])
            and valid_mode({k:settings[k] for k in ("mode","cooldown")}))


def radar_snapshot(r):
    if (type(r) is not dict or r.get("kind") not in ("radar","contact")
            or not valid_zone(r.get("zone")) or r.get("link") not in ("none","uart","ble")
            or not isinstance(r.get("bleState"),str) or not re.fullmatch("[a-z_]{2,24}",r["bleState"])
            or type(r.get("targets")) is not list or len(r["targets"])>3):
        raise ValueError("invalid radar report")
    out={k:r[k] for k in ("zone","kind","link","bleState","targets")}
    for k in ("online","armed","occupied","bleEnabled","frames","gaps","switches","wireFrames","bleFrames","wireMs","bleMs","bleRSSI"):
        low,high=0,0xffffffff
        if k in ("online","armed","occupied","bleEnabled"): high=1
        if k in ("wireMs","bleMs"): low,high=-1,86400000
        if k=="bleRSSI": low,high=-128,127
        if type(r.get(k)) is not int or not low<=r[k]<=high:raise ValueError("invalid radar field")
        out[k]=r[k]
    slots=set()
    for point in r["targets"]:
        if (type(point) is not list or len(point)!=4 or any(type(v) is not int for v in point)
                or point[0] not in (1,2,3) or point[0] in slots or abs(point[1])>6000
                or not 0<=point[2]<=6000 or abs(point[3])>32767):
            raise ValueError("invalid target")
        slots.add(point[0])
    if not out["online"] and out["targets"]:raise ValueError("stale targets")
    return out


def snapshot(data, build):
    values = {k: data.get(k) for k in LIMITS}
    if not valid_fields(values):
        raise ValueError("invalid channels")
    if build >= 4:
        mode = {k: data.get(k) for k in ("mode", "cooldown")}
        if (not valid_mode(mode) or type(data.get("triggers")) is not int
                or not 0 <= data["triggers"] <= 0xffffffff or type(data.get("input")) is not bool
                or data.get("last") not in (*SOURCES, "none")):
            raise ValueError("invalid trigger state")
        values.update(mode)
        values.update({k: data[k] for k in ("triggers", "last", "input")})
    if build>=16:
        seconds=data.get("whiteSec")
        if type(seconds) is not int or not 0<=seconds<=120:raise ValueError("invalid white timer")
        values["whiteSec"]=seconds
    if build>=14:
        colors={k:data.get(k) for k in COLORS}
        if not valid_fields(colors):raise ValueError("invalid gobo colors")
        values.update(colors)
    if build>=11:
        angles={k:data.get(k) for k in ANGLES}
        if not valid_fields(angles):raise ValueError("invalid gobo angles")
        values.update(angles)
    if build>=10:
        values["radar"]=radar_snapshot(data.get("radar"))
    return values


def check_image(key, manifest, image):
    if set(manifest) != {"build", "size", "sha256", "signature"}:
        raise ValueError("bad manifest")
    build, size, digest, sig = (manifest[k] for k in ("build", "size", "sha256", "signature"))
    if (type(build) is not int or not 1 <= build <= 0x7fffffff
            or type(size) is not int or not 0 < size == len(image) <= MAX_IMAGE
            or digest != hashlib.sha256(image).hexdigest()
            or type(sig) is not str or not re.fullmatch(r"[a-f0-9]{16,144}", sig)):
        raise ValueError("invalid image")
    try:
        key.verify(bytes.fromhex(sig), f"OMZ102:1:{build}:{size}:{digest}".encode("ascii"),
                   ec.ECDSA(hashes.SHA256()))
    except InvalidSignature as exc:
        raise ValueError("bad signature") from exc


class Failure(Exception):
    def __init__(self, reason, status=409):
        self.reason = reason
        self.status = status


async def send(ws, payload):
    if isinstance(payload, dict):
        text = json.dumps(payload, separators=(",", ":"), allow_nan=False)
        if len(text) > 1000:
            raise ValueError("frame too long")
        await ws.send_str(text)
    else:
        await ws.send_bytes(payload)


class Controller:
    def __init__(self, config):
        self.cfg = config
        self.ws = None
        self.state = {}
        self.last = 0.0
        self.watch_until = self.last_wall = 0.0
        self.radar_at = 0.0
        self.busy = None
        self.triggered_at = None
        self.waiting = None
        self.command_id = None
        self.reply_state = None
        self.blocked = False
        self.need_reconnect = False
        self.scans = self.applied = 0

    @property
    def online(self):
        return bool(self.ws is not None and not self.ws.closed and self.state
                    and time.monotonic() - self.last < 30)

    def report(self):
        return {"online": self.online, "busy": self.busy, "device": self.state,
                "awaiting_refresh": self.blocked, "scans": self.scans, "applied": self.applied}

    def remember(self, values):
        # A local sensor may advance the wheel independently of the server.
        if "triggers" in self.state and self.state["triggers"] != values.get("triggers"):
            self.triggered_at = time.monotonic()
        self.state = {**self.state, **values}

    async def socket(self, request):
        if self.ws is not None:
            raise web.HTTPConflict()
        ws = web.WebSocketResponse(compress=False, max_msg_size=1001, timeout=2)
        if not ws.can_prepare(request).ok:
            raise web.HTTPBadRequest()
        self.ws = ws
        self.state = {}
        self.blocked = False
        self.need_reconnect = False
        try:
            await ws.prepare(request)
            while not ws.closed:
                timeout = max(0.01, self.last + 32 - time.monotonic()) if self.state else 8
                msg = await ws.receive(timeout=timeout)
                if msg.type != WSMsgType.TEXT:
                    if msg.type == WSMsgType.BINARY:
                        await ws.close(code=1003)
                    break
                data = decode(msg.data)
                op = data.get("op")
                if not self.state and op != "hello":
                    raise ValueError("missing hello")
                if op in ("hello", "status"):
                    if (type(data.get("build")) is not int or data["build"] <= 0
                            or type(data.get("pending")) is not bool
                            or (self.state and self.state["build"] != data["build"])):
                        raise ValueError("bad status")
                    values = snapshot(data, data["build"])
                    values.update({k: data[k] for k in ("build", "pending", "uptime", "frames",
                                  "heap", "largest", "ip") if k in data and type(data[k]) in (int, str, bool)})
                    self.remember(values)
                    self.last = time.monotonic()
                    self.last_wall = time.time()
                    if "radar" in values:self.radar_at = self.last
                    if not self.need_reconnect:
                        self.blocked = False
                    welcome={"op":"welcome","time":now_ms()}
                    if values["build"]>=10 and self.last<self.watch_until:welcome["watch"]=True
                    await asyncio.wait_for(send(ws, welcome), 3)
                elif (op in ("ack", "progress") and data.get("id") == self.command_id
                      and self.waiting is not None and not self.waiting.done()):
                    # The next status may already be buffered after this ACK.
                    self.reply_state = self.state
                    self.waiting.set_result(data)
        except (ValueError, RecursionError, asyncio.TimeoutError):
            if ws.prepared:
                with suppress(ConnectionError):
                    await ws.close(code=1008)
        except ConnectionError:
            pass
        finally:
            if self.waiting is not None and not self.waiting.done():
                self.waiting.set_result(None)
            self.ws = None
            self.state = {}
        return ws

    async def exchange(self, ws, payload, seconds):
        self.waiting = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(seconds):
                await send(ws, payload)
                reply = await self.waiting
                if reply is None:
                    raise Failure("disconnected", 503)
                return reply
        except asyncio.TimeoutError as exc:
            self.blocked = True
            raise Failure("no_ack", 504) from exc
        except (ConnectionError, RuntimeError) as exc:
            raise Failure("disconnected", 503) from exc
        finally:
            self.waiting = None

    async def command(self, op, fields=None, image=None):
        if self.busy:
            raise Failure("busy")
        if not self.online:
            raise Failure("offline", 503)
        if self.state["pending"] or self.blocked:
            raise Failure("awaiting_status")
        if op == "ota" and fields["build"] <= self.state["build"]:
            raise Failure("build_not_newer")
        build = self.state["build"]
        testing = bool(self.state.get("whiteSec"))
        if op=="white":
            if build<16:raise Failure("unsupported")
            if not valid_white(fields):raise Failure("invalid",400)
            if (fields["action"]=="start" and testing) or (fields["action"]=="adjust" and not testing):
                raise Failure("awaiting_status")
        elif testing:
            raise Failure("white_active")
        if op=="set" and build<14 and any(k in COLORS for k in fields):
            raise Failure("unsupported")
        if build>=14 and (op=="trigger" or (op=="mode" and fields.get("mode")!="sensor")
                or (op=="input" and fields.get("settings",{}).get("mode")!="sensor")):
            raise Failure("unsupported")
        if op=="set" and build<11 and any(k in ANGLES for k in fields):
            raise Failure("unsupported")
        if op=="input":
            if build<10 or "radar" not in self.state:raise Failure("unsupported")
            if set(fields or {})!={"settings"} or not valid_input(fields["settings"]):raise Failure("invalid",400)
        if op == "mode" and build < 4:
            raise Failure("unsupported")
        source = None
        if op == "trigger":
            source = fields["source"]
            if source not in ("qr", "camera") or (build < 4 and source != "qr"):
                raise Failure("unsupported")
            if self.state.get("mode", "qr") not in ("all", source):
                raise Failure("wrong_mode")
            now = time.monotonic()
            pause = self.state.get("cooldown", self.cfg.cooldown_ms) / 1000
            if self.triggered_at is not None and now - self.triggered_at < pause:
                raise Failure("cooldown", 429)
            if source == "qr":
                self.scans += 1
            if build < 4:
                # Legacy devices can only set the absolute scene.
                self.triggered_at = now
                op = "set"
                fields = {"scene": self.state["scene"] % 4 + 1}
        ws = self.ws
        self.busy = op
        self.command_id = secrets.token_hex(8)
        ttl = 15000 if op == "ota" else 2000 if source else 5000
        cmd = {"op": op, "id": self.command_id, "expires": now_ms() + ttl, **(fields or {})}
        try:
            reply = await self.exchange(ws, cmd, 25 if image else ttl / 1000)
            if image:
                offset = 0
                while offset < len(image):
                    if reply.get("op") == "ack" and reply.get("ok") is False:
                        break
                    if (reply.get("op") != "progress" or type(reply.get("offset")) is not int
                            or reply["offset"] != offset):
                        raise Failure("bad_offset", 502)
                    part = image[offset:offset + 8192]
                    reply = await self.exchange(ws, struct.pack(">I", offset) + part, 25)
                    offset += len(part)
            if reply.get("op") != "ack" or type(reply.get("ok")) is not bool:
                raise Failure("bad_ack", 502)
            # A local edge can win the race with a network trigger. A rejection
            # may report the new scene and cooldown before the next heartbeat.
            if (not reply["ok"] and build >= 4 and op in ("set", "mode", "trigger", "white")
                    and self.ws is ws and self.state is self.reply_state):
                with suppress(ValueError):
                    self.remember(snapshot(reply, build))
            if reply["ok"]:
                if op in ("set", "mode", "trigger", "input", "white"):
                    try:
                        actual = snapshot(reply, build)
                    except ValueError:
                        self.blocked = True
                        raise Failure("missing_state", 502)
                    if self.ws is ws and self.state is self.reply_state:
                        self.remember(actual)
                    if op=="white":
                        running=fields["action"]!="stop"
                        if bool(actual["whiteSec"])!=running or (running and any(
                                actual[k]!=fields[k] for k in ("dimmer","zoom","focus"))):
                            self.blocked=True
                            raise Failure("state_mismatch",502)
                    if op=="input":
                        expected=fields["settings"]
                        if (any(actual[k]!=expected[k] for k in ("mode","cooldown")) or
                                any(actual.get("radar",{}).get(k)!=expected[k] for k in ("zone","kind"))):
                            self.blocked=True
                            raise Failure("state_mismatch",502)
                    if op=="set" and any(actual[k]!=v for k,v in fields.items()):
                        self.blocked=True
                        raise Failure("state_mismatch",502)
                    if op == "mode" and any(actual[k] != fields[k] for k in ("mode", "cooldown")):
                        raise Failure("state_mismatch", 502)
                    if op == "trigger":
                        if actual["last"] != source or actual["mode"] not in (source, "all"):
                            raise Failure("state_mismatch", 502)
                        self.triggered_at = time.monotonic()
                    if source == "qr":
                        self.applied += 1
                elif self.ws is ws:
                    self.blocked = True
                    self.need_reconnect = True
            return reply
        except Failure:
            if image and self.ws is ws:
                with suppress(ConnectionError):
                    await ws.close(code=1011)
            raise
        finally:
            self.busy = self.command_id = self.reply_state = None
