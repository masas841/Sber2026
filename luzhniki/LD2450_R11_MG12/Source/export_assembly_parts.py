"""Export high-precision assembly meshes of LD2450_R11 (in true assembly coordinates)
for Blender FBX packaging and studio product renders.
"""
import math
from pathlib import Path
import sys
import cadquery as cq

SRC_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SRC_DIR))
import enclosure as E

OUT_DIR = E.OUT / "_fbx_parts"
OUT_DIR.mkdir(parents=True, exist_ok=True)


def save_stl(obj, name, tol=0.015, ang=0.09):
    p = OUT_DIR / f"{name}.stl"
    obj.val().exportStl(str(p), tolerance=tol, angularTolerance=ang, relative=False)
    print(f"  exported {p.name}")


def make_lm2596s_parts():
    cx, cy, z0 = E.DC_X, E.DC_Y, E.DC_Z0
    pcb = E.rr(23., 45., 0.4, z0, z0 + 1.6, cx, cy)
    for sx in (-1, 1):
        for sy in (-1, 1):
            pcb = pcb.cut(E.cy(cx + sx * 8.2, cy + sy * 15.2, 1.5, z0 - 0.5, z0 + 2.2))

    z_top = z0 + 1.6
    ind = E.rr(11.8, 11.8, 1.2, z_top, z_top + 7.5, cx + 1.2, cy + 5.0)
    ic = E.rr(10.0, 9.2, 0.4, z_top, z_top + 4.4, cx - 2.0, cy - 6.0)
    diode = E.rr(5.0, 3.6, 0.3, z_top, z_top + 2.4, cx + 6.0, cy - 5.5)
    dark_parts = ind.union(ic).union(diode)

    cap_in = E.cy(cx - 5.2, cy - 15.5, 4.0, z_top, z_top + 10.5)
    cap_out = E.cy(cx + 4.8, cy + 15.5, 4.0, z_top, z_top + 10.5)
    caps = cap_in.union(cap_out)

    pot_body = E.rr(4.8, 9.5, 0.3, z_top, z_top + 9.6, cx - 6.5, cy + 4.5)
    pot_screw = E.cy(cx - 6.5, cy + 7.2, 1.15, z_top + 9.6, z_top + 11.2)
    pads = None
    for sx in (-1, 1):
        for sy in (-1, 1):
            pad = E.rr(3.2, 3.2, 0.3, z_top - 0.05, z_top + 0.35, cx + sx * 8.6, cy + sy * 19.2)
            pads = pad if pads is None else pads.union(pad)
    brass = pot_screw.union(pads)
    return pcb, dark_parts, caps, pot_body, brass


def make_terminal_4p():
    perf = E.card()
    bx, by, bz = E.TB_X, E.TB_PIN_Y, E.TB_Z0
    housing = E.rr(21.2, 10.6, 0.35, bz, bz + 10.6, bx, by)
    screws = None
    for i in range(4):
        px = bx + (i - 1.5) * 5.08
        housing = housing.cut(E.rr(3.4, 4.5, 0.3, bz + 1.4, bz + 6.0, px, by - 3.6))
        housing = housing.cut(E.cy(px, by + 0.3, 1.65, bz + 7.2, bz + 11.0))
        scr = E.cy(px, by + 0.3, 1.45, bz + 7.4, bz + 9.6)
        screws = scr if screws is None else screws.union(scr)
    return perf, housing, screws


def make_radar_ld2450():
    rx, ry = E.RADAR_X, E.RADAR_Y
    pcb = E.rr(15.0, 44.0, 0.4, -E.PCB_T, 0.0, rx, ry)
    for sign in (-1, 1):
        pcb = pcb.cut(E.cy(rx + sign * 6.76, ry + sign * 21.26, 1.1, -E.PCB_T - 0.5, 0.5))
    patches = None
    for cx in (-4.2, -1.2, 1.8, 4.6):
        for cy in (-11.0, -5.5, 0.0, 5.5, 11.0):
            p = E.rr(1.6, 3.4, 0.1, 0.0, 0.10, rx + cx, ry + cy)
            patches = p if patches is None else patches.union(p)
    hdr = E.rr(6.5, 3.2, 0.2, -E.PCB_T - 3.6, -E.PCB_T, rx, ry - 17.5)
    screws = None
    for sign in (-1, 1):
        s = E.cy(rx + sign * 6.76, ry + sign * 21.26, 1.7, 0.0, 1.4)
        # Simplified M2x5 nylon fastener, root diameter in the tapped pilot.
        s=s.union(E.cy(rx+sign*6.76,ry+sign*21.26,.80,-5.,.1))
        screws = s if screws is None else screws.union(s)
    return tuple(o.translate((0,0,E.RADAR_Z)) for o in (pcb,patches,hdr,screws))


def make_cover_screws():
    all_s = None
    for x, y in E.BOLTS:
        head = cq.Solid.makeCone(1.0, 1.92, 0.92, cq.Vector(x, y, E.COVER_TOP - 1.07), cq.Vector(0, 0, 1))
        shank = E.cy(x, y, 0.95, E.COVER_TOP - .15 - E.M2_LENGTH, E.COVER_TOP - 1.05).val()
        s = cq.Workplane("XY").newObject([head]).union(cq.Workplane("XY").newObject([shank]))
        s = s.cut(E.rr(2.1, 0.45, 0, E.COVER_TOP - 0.55, E.COVER_TOP + 0.5, x, y))
        s = s.cut(E.rr(0.45, 2.1, 0, E.COVER_TOP - 0.55, E.COVER_TOP + 0.5, x, y))
        all_s = s if all_s is None else all_s.union(s)
    return all_s


def make_hex_prism(cx, y0, y1, cz, flat_to_flat):
    r_circ = flat_to_flat / (3.0 ** 0.5)
    return cq.Workplane("XZ", origin=(cx, y1, cz)).polygon(6, r_circ * 2.0).extrude(y1 - y0)


def make_ports():
    x,z,bot=E.X_CABLE,E.SZ,E.Y_BOT
    gland=make_hex_prism(x,bot-6.2,bot-1.8,z,16.)
    gland=gland.union(E.along_y(x,bot-1.8,bot,z,8.2))
    gland=gland.union(E.along_y(x,bot-13.,bot-6.2,z,6.5))
    gland=gland.union(make_hex_prism(x,bot-19.,bot-13.,z,16.))
    gland=gland.union(E.along_y(x,bot-E.M12_OUT,bot-19.,z,5.1))
    gland=gland.union(E.along_y(x,bot,bot+E.M12_THREAD-1.8,z,6.))
    gland=gland.union(make_hex_prism(x,E.NUT_Y,E.NUT_Y+3.8,z,18.))
    gland=gland.cut(E.along_y(x,bot-E.M12_OUT-1,E.Y_SVC_BOT+2,z,3.2))
    x,z,top=E.X_RF,E.RF_Z,E.Y_TOP
    sma=make_hex_prism(x,top,top+2.4,z,8.)
    sma=sma.union(E.along_y(x,top+2.4,top+E.RF_OUT,z,3.15))
    sma=sma.union(E.along_y(x,E.RF_NUT-4.5,top,z,3.15))
    sma=sma.union(make_hex_prism(x,E.RF_NUT-2.4,E.RF_NUT,z,8.))
    sma=sma.union(make_hex_prism(x,top+2.6,top+5.2,z,8.))
    sma=sma.cut(E.along_y(x,top+1.5,top+12,z,2.1))
    return gland,sma


def make_pole_and_clamps():
    pole = E.along_y(0.0, E.Y_BOT - 65.0, E.Y_TOP + 65.0, E.POLE_CZ, 40.0)
    clamps = None
    cz = E.POLE_CZ
    r_in = 40.15
    t_band = 0.85
    z_slot_mid = (E.STRAP_Z0 + E.STRAP_Z1) / 2.0

    def band_profile(r_pole, z_top):
        x_exit = 23.8
        dx, dz = x_exit, z_top - cz
        d = math.hypot(dx, dz)
        ang_p = math.atan2(dz, dx)
        ang_t = math.acos(r_pole / d)
        a_r = ang_p - ang_t
        a_l = math.pi - a_r
        pts = [(-x_exit, z_top), (x_exit, z_top)]
        a_end = a_l - 2.0 * math.pi
        steps = 48
        for i in range(steps + 1):
            a = a_r + (a_end - a_r) * (i / steps)
            pts.append((r_pole * math.cos(a), cz + r_pole * math.sin(a)))
        return pts

    outer_pts = band_profile(r_in + t_band, z_slot_mid + t_band / 2.0)
    inner_pts = band_profile(r_in, z_slot_mid - t_band / 2.0)

    for sy in E.STRAP_YS:
        w_out = cq.Workplane("XZ", origin=(0, sy + 6.0, 0)).polyline(outer_pts).close().extrude(12.0)
        w_in = cq.Workplane("XZ", origin=(0, sy + 6.5, 0)).polyline(inner_pts).close().extrude(13.0)
        band = w_out.cut(w_in)
        buckle = E.rr(8.5, 13.5, 1.4, cz - 5.0, cz + 5.0, 42.8, sy)
        cl = band.union(buckle)
        clamps = cl if clamps is None else clamps.union(cl)
    return pole, clamps


def main():
    print("Building LD2450_R11 assembly parts in true assembly coordinates...")
    body,cap,plate = [cq.importers.importStep(str(E.OUT/'STEP'/f'{name}.step'))
                    for name in ('01_body','02_monolithic_cover','03_radar_partition')]
    gask = E.gasket(0.8)

    save_stl(body, "01_Body", tol=0.015, ang=0.09)
    save_stl(cap, "02_Monolithic_Cover", tol=0.012, ang=0.08)
    save_stl(plate, "03_Radar_Partition", tol=0.015, ang=0.09)
    save_stl(E.front_gasket(), "04b_Front_Gasket")
    save_stl(gask, "04_Gasket_Silicone", tol=0.015, ang=0.09)

    dc_pcb, dc_dark, dc_caps, dc_pot, dc_brass = make_lm2596s_parts()
    save_stl(dc_pcb, "05a_LM2596S_PCB")
    save_stl(dc_dark, "05b_LM2596S_IC_Inductor")
    save_stl(dc_caps, "05c_LM2596S_Capacitors")
    save_stl(dc_pot, "05d_LM2596S_Trimmer")
    save_stl(dc_brass, "05e_LM2596S_Brass")

    perf, kf_body, kf_screws = make_terminal_4p()
    save_stl(perf, "06a_Perfboard")
    save_stl(kf_body, "06b_KF301_4P_Body")
    save_stl(kf_screws, "06c_KF301_4P_Screws")

    r_pcb, r_cu, r_hdr, r_scr = make_radar_ld2450()
    save_stl(r_pcb, "07a_Radar_LD2450_PCB")
    save_stl(r_cu, "07b_Radar_LD2450_Copper")
    save_stl(r_hdr, "07c_Radar_LD2450_Header")
    save_stl(r_scr, "07d_Radar_LD2450_Screws")

    save_stl(make_cover_screws(), "08_Screws_M2x10")

    glands, sma = make_ports()
    save_stl(glands, "09a_Gland_M12")
    save_stl(sma, "09b_SMA_Bulkhead")

    pole, clamps = make_pole_and_clamps()
    save_stl(pole, "10a_Pole_D80mm", tol=0.03, ang=0.08)
    save_stl(clamps, "10b_HoseClamps_12mm", tol=0.02, ang=0.08)
    print("Done exporting R11 assembly parts.")


if __name__ == "__main__":
    main()
