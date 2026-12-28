"""Parse OMStudio vector SVG (logo-lockup.svg) and build CadQuery 3D solids
for debossing onto planar faces of the LD2450_R3B enclosure.
"""
from pathlib import Path
import re
import xml.etree.ElementTree as ET

import cadquery as cq
from shapely.affinity import scale, translate
from shapely.geometry import Polygon
from shapely.ops import unary_union

TOKEN_RE = re.compile(r'[MmLlHhVvCcQqZz]|[-+]?(?:\d*\.\d+|\d+)(?:[eE][-+]?\d+)?')


def _parse_path_to_rings(d: str, curve_steps: int = 10) -> list[list[tuple[float, float]]]:
    tokens = TOKEN_RE.findall(d)
    i = 0
    cmd = None
    cx = cy = sx = sy = 0.0
    rings: list[list[tuple[float, float]]] = []
    cur: list[tuple[float, float]] = []

    def is_cmd(t: str) -> bool:
        return len(t) == 1 and t.isalpha()

    while i < len(tokens):
        if is_cmd(tokens[i]):
            cmd = tokens[i]
            i += 1
            if cmd in ('Z', 'z'):
                if len(cur) >= 3:
                    rings.append(cur)
                cur = []
                cx, cy = sx, sy
                continue
        if cmd in ('M', 'm'):
            x = float(tokens[i])
            y = float(tokens[i + 1])
            i += 2
            if cmd == 'm':
                x += cx
                y += cy
            if len(cur) >= 3:
                rings.append(cur)
            cx, cy = x, y
            sx, sy = x, y
            cur = [(cx, cy)]
            cmd = 'L' if cmd == 'M' else 'l'
        elif cmd in ('L', 'l'):
            x = float(tokens[i])
            y = float(tokens[i + 1])
            i += 2
            if cmd == 'l':
                x += cx
                y += cy
            cx, cy = x, y
            cur.append((cx, cy))
        elif cmd in ('H', 'h'):
            x = float(tokens[i])
            i += 1
            if cmd == 'h':
                x += cx
            cx = x
            cur.append((cx, cy))
        elif cmd in ('V', 'v'):
            y = float(tokens[i])
            i += 1
            if cmd == 'v':
                y += cy
            cy = y
            cur.append((cx, cy))
        elif cmd in ('C', 'c'):
            x1, y1, x2, y2, x, y = (float(tokens[i + k]) for k in range(6))
            i += 6
            if cmd == 'c':
                x1 += cx
                y1 += cy
                x2 += cx
                y2 += cy
                x += cx
                y += cy
            p0 = (cx, cy)
            for s in range(1, curve_steps + 1):
                t = s / curve_steps
                u = 1.0 - t
                cur.append((
                    u**3 * p0[0] + 3 * u**2 * t * x1 + 3 * u * t**2 * x2 + t**3 * x,
                    u**3 * p0[1] + 3 * u**2 * t * y1 + 3 * u * t**2 * y2 + t**3 * y,
                ))
            cx, cy = x, y
        elif cmd in ('Q', 'q'):
            x1, y1, x, y = (float(tokens[i + k]) for k in range(4))
            i += 4
            if cmd == 'q':
                x1 += cx
                y1 += cy
                x += cx
                y += cy
            p0 = (cx, cy)
            for s in range(1, curve_steps + 1):
                t = s / curve_steps
                u = 1.0 - t
                cur.append((
                    u**2 * p0[0] + 2 * u * t * x1 + t**2 * x,
                    u**2 * p0[1] + 2 * u * t * y1 + t**2 * y,
                ))
            cx, cy = x, y
        else:
            raise ValueError(f'Unsupported SVG path command: {cmd}')
    if len(cur) >= 3:
        rings.append(cur)
    return rings


def _rings_to_shape(rings: list[list[tuple[float, float]]]):
    polys = []
    for r in rings:
        p = Polygon(r)
        if not p.is_valid:
            p = p.buffer(0)
        if not p.is_empty and p.area > 1e-6:
            polys.append(p)
    polys.sort(key=lambda g: g.area, reverse=True)
    res = None
    for p in polys:
        res = p if res is None else res.symmetric_difference(p)
    return res


def _apply_transform(geom, tr_str: str):
    ops = re.findall(r'(translate|scale)\(([^)]+)\)', tr_str)
    g = geom
    for op, args in reversed(ops):
        nums = [float(x) for x in re.split(r'[\s,]+', args.strip()) if x]
        if op == 'translate':
            g = translate(g, xoff=nums[0], yoff=nums[1] if len(nums) > 1 else 0.0)
        elif op == 'scale':
            g = scale(g, xfact=nums[0], yfact=nums[1] if len(nums) > 1 else nums[0], origin=(0, 0))
    return g


def load_omstudio_shapes(svg_path: Path, curve_steps: int = 10):
    """Returns centered Shapely geometries (mark, full_lockup) with +Y up."""
    root = ET.fromstring(svg_path.read_text(encoding='utf-8'))
    ns = {'svg': 'http://www.w3.org/2000/svg'}
    groups = root.findall('svg:g', ns)
    group_geoms = []
    for g_el in groups:
        tr = g_el.attrib.get('transform', '')
        parts = []
        for p_el in g_el.findall('svg:path', ns):
            sh = _rings_to_shape(_parse_path_to_rings(p_el.attrib['d'], curve_steps=curve_steps))
            if sh is not None:
                parts.append(sh)
        merged = _apply_transform(unary_union(parts), tr)
        merged = scale(merged, xfact=1.0, yfact=-1.0, origin=(0, 0))
        group_geoms.append(merged)

    def center(g):
        x0, y0, x1, y1 = g.bounds
        return translate(g, xoff=-(x0 + x1) / 2.0, yoff=-(y0 + y1) / 2.0)

    mark = center(group_geoms[0])
    lockup = center(unary_union(group_geoms))
    return mark, lockup


def _ring_to_wire(coords, origin, u_vec, v_vec) -> cq.Wire:
    pts = list(coords)
    # Remove duplicate closing point and tiny segments
    clean = []
    for x, y in pts[:-1]:
        if not clean or (x - clean[-1][0]) ** 2 + (y - clean[-1][1]) ** 2 > 1e-8:
            clean.append((x, y))
    if len(clean) >= 2 and (clean[0][0] - clean[-1][0]) ** 2 + (clean[0][1] - clean[-1][1]) ** 2 <= 1e-8:
        clean.pop()
    vecs = [
        cq.Vector(
            origin[0] + x * u_vec[0] + y * v_vec[0],
            origin[1] + x * u_vec[1] + y * v_vec[1],
            origin[2] + x * u_vec[2] + y * v_vec[2],
        )
        for x, y in clean
    ]
    edges = [cq.Edge.makeLine(vecs[i], vecs[(i + 1) % len(vecs)]) for i in range(len(vecs))]
    return cq.Wire.assembleEdges(edges)


def extrude_logo_compound(
    geom,
    target_width: float,
    origin: tuple[float, float, float],
    u_vec: tuple[float, float, float],
    v_vec: tuple[float, float, float],
    n_vec: tuple[float, float, float],
    depth_in: float,
    overcut: float = 0.12,
) -> cq.Compound:
    """Build a CadQuery Compound of extruded solids for boolean cutting into a face.

    `origin` lies on the target outer face, `u_vec` points right, `v_vec` points up,
    `n_vec = u_vec x v_vec` points outward from the solid.
    The tool extends from `-depth_in * n_vec` to `+overcut * n_vec`.
    """
    x0, y0, x1, y1 = geom.bounds
    k = target_width / (x1 - x0)
    scaled = scale(geom, xfact=k, yfact=k, origin=(0, 0))
    # Simplify slightly to avoid degenerate micro-edges in OCCT
    scaled = scaled.simplify(0.008, preserve_topology=True)
    if not scaled.is_valid:
        scaled = scaled.buffer(0)

    base_origin = (
        origin[0] - depth_in * n_vec[0],
        origin[1] - depth_in * n_vec[1],
        origin[2] - depth_in * n_vec[2],
    )
    extrude_vec = cq.Vector(
        (depth_in + overcut) * n_vec[0],
        (depth_in + overcut) * n_vec[1],
        (depth_in + overcut) * n_vec[2],
    )

    polys = [scaled] if scaled.geom_type == 'Polygon' else list(scaled.geoms)
    solids = []
    for poly in polys:
        if poly.area < 1e-4:
            continue
        outer = _ring_to_wire(poly.exterior.coords, base_origin, u_vec, v_vec)
        holes = [_ring_to_wire(h.coords, base_origin, u_vec, v_vec) for h in poly.interiors]
        face = cq.Face.makeFromWires(outer, holes)
        solids.append(cq.Solid.extrudeLinear(face, extrude_vec))
    return cq.Compound.makeCompound(solids)
