"""Opt-in operator console. No browser access to /admin or the device secret."""
import asyncio
import json
import os
import re
import secrets
import time
from collections import OrderedDict, deque
from pathlib import Path

from aiohttp import web, ClientSession, ClientTimeout
from control import Failure, MAX_IMAGE, check_image, decode, valid_fields, valid_input, valid_mode, valid_white

BASE = "/z102/"
PAGE = Path(__file__).with_name("console.html").read_text(encoding="utf-8")
PRIVATE = {"Cache-Control":"no-store", "Referrer-Policy":"no-referrer",
           "X-Content-Type-Options":"nosniff","Cross-Origin-Opener-Policy":"same-origin",
           "X-Frame-Options":"DENY","X-Robots-Tag":"noindex, nofollow"}
REASONS = {
    "offline":"Нет связи с контроллером", "dmx":"Счётчик DMX остановился",
    "radar":"От радара нет свежих кадров", "backup":"Bluetooth недоступен",
    "wire":"Нет кадров по IO13, работает Bluetooth", "reboot":"Перезапуск платы",
    "memory":"Свободно меньше 16 КБ памяти"
}


def json_response(value,status=200):
    return web.json_response(value,status=status,headers=PRIVATE)


def fail(reason,status):
    return json_response({"error":reason},status)


def telegram_settings(path):
    if not path or not path.is_file():
        return None
    obj=decode(path.read_bytes())
    if (not re.fullmatch(r"[0-9]{5,15}:[\w-]{25,100}",str(obj.get("token","")),re.ASCII)
            or not re.fullmatch(r"-?[0-9]{1,20}",str(obj.get("chat_id","")),re.ASCII)):
        raise ValueError("Telegram configuration invalid")
    return obj["token"],str(obj["chat_id"])


class Monitor:
    """Watch only a commissioned station. Transients are not incidents."""
    def __init__(self,ctrl):
        self.ctrl=ctrl
        # Only a commissioning marker survives a restart, never any coordinates.
        state=os.getenv("Z102_STATE")
        self.marker=Path(state)/"commissioned" if state else None
        self.observed=bool(self.marker and self.marker.is_file())
        self.conditions={}
        self.active=set()
        self.history=deque(maxlen=64)
        self.journal=Path(state)/"journal.json" if state else None
        self.last_build=None
        self.storage_ok=True
        self.last_frames=None
        self.progress=0
        self.last_uptime=None
        self.outbox=asyncio.Queue(maxsize=20)
        self.telegram="off"
        self.target=None

    def load(self):
        if self.journal and self.journal.is_file():
            try:
                saved=decode(self.journal.read_bytes())
                rows=saved["rows"]
                if type(rows)!=list or not all(type(r) is dict and type(r.get("at")) is int
                        and type(r.get("message")) is str and type(r.get("ok")) is bool for r in rows):
                    raise ValueError()
                self.history.extend(rows[:64])
                self.active=set(saved["active"]).intersection(set(REASONS)-{"reboot"})
                self.last_build=saved.get("build")
                self.observed=True
            except (OSError,ValueError,TypeError,KeyError):
                self.storage_ok=False
        try:
            self.target=telegram_settings(self.ctrl.cfg.telegram_file)
            self.telegram="ready" if self.target else "off"
        except (ValueError,OSError):
            self.target=None
            self.telegram="invalid"

    def record(self,msg,ok=True):
        self.history.appendleft(dict(at=int(time.time()),message=msg,ok=ok))
        if not self.journal:return
        state=dict(rows=list(self.history),active=sorted(self.active),build=self.last_build)
        tmp=self.journal.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(state,ensure_ascii=False),encoding="utf-8")
            tmp.replace(self.journal)
            self.storage_ok=True
        except OSError:
            self.storage_ok=False

    def applied(self,op,fields):
        if op=="set":
            channels={"scene":"сцена","dimmer":"яркость","zoom":"зум","focus":"фокус"}
            self.record("DMX · "+", ".join(f"угол гобо {k[-1]} {v}°" if k.startswith("angle")
                        else f"цвет гобо {k[-1]} {v or 'белый'}" if k.startswith("color")
                        else f"{channels[k]} {v}" for k,v in fields.items()))
        elif op=="white":
            if fields["action"]=="stop":
                self.record("Тест белого света остановлен")
            else:
                name="Белый свет на 2 минуты" if fields["action"]=="start" else "Белый свет"
                self.record(f"{name} · яркость {fields['dimmer']}, зум {fields['zoom']}, фокус {fields['focus']}")
        elif op in ("input","mode"):
            s=fields["settings"] if op=="input" else fields
            mode={"all":"Все источники","sensor":"Датчик","camera":"Камера","qr":"QR"}[s["mode"]]
            desc=f"{mode} · пауза {s['cooldown']} мс"
            if op=="input":
                z=s["zone"]
                desc+=(" · контакт" if s["kind"]=="contact" else
                       f" · радар X {z['xmin']}…{z['xmax']}, Y {z['ymin']}…{z['ymax']} мм")
            self.record(desc)
        elif op=="ota":
            self.record(f"Файл v{fields['build']} передан. Ожидается проверка после перезапуска")
        elif op=="reboot":
            self.record("Принята команда перезапуска")

    def event(self,key,resolved=False):
        msg=REASONS[key]
        if resolved:
            msg={"offline":"Связь с контроллером восстановлена","radar":"Радар снова передаёт данные",
                 "dmx":"Передача DMX возобновилась","backup":"Резерв Bluetooth восстановлен",
                 "wire":"Кадры по IO13 восстановлены","memory":"Память в норме"}[key]
        self.record(msg,resolved)
        if self.target and not self.outbox.full():
            self.outbox.put_nowait(msg)

    def condition(self,key,bad,now,delay):
        if bad == (key in self.active):
            self.conditions.pop(key,None)
            return
        if now-self.conditions.setdefault(key,now)<(delay if bad else 5):
            return
        self.conditions.pop(key,None)
        if bad:self.active.add(key)
        else:self.active.discard(key)
        self.event(key,not bad)

    def tick(self,now):
        c=self.ctrl
        if not c.online:
            if self.observed:self.condition("offline",True,now,20)
            self.last_frames=None
            self.conditions={k:v for k,v in self.conditions.items() if k=="offline"}
            return
        if not self.observed and self.marker:
            try:self.marker.touch(mode=0o600)
            except OSError:print("Warning: unable to persist commissioning marker",flush=True)
        self.observed=True
        self.condition("offline",False,now,20)
        d=c.state
        if c.busy=="ota" or d.get("pending"):
            self.last_frames=None
            return
        if d.get("build") and d["build"]!=self.last_build:
            first=self.last_build is None
            self.last_build=d["build"]
            self.record(("Первое подключение Z102" if first else "Подтверждена прошивка")+f" · v{self.last_build}")
        frames=d.get("frames")
        if type(frames) is int:
            if self.last_frames!=frames:self.progress=now
            self.last_frames=frames
            self.condition("dmx",now-self.progress>=22,now,3)
        uptime=d.get("uptime")
        if type(uptime) is int:
            if self.last_uptime is not None and self.last_uptime>uptime+2:self.event("reboot")
            self.last_uptime=uptime
        heap=d.get("heap")
        if type(heap) is int:self.condition("memory",heap<16384,now,20)
        r=d.get("radar",{})
        radar=r.get("kind")=="radar"
        for key in ("radar","wire","backup"):
            if not radar or (key=="backup" and not r.get("bleEnabled")):
                self.conditions.pop(key,None)
                self.active.discard(key)
        if radar:
            self.condition("radar",not r.get("online") or now-c.radar_at>15,now,15)
            if r.get("link")!="none":
                self.condition("wire",r.get("link")=="ble",now,8)
            if r.get("bleEnabled"):
                self.condition("backup",not 0<=r["bleMs"]<500,now,35)

    async def run(self):
        while True:
            self.tick(time.monotonic())
            await asyncio.sleep(1)

    async def notify(self):
        async with ClientSession(timeout=ClientTimeout(total=8)) as session:
            while True:
                msg=await self.outbox.get()
                token,chat=self.target
                for n in range(3):
                    try:
                        async with session.post("https://api.telegram.org/bot"+token+"/sendMessage",
                                json={"chat_id":chat,"text":"OMStudio · Z102\n"+msg}, allow_redirects=False) as r:
                            if r.status==200 and (await r.json()).get("ok"):
                                self.telegram="delivered"
                                break
                    except Exception:
                        # The exception may contain the Bot API URL. Keep it out of logs.
                        pass
                    self.telegram="error"
                    await asyncio.sleep(5*(n+1))
                self.outbox.task_done()

    async def lifecycle(self,app):
        self.load()
        tasks=[asyncio.create_task(self.run()),asyncio.create_task(self.notify())]
        self.tasks=tasks
        try:yield
        finally:
            for task in tasks:task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)


def install(app,ctrl,gate,source):
    cfg=ctrl.cfg
    sessions=OrderedDict()
    monitor=Monitor(ctrl)
    app.cleanup_ctx.append(monitor.lifecycle)

    async def page(req):
        nonce=secrets.token_urlsafe(18)
        csp=(f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
             "img-src data:; connect-src 'self'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'")
        return web.Response(text=PAGE.replace("@NONCE@",nonce),content_type="text/html",
                            headers={**PRIVATE,"Content-Security-Policy":csp})

    async def api(req):
        op=req.match_info["op"]
        if (req.method!="POST" or req.query_string or "Content-Encoding" in req.headers
                or req.headers.get("Origin")!=cfg.origin or req.headers.get("X-OM")!="1"
                or req.headers.get("Sec-Fetch-Site","same-origin")!="same-origin"):
            return fail("forbidden",403)
        ip=source(req,cfg.cert)
        now=time.monotonic()
        if op=="login":
            if not gate.allow("login",ip,10):return fail("limited",429)
            if (req.content_type!="application/json" or not 1<=(req.content_length or 0)<=180):
                return fail("invalid",400)
            try:secret=decode(await asyncio.wait_for(req.read(),5)).get("key")
            except (ValueError,RecursionError,asyncio.TimeoutError):return fail("invalid",400)
            if type(secret) is not str or not secrets.compare_digest(secret.encode(),cfg.console_token.encode()):
                return fail("invalid_key",401)
            sid=secrets.token_urlsafe(32)
            sessions[sid]=(now,now)
            if len(sessions)>32:sessions.popitem(last=False)
            return json_response({"session":sid})
        key=req.headers.get("Authorization","")
        sid=key[7:] if key.startswith("Bearer ") else ""
        issued,seen=sessions.get(sid,(0,0))
        if not issued or now-seen>1800 or now-issued>28800:
            sessions.pop(sid,None)
            return fail("login",401)
        sessions[sid]=(issued,now)
        sessions.move_to_end(sid)
        if op=="logout":
            sessions.pop(sid,None)
            return json_response({"ok":True})
        if op=="status":
            if not gate.allow("status",sid,360):return fail("limited",429)
            ctrl.watch_until=now+5
            status=ctrl.report()
            if not status["online"]:status["device"]={}
            return json_response({**status,"last_at":int(ctrl.last_wall),
                "age_ms":int(1000*(now-ctrl.last)) if ctrl.last else None,
                "telegram":monitor.telegram,"incidents":sorted(monitor.active),
                "journal_ok":monitor.storage_ok,
                "events":list(monitor.history) if req.headers.get("X-Log")=="1" else []})
        if not gate.allow("actions",sid,40):return fail("limited",429)
        if op not in ("input","set","mode","reboot","ota","white"):return fail("unknown",404)
        if ctrl.busy:return fail("busy",409)
        if not ctrl.online:return fail("offline",503)
        try:
            image=None
            if op=="ota":
                if req.content_type!="application/octet-stream" or not 0<(req.content_length or 0)<=MAX_IMAGE:
                    return fail("invalid",400)
                fields=decode(req.headers.get("X-Manifest",""))
                image=await asyncio.wait_for(req.read(),35)
                check_image(cfg.public_key,fields,image)
            else:
                if req.content_type!="application/json" or not 1<=(req.content_length or 0)<=700:
                    return fail("invalid",400)
                fields=decode(await asyncio.wait_for(req.read(),5))
                if (op=="set" and not valid_fields(fields) or op=="mode" and not valid_mode(fields)
                        or op=="white" and not valid_white(fields)
                        or op=="reboot" and fields or op=="input" and not valid_input(fields)):
                    return fail("invalid",400)
                if op=="input":fields={"settings":fields}
            reply=await ctrl.command(op,fields,image)
            if not reply["ok"]:
                monitor.record("Контроллер отклонил команду",False)
                return fail("rejected",409)
            monitor.applied(op,fields)
            return json_response({"ok":True})
        except Failure as exc:
            if exc.reason in ("no_ack","state_mismatch","missing_state","disconnected"):
                monitor.record("Нет подтверждения команды. Проверьте состояние Z102",False)
            return fail(exc.reason,exc.status)
        except (ValueError,RecursionError,asyncio.TimeoutError):
            return fail("invalid_signature" if op=="ota" else "invalid",400)

    async def health(req):
        ok=all(not t.done() for t in monitor.tasks)
        return json_response({"ok":ok},200 if ok else 503)

    app.router.add_get(BASE,page)
    app.router.add_post(BASE+"api/{op}",api)
    app.router.add_get("/health",health)
