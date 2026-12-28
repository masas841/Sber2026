"""On-demand readback of a single HLK-LD2450 over Z102 v8 USB. No settings writes."""
import argparse
import json
import sys
import time

from usb import Serial, SerialException, identify, request

def parse_reply(reply):
    status, *tokens = reply.split()
    fields = dict(part.split("=", 1) for part in tokens)
    report = {"result": status}
    if not fields:
        return report
    report.update(name=fields["peer"], matches=int(fields["count"]), rssi_dbm=int(fields["rssi"]),
                  firmware=fields["fw"], tracking={1: "single", 2: "multi"}.get(int(fields["mode"])),
                  filter={0: "off", 1: "include", 2: "exclude"}.get(int(fields["filter"])),
                  exit_ack=fields["exit"], ble_stopped=fields["stopped"] == "1",
                  min_heap=int(fields["minheap"]))
    report["answers"] = {k: fields[k + "_ack"] for k in ("version", "mode", "zone")}
    if report["filter"] is not None:
        coords = [list(map(int, fields["z"+str(n)].split(","))) for n in range(1,4)]
        if any(len(z) != 4 for z in coords):
            raise ValueError("Invalid zone coordinates")
        report["zones_mm"] = coords
    if status == "ok" and (report["firmware"] == "-" or report["tracking"] is None or
                           report["filter"] is None or report["exit_ack"] != "ok" or
                           not report["ble_stopped"] or report["matches"] != 1 or
                           any(v != "ok" for v in report["answers"].values())):
        raise ValueError("Incomplete radar reply")
    return report

def query(port):
    u = Serial(port=None, baudrate=115200, timeout=0.35, write_timeout=2)
    u.dtr = u.rts = False
    u.port = port
    with u:
        time.sleep(0.25)
        u.reset_input_buffer()
        before = identify(u)
        if before["build"] < 8 or before["configured"] or before["trial"]:
            raise ValueError("Нужна автономная Z102 v8 или новее без активного обновления.")
        if before.get("blePeer","-")!="-":
            raise ValueError("Для ZBLE отключите резерв Bluetooth через веб-пульт. Плата перезапустится.")
        if before["kind"] != "radar" or not before["radarOnline"]:
            raise ValueError("Нет потока LD2450 на IO13.")
        result = parse_reply(request(u, "ZBLE", "ZBLE", timeout=40))
        time.sleep(1)
        after = identify(u)
        unchanged = all(before[key] == after[key] for key in
                        ("build","kind","mode","xmin","xmax","ymin","ymax","cooldown","active","dimmer"))
        result["controller"] = dict(build=after["build"], unchanged=unchanged,
                                    radar_online=bool(after["radarOnline"]), ap=bool(after["ap"]),
                                    web=bool(after["web"]), new_gaps=after["gaps"]-before["gaps"],
                                    frames=after["radarFrames"]-before["radarFrames"],
                                    dmx_frames=after["dmx_frames"]-before["dmx_frames"])
        return result

if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="Считать настройки LD2450 через Z102 без их изменения")
    cli.add_argument("--port", required=True)
    try:
        answer = query(cli.parse_args().port)
        print(json.dumps(answer, ensure_ascii=False, indent=2))
        c = answer["controller"]
        sys.exit(0 if (answer["result"] == "ok" and c["unchanged"] and c["radar_online"]
                       and c["frames"]>0 and c["dmx_frames"]>0) else 2)
    except (TimeoutError, SerialException, ValueError, KeyError) as err:
        raise SystemExit(str(err))
