"""Bench only. Needs an uncommissioned physical Z102 on USB, dimmer 0 and open IO13."""
import argparse
import json
import sys
import time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from usb import Serial, connect, identify, request, setting

def check(ok, label):
    if not ok: raise RuntimeError(label)
def contact_bench(state):
    build=state["build"]
    return (build>=4 and (build==4 or state.get("kind")=="contact")
            and not any(state[k] for k in ("active","dimmer","configured","trial")))
def cmd(u,s,expected="OK"):
    reply=request(u,s,s.split()[0])
    check(reply==expected,f"{s.split()[0]} unexpected result {reply}")
def verify(u,mode,scene,last,n):
    state=identify(u)
    if state["build"]>=11:
        if last=="sensor" and (state["input"] or mode=="all"):
            check(state["scene"] in (2,3,4),"Sensor must show custom gobo")
            scene=state["scene"]
        elif mode=="sensor" and not state["input"]:scene=1
        elif mode=="camera":scene={3:2,4:3}.get(n,scene)
    check((state["mode"],state["scene"],state["last"],state["triggers"])==(mode,scene,last,n),str(state))
    check(contact_bench(state),"Not a bench device")
    return state

def cold_start(u):
    u.dtr=False
    u.rts=True
    time.sleep(.15)
    u.rts=False
    return connect(u)

def run(port):
    report=dict(device="physical Z102",transport="USB",stimulus="synthetic, no external contacts, DMX receiver or Ethernet",checks=[])
    passed=report["checks"]
    def open_board():return Serial(port,115200,timeout=.5,write_timeout=3)
    with open_board() as u:
        start=cold_start(u)
        check(contact_bench(start) and not start["input"] and not start["triggers"] and
              start["tx"]==18 and start["io13"]==1 and start["scene"]==1,"Need a fresh contact bench on v4+")
        report.update(build=start["build"],tx=start["tx"],io13=start["io13"])
        n=start["dmx_frames"]
        before=time.monotonic()
        time.sleep(2)
        m=identify(u)["dmx_frames"]
        hz=(m-n)/(time.monotonic()-before)
        report["uart_frame_rate_hz"]=round(hz,2)
        check(29<=hz<=37,"unexpected frame rate")
        passed.append("running UART counter, IO13 reads high")
        try:
            cmd(u,setting("qr",1000))
            cmd(u,setting("invalid",3000),"limits")
            cmd(u,setting("all",999),"limits")
            cmd(u,setting("camera",60001),"limits")
            cmd(u,"ZTEST camera","wrong_mode")
            cmd(u,"ZTEST sensor","wrong_mode")
            cmd(u,"ZTEST qr")
            cmd(u,"ZTEST qr","cooldown")
            verify(u,"qr",2,"qr",1)
            passed.append("QR, wrong modes, cooldown and invalid settings")
            cmd(u,setting("sensor",1000))
            cmd(u,"ZTEST qr","wrong_mode")
            time.sleep(1.1)
            cmd(u,"ZPULSE")
            time.sleep(.12)
            check(verify(u,"sensor",3,"sensor",2)["input"]==1,"IO13 pulse not detected")
            time.sleep(.65)
            check(verify(u,"sensor",3,"sensor",2)["input"]==0,"IO13 not rearmed")
            passed.append("single simulated 200 ms contact after debouncing and release")
            cmd(u,setting("camera",1000))
            time.sleep(.55)
            cmd(u,"ZPULSE")
            time.sleep(.8)
            verify(u,"camera",4,"camera",3)
            passed.append("camera relay pulse")
            time.sleep(.4)
            cmd(u,"ZTEST camera")
            verify(u,"camera",1,"camera",4)
            passed.append("camera event advances one scene")
            cmd(u,setting("all",1000))
            cmd(u,"ZTEST qr","cooldown")
            time.sleep(1.1)
            cmd(u,"ZTEST sensor")
            cmd(u,"ZTEST camera","cooldown")
            verify(u,"all",2,"sensor",5)
            passed.append("combined sources and shared cooldown across modes")
            cmd(u,setting("sensor",3500))
        except BaseException:
            cmd(u,setting(start["mode"],start["cooldown"]))
            raise
    time.sleep(.35)
    with open_board() as u:
        state=cold_start(u)
        try:
            check(state["mode"]=="sensor" and state["cooldown"]==3500 and state["triggers"]==0
                  and state["scene"]==1 and state["dmx_frames"]<180,"No reset or NVS mismatch "+str(state))
            passed.append("settings persisted through USB reset")
        finally:cmd(u,setting(start["mode"],start["cooldown"]))
    with open_board() as u:
        state=cold_start(u)
        check(state["mode"]==start["mode"] and state["cooldown"]==start["cooldown"] and not state["active"],"Restore failed")
        passed.append("original mode and pause restored, dimmer 0")
        report.update(restored_mode=state["mode"],restored_cooldown=state["cooldown"],ok=True)
    return report
if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--port",required=True)
    print(json.dumps(run(p.parse_args().port),indent=2))
