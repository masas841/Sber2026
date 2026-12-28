"""Temporary WSS-to-USB test only. Real controller, computer handles network. No production service."""
import argparse,asyncio,contextlib,io,json,os,secrets,ssl,sys,tempfile,time
from pathlib import Path
from aiohttp import ClientSession
import e2e
from usb_bench import cold_start, cmd, Serial, check, contact_bench, identify, setting
sys.path.insert(0,str(e2e.ROOT/'camera'))
import adapter, synthetic_rtsp
from test_camera import SETTINGS

def status(u):
    st=identify(u)
    check(contact_bench(st), "Contact bench only")
    d={k:st[k] for k in ("build","dimmer","scene","mode","last","triggers","cooldown")}
    # The contact-only bridge substitutes empty radar diagnostics.
    if st["build"]>=10:
        d["radar"]=dict(kind="contact",zone={k:st[k] for k in ("xmin","xmax","ymin","ymax")},
            targets=[],online=0,armed=0,occupied=0,frames=0,gaps=0,link="none",wireMs=-1,bleMs=-1,
            wireFrames=0,bleFrames=0,switches=0,bleState="off",bleRSSI=0,bleEnabled=0)
    if st["build"]>=11:d.update({k:st[k] for k in ("angle1","angle2","angle3","angle4")})
    # Optical settings do not participate. Fixed at factory defaults in this test.
    return dict(d,input=bool(st["input"]),pending=False,frames=st["dmx_frames"],focus=128,zoom=128)

async def exercise(u,tmp,target,tls):
    pem,key,pin=tls
    host=e2e.HOST
    port,admin=e2e.ports()
    origin=f"https://{host}:{port}"
    env={k:v for k,v in os.environ.items() if k in {"PATH","SystemRoot","SYSTEMROOT","WINDIR","USERPROFILE",
        "APPDATA","LOCALAPPDATA","HOME","LANG","PLAYWRIGHT_BROWSERS_PATH"}}
    env.update(TMP=str(tmp),TEMP=str(tmp),TMPDIR=str(tmp),PYTHONUTF8="1")
    cfg=dict(env,PUBLIC_ORIGIN=origin,SBER_URL=target,DEVICE_TOKEN=secrets.token_hex(32),
        CAMERA_TOKEN=secrets.token_hex(32),ADMIN_TOKEN=secrets.token_hex(32),ADMIN_PORT=str(admin),
        PORT=str(port),TLS_CERT_FILE=str(pem),TLS_KEY_FILE=str(key),OTA_PUBLIC_KEY=str(e2e.PUBLIC))
    operator=dict(env,ADMIN_PORT=cfg["ADMIN_PORT"],ADMIN_TOKEN=cfg["ADMIN_TOKEN"])
    trust=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    trust.load_verify_locations(cafile=str(pem))
    report={"build":status(u)["build"],"device":"physical Z102 via USB","WSS":"PC loopback adapter, no device Ethernet",
            "camera":"synthetic RTSP TCP","events":[]}
    async def cli(*args):
        async with e2e.process("cli.py",operator,*args) as p:
            out,_=await asyncio.wait_for(p.communicate(),10)
            check(p.returncode==0,"CLI error")
            return json.loads(out)
    async with e2e.process("server.py",cfg) as proc, ClientSession(trust_env=False) as http:
        check(b"TLS=True" in await asyncio.wait_for(proc.stdout.readline(),8),"TLS server")
        async with http.ws_connect(f"wss://{host}:{port}/device",ssl=trust,compress=0,
                      headers={"Authorization":"Bearer "+cfg["DEVICE_TOKEN"]}) as ws:
            await ws.send_json(dict(status(u),op="hello"))
            check((await ws.receive_json(timeout=3))["op"]=="welcome","hello")
            async def accept(op,src):
                msg=await ws.receive_json(timeout=10)
                check(msg["op"]==op and msg["expires"]>time.time()*1000,"unexpected command")
                if op=="mode":
                    check(msg["mode"]==src and msg["cooldown"]==1000,"unexpected setting")
                    cmd(u,setting(src,1000))
                else:
                    check(msg["source"]==src,"unexpected source")
                    cmd(u,"ZTEST "+src)
                st=status(u)
                if op=="trigger":
                    check(st["last"]==src,"wrong device source")
                    report["events"].append([src,st["scene"]])
                await ws.send_json(dict(st,op="ack",id=msg["id"],ok=True,reason="applied"))
            async def mode(name):
                await asyncio.gather(cli("mode","--source",name,"--cooldown","1000"),accept("mode",name))
            async with e2e.browser_page(origin,target,pin,env) as page:
                await mode("all")
                await asyncio.gather(e2e.scan(page,origin,target),accept("trigger","qr"))
                check((await cli("status"))["applied"]==1,"QR missing")
                await mode("camera")
                await e2e.scan(page,origin,target)
                check((await cli("status"))["scans"]==1,"QR triggered camera mode")
            async with await asyncio.start_server(synthetic_rtsp.serve,host,0) as rtsp:
                addr=f"rtsp://{host}:{rtsp.sockets[0].getsockname()[1]}/test"
                config=tmp/'camera.json'
                config.write_text(json.dumps(dict(SETTINGS,RTSP_URL=addr,PUBLIC_ORIGIN=origin,
                    CAMERA_TOKEN=cfg["CAMERA_TOKEN"],CA_FILE=str(pem))),encoding="utf-8")
                logs=io.StringIO()
                with contextlib.redirect_stdout(logs):
                    job=asyncio.create_task(adapter.main(["--config",str(config)]))
                    try:
                        await accept("trigger","camera")
                        await accept("trigger","camera")
                        await asyncio.sleep(.8)
                    finally:
                        job.cancel()
                        with contextlib.suppress(asyncio.CancelledError):await job
                check(logs.getvalue().count("HTTP 200")==2,"Bad camera delivery")
            last=(await cli("status"))["device"]
            check(report["events"]==[["qr",2],["camera",3],["camera",4]] and
                  last["triggers"]==3 and last["scene"]==4,"Wrong physical transition")
            report.update(qr_redirect=True,qr_blocked_in_camera_mode=True,ok=True)
            return report

async def run(port):
    with Serial(port,115200,timeout=.5,write_timeout=3) as u:
        start=cold_start(u)
        check(contact_bench(start) and start["scene"]==1 and not start["input"] and not start["triggers"],
              "only a fresh USB bench board")
        try:
            with tempfile.TemporaryDirectory() as name:
                tmp=Path(name)
                tls=e2e.ephemeral_tls(tmp)
                async with e2e.landing(*tls[:2]) as target:
                    return await asyncio.wait_for(exercise(u,tmp,target,tls),35)
        finally:
            cmd(u,setting(start["mode"],start["cooldown"]))
            restored=cold_start(u)
            check(restored["mode"]==start["mode"] and restored["scene"]==1 and not restored["active"],
                "bench state was not restored")
if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--port",required=True)
    print(json.dumps(asyncio.run(run(p.parse_args().port)),indent=2))
