"""USB operator commands for OMStudio Z102 v4+. Never reads network credentials."""
import argparse
import json
import time
import re
from serial import Serial, SerialException

SOURCES = ("qr", "sensor", "camera")
def request(u, command, expected, timeout=18):
    u.write((command+"\n").encode("ascii"))
    u.flush()
    until=time.monotonic()+timeout
    while time.monotonic()<until:
        line=u.read_until(b"\n",2048).decode("ascii","replace").strip()
        if line.startswith(expected+" "):
            return line[len(expected)+1:]
    raise TimeoutError("Нет подтверждения от Z102. Проверьте порт и версию платы.")

def identify(u):
    u.write(b"\n")
    s=request(u,"ZINFO","OMZ102")
    build, *parts=s.split()
    if not build.isdigit() or int(build)<4:
        raise ValueError("Нужна прошивка OMStudio Z102 v4 или новее.")
    fields=dict(x.split("=",1) for x in parts)
    if not {"mode","cooldown","active","scene","input","dimmer","triggers","last","dmx_frames"} <= set(fields):
        raise ValueError("Неполный ответ контроллера.")
    return dict(build=int(build),**{k:int(v) if v.removeprefix("-").isdecimal() else v for k,v in fields.items()})

def setting(mode, delay):
    return "ZMODE "+json.dumps({"mode":mode,"cooldown":delay},separators=(",",":"))

def connect(u):
    time.sleep(2.5)
    u.reset_input_buffer()
    return identify(u)

def main():
    parser=argparse.ArgumentParser(description="Смена сценария и проверка Z102 через USB")
    parser.add_argument("--port",required=True)
    ops=parser.add_subparsers(dest="op",required=True)
    ops.add_parser("status")
    mode=ops.add_parser("mode")
    mode.add_argument("source",choices=(*SOURCES,"all"))
    mode.add_argument("--cooldown",type=int,default=3000)
    ops.add_parser("pulse",help="Имитация контакта 200 мс только на ненастроенной плате")
    ops.add_parser("test",help="Одно событие. На включённой точке изменит рисунок").add_argument("source",choices=SOURCES)
    ops.add_parser("standalone",help="Включение автономного выхода V+ и DMX без сети, перезапуск").add_argument("value",choices=("on","off"))
    reserve=ops.add_parser("backup",help="Резерв BLE для LD2450. Настройка перезапускает плату и прерывает DMX")
    reserve.add_argument("peer",help="Точное имя HLK-LD2450_XXXX или off")
    args=parser.parse_args()
    if args.op=="backup" and args.peer!="off" and not re.fullmatch(r"HLK-LD2450[_-][0-9A-Fa-f]{4,12}",args.peer):
        parser.error("Нужно полное имя радара с суффиксом или off.")
    with Serial(args.port,115200,timeout=0.5,write_timeout=3) as u:
        state=connect(u)
        if args.op!="status":
            if args.op=="mode":
                if not 1000<=args.cooldown<=60000:parser.error("--cooldown 1000…60000")
                cmd=setting(args.source,args.cooldown)
            elif args.op=="backup":
                if state["build"]<9 or state.get("trial"):
                    parser.error("Нужна подтверждённая прошивка v9 или новее.")
                current=state.get("blePeer","-")
                if current==("-" if args.peer=="off" else args.peer):
                    parser.error("Этот режим уже выбран. Для повторной привязки сначала отключите резерв.")
                cmd="ZBACKUP "+args.peer
            elif args.op=="standalone":
                if state["configured"]:parser.error("На плате уже настроен сервер. Используйте mode.")
                cmd="ZLOCAL "+args.value
            elif args.op=="test":cmd="ZTEST "+args.source
            else:cmd="ZPULSE"
            reply=request(u,cmd,cmd.split()[0])
            if reply!="OK":raise SystemExit("Плата отклонила команду — "+reply)
            if args.op in ("standalone","backup"):state=connect(u)
            else:
                if args.op=="pulse":time.sleep(0.15)
                state=identify(u)
        print(json.dumps(state,ensure_ascii=False,indent=2))
if __name__=="__main__":
    try:main()
    except (TimeoutError,SerialException,ValueError) as error:raise SystemExit(str(error))
