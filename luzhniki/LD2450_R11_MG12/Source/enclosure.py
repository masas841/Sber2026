"""R11 stacked pod. Millimetres; Z positive toward the radome."""
from pathlib import Path
import json
import math
import os
import cadquery as cq
import trimesh

from logo_geom import extrude_logo_compound, load_omstudio_shapes

VARIANT = 'R11'
OUT = Path(__file__).resolve().parents[1]
for sub in ('STL', 'STEP', 'QA', 'Preview', 'Templates', 'FBX'):
    (OUT / sub).mkdir(parents=True, exist_ok=True)
here = Path(__file__).resolve().parent
SVG_LOGO = here / 'logo-lockup.svg'


W_BODY, H_BODY = 56., 80.
X_LEFT, X_RIGHT = -W_BODY/2, W_BODY/2
Y_BOT, Y_TOP = -H_BODY/2, H_BODY/2
REAR_FLAT, FLOOR, LEVEL, PLATE_TOP = -17., -14.6, 4.5, 7.5
M2_PILOT_R, CORE = .84, 1.65
COV_W, COV_H, COV_CX, COV_CY = W_BODY, H_BODY, 0., 0.
SVC_W, SVC_H = W_BODY-16.8, H_BODY-16.8
Y_SVC_BOT = -SVC_H/2
BX, BY = X_RIGHT-2.9, Y_TOP-2.9
BOLTS = [(x,y) for x in (-BX,0,BX) for y in (-BY,0,BY) if x or y]
# The lower centre pilot would cut the larger M12 nut pocket.
BOLTS.remove((0,-BY))
BOLTS.extend([(-12.,-BY),(12.,-BY)])
X_CABLE, SZ = 0., -6.55
NUT_Y, NUT_AF = -37.7, 18.4
M12_THREAD, M12_OUT = 8., 21.6
X_RF, RF_Z, RF_NUT, RF_OUT = 14.3, -7., 36.4, 11.2
Y_SVC_TOP = SVC_H/2
DC_W, DC_L, DC_H = 23.4, 45.4, 14.
DC_X, DC_Y, DC_Z0 = 0., 8.1, -13.
TB_W, TB_L, TB_Y = 23., 10.2, -20.6
TB_X = 0.
TB_PIN_Y, TB_Z1, TB_Z0 = TB_Y, -10.6, -9.
KF_W, KF_L, KF_H = 21.2, 10.6, 10.6
POLE_R, BRIDGE_T = 40.2, 4.6
POLE_CZ = REAR_FLAT-BRIDGE_T-POLE_R
SADDLE_W, SADDLE_LEN, SADDLE_Z_BOT = 46., 74., -27.8
STRAP_YS, STRAP_W, STRAP_Z0, STRAP_Z1 = (22.,-22.), 14.5, -20., -17.6
LUG_X, LUG_Y = -16., Y_TOP+3.5
RADAR_X, RADAR_Y, RADAR_Z = 0., 0., 15.
PCB_T = 1.30048
H = RADAR_Z + 6.2
WINDOW_T = 3.6
COVER_TOP = PLATE_TOP + 3.
M2_LENGTH = 10.
POD_W, POD_H = 39., 63.6
SEAL_T = .8
WIN_W, WIN_H, WIN_CX = 44.6, 69.2, 0.
FEEDS = [(15.8+dx,-8+dy,.88) for dx in (-1.5,1.5) for dy in (-1.5,1.5)] + [(X_RF,13.,2.48)]

def nut_slot(x,y0,y1,af,z=SZ):
    return cq.Workplane("XZ",origin=(x,y1,z)).polygon(6,2*af/math.sqrt(3)).extrude(y1-y0)


_LOGO_CACHE = None


def _get_logos():
    global _LOGO_CACHE
    if _LOGO_CACHE is None:
        _LOGO_CACHE = load_omstudio_shapes(SVG_LOGO, curve_steps=10)
    return _LOGO_CACHE


def wp(x=0, y=0, z=0):
    return cq.Workplane("XY", origin=(x, y, z))


def rr(w, h, r, z0, z1, x=0, y=0):
    a = wp(x, y, z0).box(w, h, z1 - z0, centered=(True, True, False))
    if r:
        a = a.edges("|Z").fillet(r)
    return a


def cy(x, y, r, z0, z1):
    return wp(x, y, z0).circle(r).extrude(z1 - z0)


def along_y(x, y0, y1, z, r):
    return cq.Workplane("XZ", origin=(x, y1, z)).circle(r).extrude(y1 - y0)


def along_x(y, x0, x1, z, r):
    return cq.Workplane("YZ", origin=(x0, y, z)).circle(r).extrude(x1 - x0)


def ring(w, h, r, width, z0, z1, x=0, y=0):
    return rr(w + width, h + width, r + width / 2, z0, z1, x, y).cut(
        rr(w - width, h - width, r - width / 2, z0 - 0.1, z1 + 0.1, x, y)
    )


def pole_cylinder(r=POLE_R, y0=-90.0, y1=90.0):
    return along_y(0.0, y0, y1, POLE_CZ, r)


def dc_module():
    """LM2596S DC-DC bounding envelope (45.0 x 23.0 x 14.0 mm)."""
    return rr(23.0, 45.0, 0.5, DC_Z0, DC_Z0 + DC_H, DC_X, DC_Y)


def radar_board():
    board = rr(15.,44.,.4,RADAR_Z-PCB_T,RADAR_Z)
    for k in (-1,1):
        board = board.cut(cy(k*6.76,k*21.26,1.1,RADAR_Z-2,RADAR_Z+1))
    return board


def card():
    """23.0 x 10.2 x 1.6 mm cutout from standard 2.54 mm grid perfboard (9 x 3 holes)."""
    p = rr(TB_W, TB_L, 0, TB_Z1, TB_Z0, TB_X, TB_Y)
    for i in range(-4, 5):
        for j in range(3):
            p = p.cut(cy(TB_X + 2.54 * i, TB_Y + (j - 1) * 2.54, 0.50, TB_Z1 - 0.2, TB_Z0 + 0.2))
    return p


def block():
    """2 x KF301-2P snapped into a 4-pole terminal block (VIN+, GND, TX, RX)."""
    return rr(KF_W, KF_L, 0, TB_Z0, TB_Z0 + KF_H, TB_X, TB_PIN_Y)


def gasket(h=0.8):
    """Flat 1 mm silicone frame gasket (compressed to 0.8 mm in assembly).
    Outer 45.0 x 69.0 mm (R3.8), inner 40.2 x 64.2 mm (R1.6) -> 2.4 mm uniform seal width.
    """
    return rr(45.0, 69.0, 3.8, LEVEL - 0.8, LEVEL - 0.8 + h, COV_CX, COV_CY).cut(
        rr(40.2, 64.2, 1.6, 3.0, 6.0, COV_CX, COV_CY)
    )


def _add_pole_saddle(shell, lanyard=True):
    """Monolithic Ø80 mm curved pole saddle centered at X=0 with twin clamp tunnels
    plus an offset overhead safety tether lug."""
    blk = rr(SADDLE_W, SADDLE_LEN, 2.2, SADDLE_Z_BOT, REAR_FLAT + 0.5, 0.0, 0.0)
    shell = shell.union(blk)

    if lanyard:
        lug = rr(16.0, 11.0, 3.0, REAR_FLAT, REAR_FLAT + 4.8, LUG_X, LUG_Y)
        lug = lug.cut(cy(LUG_X, Y_TOP + 5.2, 2.6, REAR_FLAT - 1.0, REAR_FLAT + 6.0))
        shell = shell.union(lug)

    # Carve exact Ø80.4 mm cylindrical pole seat
    shell = shell.cut(pole_cylinder(POLE_R, Y_BOT - 20.0, Y_TOP + 20.0))

    # Carve dual through-tunnels for 9–12 mm stainless hose clamps
    for sy in STRAP_YS:
        strap_slot = (
            cq.Workplane("XY", origin=(0.0, sy, STRAP_Z0))
            .box(SADDLE_W + 6.0, STRAP_W, STRAP_Z1 - STRAP_Z0, centered=(True, True, False))
        )
        shell = shell.cut(strap_slot)

    return shell


def make_base(saddles=True, branded=True, lanyard=True):
    shell = rr(W_BODY,H_BODY,3.8,REAR_FLAT,LEVEL).edges('<Z').fillet(.48)
    if saddles:
        shell = _add_pole_saddle(shell, lanyard=lanyard)

    shell = shell.cut(rr(SVC_W, SVC_H, 1.2, FLOOR, 10.0, COV_CX, COV_CY))
    shell = shell.cut(rr(45.6, 69.6, 4.0, LEVEL - 0.8, LEVEL + 0.1, COV_CX, COV_CY))

    # 9 x M2 tapping pilots, depth 5 mm; two flank the cable port
    for x, y in BOLTS:
        shell = shell.cut(cy(x, y, M2_PILOT_R, LEVEL - 5.0, LEVEL + 0.3))
        shell = shell.cut(
            cq.Solid.makeCone(M2_PILOT_R, 1.10, 0.35, cq.Vector(x, y, LEVEL - 0.35), cq.Vector(0, 0, 1))
        )

    # M12 bottom, SMA top. Both locknuts drop in from the open cover side.
    shell = shell.cut(along_y(X_CABLE,Y_BOT-1,Y_SVC_BOT+1,SZ,6.2))
    shell = shell.cut(nut_slot(X_CABLE,NUT_Y,-26.95,NUT_AF))
    # Full-depth insertion relief ends before the KF301 lower stop.
    shell = shell.cut(along_y(X_RF,Y_SVC_TOP-1,Y_TOP+1,RF_Z,3.3))
    shell = shell.cut(nut_slot(X_RF,Y_SVC_TOP-1.3,RF_NUT,8.4,RF_Z))
    for k in (-1,1):
        shell = shell.union(rr(2.4,DC_L-4,.15,FLOOR-.2,DC_Z0,DC_X+k*(DC_W/2-1.2),DC_Y))
        shell = shell.union(rr(1.1,DC_L-12,.15,FLOOR-.2,DC_Z0+3,DC_X+k*(DC_W/2+.55),DC_Y))
        shell = shell.union(rr(2.4,TB_L,.15,FLOOR-.2,TB_Z1,TB_X+k*(TB_W/2-1.2),TB_Y))
        shell = shell.union(rr(1.,TB_L,.15,FLOOR-.2,TB_Z0+.4,TB_X+k*(TB_W/2+.55),TB_Y))
    shell = shell.union(rr(12,.7,.12,FLOOR-.2,DC_Z0+3,DC_X,31.15))
    # A common stop between boards; keep all four lower mouths clear.
    shell = shell.union(rr(15,.65,.12,FLOOR-.2,TB_Z0-.2,0.,-15.06))
    shell = shell.union(rr(17,.8,.12,FLOOR-.2,TB_Z0-.2,TB_X,-26.25))

    if branded:
        _, lockup = _get_logos()
        z_mid_side = (REAR_FLAT + LEVEL) / 2.0  # -6.25 mm
        logo_pos_x = extrude_logo_compound(
            lockup,
            target_width=64.0,
            origin=(X_RIGHT, 0.0, z_mid_side),
            u_vec=(0.0, 1.0, 0.0),
            v_vec=(0.0, 0.0, 1.0),
            n_vec=(1.0, 0.0, 0.0),
            depth_in=0.35,
        )
        logo_neg_x = extrude_logo_compound(
            lockup,
            target_width=64.0,
            origin=(X_LEFT, 0., z_mid_side),
            u_vec=(0.0, -1.0, 0.0),
            v_vec=(0.0, 0.0, 1.0),
            n_vec=(-1.0, 0.0, 0.0),
            depth_in=0.35,
        )
        shell = shell.cut(logo_pos_x).cut(logo_neg_x)

    return shell


def front_gasket():
    """A second copy of the existing 1 mm silicone frame, compressed to .8."""
    return gasket(SEAL_T).translate((0,0,PLATE_TOP-LEVEL+SEAL_T))


def partition():
    """Full-width removable carrier. Cable feedthroughs stay with the PCB."""
    obj=rr(COV_W,COV_H,3.5,LEVEL,PLATE_TOP)
    for x,y in BOLTS:
        obj=obj.cut(cy(x,y,1.12,LEVEL-.2,PLATE_TOP+.2))
    for k in (-1,1):
        x,y = k*6.76,k*21.26
        land = cy(x,y,3.35,PLATE_TOP-.2,RADAR_Z-PCB_T).intersect(
            rr(7,12,0,PLATE_TOP-1,RADAR_Z,k*8.55,y))
        foot = rr(3.55,5.6,1.2,PLATE_TOP-.2,RADAR_Z-PCB_T,k*6.9,-k*16.8)
        obj = obj.union(land).union(foot).cut(cy(x,y,CORE/2,PLATE_TOP+1,RADAR_Z))
    # Potting from the inside of the pod, away from the rear gasket.
    for x,y,r in FEEDS:
        obj = obj.cut(cy(x,y,r,LEVEL-.1,PLATE_TOP+.1))
    obj = obj.cut(rr(7,7,.8,PLATE_TOP-.9,PLATE_TOP+.1,15.8,-8))
    obj = obj.cut(cy(X_RF,13,3.2,PLATE_TOP-.9,PLATE_TOP+.1))
    return obj


def hatch(branded=True):
    """One solid: rear-open cup, mounting flange and smooth 3.6 mm RF face."""
    obj=rr(COV_W,COV_H,3.5,PLATE_TOP,COVER_TOP).edges('>Z').fillet(.30)
    cap=rr(WIN_W,WIN_H,3.8,COVER_TOP-.3,H+WINDOW_T).edges('>Z').fillet(.32)
    obj=obj.union(cap)
    # Rear recess opens directly into the cavity: no fragile inner ledge.
    obj=obj.cut(rr(45.6,69.6,4.,PLATE_TOP-.1,PLATE_TOP+SEAL_T))
    obj=obj.cut(rr(POD_W,POD_H,1.4,PLATE_TOP-.2,H))
    for x,y in BOLTS:
        obj=obj.cut(cy(x,y,1.12,PLATE_TOP-.2,COVER_TOP+.2))
        obj=obj.cut(cq.Solid.makeCone(1.12,2.05,.93,cq.Vector(x,y,COVER_TOP-1.08),cq.Vector(0,0,1)))
        obj=obj.cut(cy(x,y,2.05,COVER_TOP-.15,COVER_TOP+.5))
    if branded:
        mark,_ = _get_logos()
        obj = obj.cut(extrude_logo_compound(mark,target_width=4.0,
            origin=(25.1,16,COVER_TOP),u_vec=(1.,0.,0.),v_vec=(0.,1.,0.),
            n_vec=(0.,0.,1.),depth_in=.30))
        for label,x,y in [('PWR + TTL',0.,-37.),('ANT',X_RF,37.)]:
            obj=obj.cut(wp(x,y,COVER_TOP-.3).text(label,2.65,.5,font='Arial',kind='bold'))
    return obj


def write_templates():
    """Export 1:1 millimeter SVG cutting templates for the 1 mm silicone gasket and perfboard."""
    ow, oh, orad = 45.0, 69.0, 3.8
    iw, ih, irad = 40.2, 64.2, 1.6
    m = 10.0
    svg_w, svg_h = ow + 2 * m, oh + 2 * m + 16.0
    gasket_svg = f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="{svg_w:.1f}mm" height="{svg_h:.1f}mm" viewBox="0 0 {svg_w:.1f} {svg_h:.1f}">
  <title>LD2450 R11 Silicone Gasket 1 mm (1:1)</title>
  <rect x="{m:.2f}" y="{m:.2f}" width="{ow:.2f}" height="{oh:.2f}" rx="{orad:.2f}" ry="{orad:.2f}" fill="none" stroke="#000" stroke-width="0.25"/>
  <rect x="{m + (ow-iw)/2:.2f}" y="{m + (oh-ih)/2:.2f}" width="{iw:.2f}" height="{ih:.2f}" rx="{irad:.2f}" ry="{irad:.2f}" fill="none" stroke="#000" stroke-width="0.25"/>
  <line x1="{m:.2f}" y1="{m + oh + 8:.2f}" x2="{m + 50:.2f}" y2="{m + oh + 8:.2f}" stroke="#000" stroke-width="0.35"/>
  <text x="{m:.2f}" y="{m + oh + 13:.2f}" font-family="Arial" font-size="3.2">50 mm check · R11 silicone 1 mm, cut 2 (45.0 x 69.0 / 40.2 x 64.2 mm)</text>
</svg>
"""
    (OUT / 'Templates' / 'Gasket_1mm.svg').write_text(gasket_svg, encoding='utf-8')

    pw, ph = TB_W, TB_L
    sw, sh = pw + 2 * m, ph + 2 * m + 14.0
    holes = []
    for i in range(9):
        for j in range(3):
            hx = m + pw / 2.0 + (i - 4) * 2.54
            hy = m + ph / 2.0 + (j - 1) * 2.54
            is_kf = (j == 1) and (i in (1, 3, 5, 7))
            col = "#d9480f" if is_kf else "#444"
            sw_h = "0.35" if is_kf else "0.18"
            holes.append(f'  <circle cx="{hx:.2f}" cy="{hy:.2f}" r="0.50" fill="none" stroke="{col}" stroke-width="{sw_h}"/>')
    perf_svg = f"""<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="{sw:.1f}mm" height="{sh:.1f}mm" viewBox="0 0 {sw:.1f} {sh:.1f}">
  <title>LD2450 R11 Perfboard 23.0 x 10.2 mm (1:1)</title>
  <rect x="{m:.2f}" y="{m:.2f}" width="{pw:.2f}" height="{ph:.2f}" fill="none" stroke="#000" stroke-width="0.25"/>
{chr(10).join(holes)}
  <text x="{m:.2f}" y="{m + ph + 7:.2f}" font-family="Arial" font-size="2.8">23.0 x 10.2 mm · 2x KF301-2P (orange: VIN+, GND, TX, RX)</text>
</svg>
"""
    (OUT / 'Templates' / 'Perfboard_23x10.2.svg').write_text(perf_svg, encoding='utf-8')


def stl(obj, path):
    assert obj.val().isValid() and len(obj.solids().vals()) == 1, path
    obj.val().exportStl(str(path), tolerance=0.015, angularTolerance=0.09, relative=False)
    m = trimesh.load_mesh(str(path), process=True)
    stats = dict(
        watertight=bool(m.is_watertight),
        winding=bool(m.is_winding_consistent),
        shells=int(m.body_count),
        volume_cm3=round(obj.val().Volume() / 1000, 3),
        bounds_mm=m.extents.round(3).tolist(),
        faces=len(m.faces),
        volume_error_pct=round(100 * abs(m.volume / obj.val().Volume() - 1), 4),
    )
    print(path.name, stats, flush=True)
    assert m.is_volume and m.body_count == 1 and stats['volume_error_pct'] < 0.25
    return stats


def overlap(a, b):
    return sum(s.Volume() for s in a.val().intersect(b.val()).Solids())


def generate():
    body = make_base(saddles=True, branded=True)
    plate=partition()
    cover=hatch()
    # Lower sample for checking ports and clamp tunnel only.
    sample = make_base(saddles=True, branded=False, lanyard=False).intersect(
        rr(80.,44.,0,-35.,8.,0.,-21.)
    )
    objs = {
        '01_body': body,
        '02_monolithic_cover': cover,
        '03_radar_partition': plate,
        '09_test': sample,
    }
    stats = {}
    for name, obj in objs.items():
        a = obj
        if name.startswith('02'):
            a = a.rotate((0, 0, 0), (1, 0, 0), 180)
        a = a.translate((0, 0, -a.val().BoundingBox().zmin))
        stats[name] = stl(a, OUT / 'STL' / (name + '.stl'))
        cq.exporters.export(obj, str(OUT / 'STEP' / (name + '.step')))
    (OUT / 'QA' / 'geometry.json').write_text(json.dumps(stats, indent=2), encoding='utf-8')

    write_templates()

    # Complete assembly with port solids is exported by assembly.py.
    cq.exporters.export(gasket(1.0), str(OUT / 'STEP' / 'Seal_flat.step'))


if __name__ == '__main__':
    generate()
