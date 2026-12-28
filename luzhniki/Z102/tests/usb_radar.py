"""V5 USB bench test. No external radar, contacts or AP clients should be attached.

The board generates its own HTTP requests. ZFRAME tests the firmware tracker
with synthetic LD2450 reports. It does not exercise the electrical UART input.
"""
import argparse
import json
import time

from usb_bench import Serial, check, cmd, cold_start, connect, contact_bench, identify


ZONE = {"xmin": -750, "xmax": 750, "ymin": 500, "ymax": 2000}
RADAR = dict(mode="sensor", kind="radar", cooldown=1000, zone=ZONE)
EMPTY = bytes.fromhex("aa ff 03 00") + bytes(24) + bytes.fromhex("55 cc")
# Slot 1 at X=0, Y=1000 mm, radial speed 0, resolution 320 mm.
INSIDE = EMPTY[:4] + bytes.fromhex("00 80 e8 83 00 80 40 01") + EMPTY[12:]


def settings(state):
    return dict(mode=state["mode"], kind=state["kind"], cooldown=state["cooldown"],
                zone={key: int(state[key]) for key in ZONE})


def configure(u, values):
    cmd(u, "ZRAD " + json.dumps(values, separators=(",", ":")))
    st = identify(u)
    check(settings(st) == values, "ZRAD readback differs")
    return st


def idle_board(st):
    return (st["build"] >= 5 and contact_bench(st) and st["io13"] == 1
            and st["scene"] == 1 and not st["input"] and not st["triggers"]
            and st["ap"] == st["web"] == 1 and st["stations"] == 0)


def exercise(u, initial):
    check(idle_board(initial), "Need a fresh, unconfigured v5+ contact bench with IO13 open and no AP clients")
    original = settings(initial)
    report = dict(build=initial["build"], transport="USB", stimulus="synthetic LD2450 via ZFRAME",
                  web="on-device HTTP self-test", checks=[], events=[])
    checks = report["checks"]
    cmd(u, "ZHTTP")
    checks.append("local page, unauthorized request, login, state and logout")
    check(idle_board(identify(u)), "Unexpected bench state after ZHTTP")
    try:
        start = configure(u, RADAR)
        check(not start["armed"] and not start["occupied"] and not start["radarOnline"],
              "Unexpected live radar or occupied zone")
        count = 0
        due = time.monotonic()

        def inject(frame, repeats):
            nonlocal count, due
            for _ in range(repeats):
                time.sleep(max(0, due - time.monotonic()))
                due = time.monotonic() + 0.1
                cmd(u, "ZFRAME " + frame.hex())
                count += 1

        held=1
        def verify(events, online=True, armed=None, occupied=None):
            nonlocal held
            st = identify(u)
            check(not any(st[k] for k in ("active", "configured", "trial", "dimmer", "stations"))
                  and settings(st) == RADAR, "Bench configuration changed")
            check(st["radarFrames"] == start["radarFrames"] + count, "Wrong number of parsed reports")
            check(st["radarOnline"] == int(online), "Unexpected radar link state")
            if armed is not None:
                check(st["armed"] == int(armed), "Unexpected rearm state")
            if occupied is not None:
                check(st["occupied"] == int(occupied), "Unexpected occupancy")
            if st["build"]>=11:
                if events>len(report["events"]):
                    held=st["scene"]
                    check(held in (2,3,4) and (events==1 or held!=report["events"][-1]["scene"]),"Invalid random gobo")
                if armed:held=1
            else:held=1+events
            check((st["triggers"], st["scene"]) == (events, held),
                  f"Expected {events} triggers at report {count}, got {st['triggers']}")
            if events:
                check(st["last"] == "sensor", "Wrong event source")
            if events > len(report["events"]):
                report["events"].append(dict(number=events, scene=st["scene"], source=st["last"]))
            return st

        inject(EMPTY, 8)
        verify(0, armed=True, occupied=False)
        inject(INSIDE, 1)
        verify(0)
        inject(INSIDE, 1)
        verify(1, armed=False, occupied=True)
        inject(INSIDE, 14)
        verify(1, armed=False, occupied=True)
        checks.append("two-frame entry, one event while occupied beyond cooldown")

        time.sleep(0.7)
        verify(1, online=False)
        inject(INSIDE, 4)
        verify(1, armed=False, occupied=True)
        checks.append("lost stream, returning target does not trigger")

        # Also lose the link while armed. Restoring it with an occupied zone
        # must not turn a stale clear state into another entry.
        inject(EMPTY, 8)
        verify(1, armed=True, occupied=False)
        time.sleep(0.7)
        verify(1, online=False)
        inject(INSIDE, 4)
        verify(1, armed=False, occupied=True)
        checks.append("loss while armed invalidates previous clear evidence")

        inject(EMPTY, 8)
        verify(1, armed=True, occupied=False)
        inject(INSIDE, 4)
        verify(2, armed=False, occupied=True)
        inject(EMPTY, 8)
        final = verify(2, armed=True, occupied=False)
        check(final["dmx_frames"] > start["dmx_frames"], "DMX frame counter stalled")
        checks.append("clean exit, second entry, exactly two events and running DMX counter")
        report.update(radar_frames=count, triggers=final["triggers"], heap=final["heap"])
    finally:
        configure(u, original)
        restored = cold_start(u)
        check(idle_board(restored) and settings(restored) == original,
              "Failed to restore contact mode, cooldown or zone after restart")
        report["restored"] = original
        checks.append("original settings after restart, dimmer 0")
    report["ok"] = True
    return report


def run(port):
    with Serial(port, 115200, timeout=0.5, write_timeout=3) as u:
        first = connect(u)
        check(first["build"] >= 5 and contact_bench(first) and first["io13"] == 1
              and not first["input"] and not first["stations"], "Only an idle v5+ contact bench is allowed")
        return exercise(u, cold_start(u))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True)
    print(json.dumps(run(parser.parse_args().port), indent=2))
