#!/usr/bin/env python3
"""
build_car.py — 程序化跑車建模腳本（Blender 4.5 LTS，headless 可執行）。

用法（GitHub Actions 或本機）：
    blender --background --factory-startup --python build_car.py -- --out out

輸出（--out 目錄）：
    car.glb          車輛模型（只含車，不含攝影棚、燈光、地板）
    car.blend        完整 .blend（含攝影棚與燈光，可再編輯）
    car_hero.png     前 3/4 展示渲染
    car_rear.png     後 3/4 展示渲染
    car_side.png     車側展示渲染
    stats.json       三角面、尺寸、材質等統計

全部程序化產生（不使用外部圖檔／模型）；固定 --paint 顏色可換車色。
"""
import bpy
import bmesh
import math
import sys
import os
import json
import time
import argparse
from mathutils import Vector, Matrix, Euler

# ── 參數 ────────────────────────────────────────────────────────────────────
def parse_args():
    argv = sys.argv
    args = argv[argv.index('--') + 1:] if '--' in argv else []
    p = argparse.ArgumentParser()
    p.add_argument('--out', default='out')
    p.add_argument('--paint', default='#1b3f8c', help='車漆 sRGB hex（例如 #1b3f8c）')
    p.add_argument('--samples', type=int, default=40)
    p.add_argument('--res', default='960x600')
    p.add_argument('--no-render', action='store_true')
    return p.parse_args(args)


# ── 色彩 ────────────────────────────────────────────────────────────────────
def srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def hex_linear(h):
    h = h.strip().lstrip('#')
    if len(h) == 3:
        h = ''.join(ch * 2 for ch in h)
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    return (srgb_to_linear(r), srgb_to_linear(g), srgb_to_linear(b), 1.0)


# ── 材質 ────────────────────────────────────────────────────────────────────
def make_mat(name, base=(0.5, 0.5, 0.5, 1.0), metallic=0.0, roughness=0.5,
             coat=0.0, coat_rough=0.03, emission=None, emission_strength=0.0,
             ior=1.45, culling=True):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    bsdf = m.node_tree.nodes.get('Principled BSDF')

    def sset(key, val):
        if bsdf is not None and key in bsdf.inputs:
            bsdf.inputs[key].default_value = val

    sset('Base Color', base)
    sset('Metallic', metallic)
    sset('Roughness', roughness)
    sset('IOR', ior)
    sset('Coat Weight', coat)
    sset('Coat Roughness', coat_rough)
    if emission is not None:
        sset('Emission Color', emission)
        sset('Emission Strength', emission_strength)
    try:
        m.use_backface_culling = culling
    except Exception:
        pass
    return m


# ── 基本網格工具 ─────────────────────────────────────────────────────────────
class MeshBuf:
    """累積多個基本體成單一網格（含每面材質索引）。"""

    def __init__(self):
        self.v = []
        self.f = []
        self.fm = []

    def add(self, verts, faces, mat_index=0, xform=None):
        base = len(self.v)
        for p in verts:
            p = Vector(p)
            if xform is not None:
                p = xform @ p
            self.v.append(p)
        for face in faces:
            self.f.append(tuple(base + i for i in face))
            self.fm.append(mat_index)


def mark_sharp_edges(me, angle_deg):
    bm = bmesh.new()
    bm.from_mesh(me)
    thr = math.radians(angle_deg)
    for e in bm.edges:
        if len(e.link_faces) == 2:
            try:
                if e.calc_face_angle() > thr:
                    e.smooth = False
            except ValueError:
                pass
        else:
            e.smooth = False
    bm.to_mesh(me)
    bm.free()


def new_obj(name, verts, faces, mats, face_mats=None, smooth=True,
            sharp_angle=None, parent=None, collection=None, recalc=True,
            bevel=None):
    me = bpy.data.meshes.new(name + 'Mesh')
    me.from_pydata([tuple(v) for v in verts], [], [tuple(f) for f in faces])
    me.validate()
    if not isinstance(mats, (list, tuple)):
        mats = [mats]
    for m in mats:
        me.materials.append(m)
    if face_mats is not None:
        for p, mi in zip(me.polygons, face_mats):
            p.material_index = mi
    for p in me.polygons:
        p.use_smooth = smooth
    if recalc:
        bm = bmesh.new()
        bm.from_mesh(me)
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
        bm.to_mesh(me)
        bm.free()
    if sharp_angle is not None:
        mark_sharp_edges(me, sharp_angle)
    me.update()
    ob = bpy.data.objects.new(name, me)
    (collection or bpy.context.scene.collection).objects.link(ob)
    if parent is not None:
        ob.parent = parent
    if bevel is not None:
        add_bevel(ob, *bevel)
    return ob


def add_bevel(ob, width=0.006, segments=2, angle=40.0):
    md = ob.modifiers.new('Bevel', 'BEVEL')
    md.width = width
    md.segments = segments
    md.limit_method = 'ANGLE'
    md.angle_limit = math.radians(angle)


def apply_modifiers(ob):
    dg = bpy.context.evaluated_depsgraph_get()
    ev = ob.evaluated_get(dg)
    new_me = bpy.data.meshes.new_from_object(ev, preserve_all_data_layers=True, depsgraph=dg)
    old = ob.data
    ob.modifiers.clear()
    ob.data = new_me
    if old.users == 0:
        bpy.data.meshes.remove(old)


def xform(loc=(0, 0, 0), rot=(0, 0, 0), scale=(1, 1, 1)):
    return (Matrix.Translation(Vector(loc)) @
            Euler(rot, 'XYZ').to_matrix().to_4x4() @
            Matrix.Diagonal((scale[0], scale[1], scale[2], 1.0)))


# ── 基本幾何資料 ─────────────────────────────────────────────────────────────
def box_data(sx, sy, sz):
    x, y, z = sx * 0.5, sy * 0.5, sz * 0.5
    v = [(-x, -y, -z), (x, -y, -z), (x, y, -z), (-x, y, -z),
         (-x, -y, z), (x, -y, z), (x, y, z), (-x, y, z)]
    f = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4),
         (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    return v, f


def cyl_x_data(x0, x1, radius, segs=24, cy=0.0, cz=0.0):
    v = []
    f = []
    for x in (x0, x1):
        for i in range(segs):
            a = 2.0 * math.pi * i / segs
            v.append((x, cy + math.cos(a) * radius, cz + math.sin(a) * radius))
    for i in range(segs):
        i1 = (i + 1) % segs
        f.append((i, i1, segs + i1, segs + i))
    f.append(tuple(range(segs - 1, -1, -1)))
    f.append(tuple(range(segs, 2 * segs)))
    return v, f


def cyl_z_data(radius, z0, z1, segs=16):
    v = []
    f = []
    for z in (z0, z1):
        for i in range(segs):
            a = 2.0 * math.pi * i / segs
            v.append((math.cos(a) * radius, math.sin(a) * radius, z))
    for i in range(segs):
        i1 = (i + 1) % segs
        f.append((i, i1, segs + i1, segs + i))
    f.append(tuple(range(segs - 1, -1, -1)))
    f.append(tuple(range(segs, 2 * segs)))
    return v, f


def prism_data(outline, depth, plane='XZ'):
    """2D 多邊形擠出成封閉稜柱；端面用三角扇（避免大 ngon 在倒角後產生扇狀陰影）。"""
    n = len(outline)
    v = []
    for d in (-depth * 0.5, depth * 0.5):
        for (a, b) in outline:
            if plane == 'XZ':
                v.append((a, d, b))
            elif plane == 'XY':
                v.append((a, b, d))
            else:
                v.append((d, a, b))
    f = []
    if n <= 4:
        f.append(tuple(range(n - 1, -1, -1)))
        f.append(tuple(range(n, 2 * n)))
    else:
        ca = len(v)
        if plane == 'XZ':
            v.append((sum(p[0] for p in outline) / n, -depth * 0.5, sum(p[1] for p in outline) / n))
        elif plane == 'XY':
            v.append((sum(p[0] for p in outline) / n, sum(p[1] for p in outline) / n, -depth * 0.5))
        else:
            v.append((-depth * 0.5, sum(p[0] for p in outline) / n, sum(p[1] for p in outline) / n))
        cb = len(v)
        if plane == 'XZ':
            v.append((sum(p[0] for p in outline) / n, depth * 0.5, sum(p[1] for p in outline) / n))
        elif plane == 'XY':
            v.append((sum(p[0] for p in outline) / n, sum(p[1] for p in outline) / n, depth * 0.5))
        else:
            v.append((depth * 0.5, sum(p[0] for p in outline) / n, sum(p[1] for p in outline) / n))
        for i in range(n):
            i1 = (i + 1) % n
            f.append((ca, i1, i))
            f.append((cb, n + i, n + i1))
    for i in range(n):
        i1 = (i + 1) % n
        f.append((i, i1, n + i1, n + i))
    return v, f


def revolve_x_data(profile, segs=28):
    """(x, r) 封閉截面繞 X 軸旋轉成環狀實體（輪胎等）。"""
    m = len(profile)
    v = []
    f = []
    for s in range(segs):
        a = 2.0 * math.pi * s / segs
        ca, sa = math.cos(a), math.sin(a)
        for (x, r) in profile:
            v.append((x, ca * r, sa * r))
    for s in range(segs):
        s1 = (s + 1) % segs
        for k in range(m):
            k1 = (k + 1) % m
            f.append((s * m + k, s * m + k1, s1 * m + k1, s1 * m + k))
    return v, f


def sweep_tube_data(points, radius, sides=8, closed_path=False, caps=True, ref=(1, 0, 0)):
    """沿折線掃描圓管（用於輪拱飾條、窗框飾條）。"""
    pts = [Vector(p) for p in points]
    n = len(pts)
    v = []
    f = []
    refv = Vector(ref)
    rings = []
    for i in range(n):
        if closed_path:
            t = (pts[(i + 1) % n] - pts[(i - 1) % n])
        else:
            if i == 0:
                t = pts[1] - pts[0]
            elif i == n - 1:
                t = pts[-1] - pts[-2]
            else:
                t = pts[i + 1] - pts[i - 1]
        if t.length < 1e-9:
            t = Vector((0, 1, 0))
        t.normalize()
        u = refv - t * refv.dot(t)
        if u.length < 1e-4:
            alt = Vector((0, 1, 0)) if abs(t.y) < 0.9 else Vector((1, 0, 0))
            u = alt - t * alt.dot(t)
        u.normalize()
        w = t.cross(u)
        w.normalize()
        ring = []
        for s in range(sides):
            a = 2.0 * math.pi * s / sides
            ring.append(pts[i] + u * (math.cos(a) * radius) + w * (math.sin(a) * radius))
        rings.append(ring)
    for ring in rings:
        v.extend(ring)
    segs = n if closed_path else n - 1
    for i in range(segs):
        i1 = (i + 1) % n
        for s in range(sides):
            s1 = (s + 1) % sides
            f.append((i * sides + s, i * sides + s1, i1 * sides + s1, i1 * sides + s))
    if caps and not closed_path:
        c0 = len(v)
        v.append(pts[0])
        for s in range(sides):
            f.append((c0, (s + 1) % sides, s))
        c1 = len(v)
        v.append(pts[-1])
        base = (n - 1) * sides
        for s in range(sides):
            f.append((c1, base + s, base + (s + 1) % sides))
    return v, f


def loft_rings(rings, close_start=True, close_end=True):
    n = len(rings[0])
    v = []
    f = []
    for r in rings:
        v.extend(r)
    for i in range(len(rings) - 1):
        a = i * n
        b = (i + 1) * n
        for k in range(n):
            k1 = (k + 1) % n
            f.append((a + k, a + k1, b + k1, b + k))
    if close_start:
        c = len(v)
        v.append(sum(rings[0], Vector()) / n)
        for k in range(n):
            k1 = (k + 1) % n
            f.append((c, k1, k))
    if close_end:
        c = len(v)
        v.append(sum(rings[-1], Vector()) / n)
        base = (len(rings) - 1) * n
        for k in range(n):
            k1 = (k + 1) % n
            f.append((c, base + k, base + k1))
    return v, f


# ── 車身截面 ────────────────────────────────────────────────────────────────
def sring(y, half_w, z_b, z_t, npts=28, p_top=3.4, p_bot=4.8, top_scale=1.0):
    """超橢圓截面（上半 p_top、下半 p_bot；top_scale 讓上半變窄 → 車頂內收）。"""
    zc = 0.5 * (z_b + z_t)
    hh = 0.5 * (z_t - z_b)
    pts = []
    for k in range(npts):
        t = 2.0 * math.pi * k / npts
        c = math.cos(t)
        s = math.sin(t)
        p = p_top if s >= 0 else p_bot
        e = 2.0 / p
        ux = math.copysign(abs(c) ** e, c) if c != 0 else 0.0
        uz = math.copysign(abs(s) ** e, s) if s != 0 else 0.0
        f = 1.0 + (top_scale - 1.0) * (uz + 1.0) * 0.5
        pts.append(Vector((ux * half_w * f, y, zc + uz * hh)))
    return pts


def interp_keys(keys, y):
    """keys: [(y, a, b, ...)] 依 y 降冪排列；線性插值回傳 (a, b, ...)。"""
    if y >= keys[0][0]:
        return keys[0][1:]
    if y <= keys[-1][0]:
        return keys[-1][1:]
    for i in range(len(keys) - 1):
        y0, y1 = keys[i][0], keys[i + 1][0]
        if y0 >= y >= y1:
            t = (y0 - y) / (y0 - y1) if y0 != y1 else 0.0
            t = t * t * (3 - 2 * t)
            return tuple(keys[i][j] + (keys[i + 1][j] - keys[i][j]) * t for j in range(1, len(keys[i])))
    return keys[-1][1:]


# 車身下段（鑰匙點：y, 半寬, 底高, 頂高）
BODY_KEYS = [
    (2.27, 0.30, 0.42, 0.50),
    (2.22, 0.62, 0.26, 0.585),
    (2.08, 0.84, 0.19, 0.66),
    (1.82, 0.93, 0.165, 0.73),
    (1.42, 0.975, 0.16, 0.795),
    (1.00, 0.965, 0.16, 0.825),
    (0.72, 0.955, 0.16, 0.84),
    (0.30, 0.945, 0.16, 0.845),
    (-0.20, 0.95, 0.16, 0.855),
    (-0.75, 0.96, 0.16, 0.87),
    (-1.33, 0.985, 0.16, 0.90),
    (-1.75, 0.965, 0.17, 0.92),
    (-2.05, 0.925, 0.22, 0.94),
    (-2.22, 0.84, 0.30, 0.905),
    (-2.27, 0.66, 0.40, 0.84),
]

# 座艙（鑰匙點：y, 底部半寬, 頂高；底部固定 0.80 沉入車身）
CABIN_KEYS = [
    (0.86, 0.80, 0.84),
    (0.55, 0.80, 0.99),
    (0.25, 0.80, 1.13),
    (-0.05, 0.79, 1.215),
    (-0.35, 0.78, 1.235),
    (-0.65, 0.77, 1.21),
    (-0.95, 0.76, 1.13),
    (-1.25, 0.74, 1.00),
    (-1.50, 0.70, 0.90),
    (-1.62, 0.64, 0.86),
]
CABIN_ZB = 0.80
CABIN_TOP_SCALE = 0.70

WHEEL_R = 0.36          # 輪胎半徑
RIM_R = 0.255           # 輪圈半徑
AXLE_F = 1.42
AXLE_R = -1.33
WHEEL_X = 0.85          # 輪心 |x|
ARCH_R = 0.415          # 輪拱切口半徑（細分後內縮成約 0.39；頂端不切穿前葉子板）

BODY_NPTS = 32
BODY_P_TOP = 3.0
BODY_P_BOT = 3.6


def body_surface_x(y, z):
    """車身下段某 (y, z) 的表面 |x|（供飾條、頭燈、後視鏡貼合）。"""
    w, zb, zt = interp_keys(BODY_KEYS, y)
    zc = 0.5 * (zb + zt)
    hh = max(1e-4, 0.5 * (zt - zb))
    uz = max(-0.999, min(0.999, (z - zc) / hh))
    p = BODY_P_TOP if uz >= 0 else BODY_P_BOT
    s_abs = min(1.0, abs(uz) ** (p * 0.5))
    c_abs = math.sqrt(max(0.0, 1.0 - s_abs * s_abs))
    ux = c_abs ** (2.0 / p)
    return ux * w


def surface_band_data(sgn, y0, y1, z0, z1, off_out, off_in, nseg=10):
    """貼合車身表面（x = body_surface_x）的薄帶封閉實體；供頭燈／燈殼使用。"""
    rings = []
    for i in range(nseg + 1):
        y = y0 + (y1 - y0) * i / nseg
        x0 = body_surface_x(y, z0)
        x1 = body_surface_x(y, z1)
        rings.append([
            Vector((sgn * (x0 + off_out), y, z0)),
            Vector((sgn * (x1 + off_out), y, z1)),
            Vector((sgn * (x1 + off_in), y, z1)),
            Vector((sgn * (x0 + off_in), y, z0)),
        ])
    verts = [p for r in rings for p in r]
    faces = []
    for i in range(nseg):
        a = i * 4
        b = (i + 1) * 4
        for k in range(4):
            k1 = (k + 1) % 4
            faces.append((a + k, a + k1, b + k1, b + k))
    faces.append((0, 1, 2, 3))
    base = nseg * 4
    faces.append((base + 3, base + 2, base + 1, base))
    return verts, faces


# ── 建構車輛 ────────────────────────────────────────────────────────────────
def build_car(mats, collection, root):
    # 1) 車身下段（放樣 → 布林輪拱 → 細分 → 自動銳邊）
    body_rng_y = [2.27 - i * (4.54 / 22) for i in range(23)]
    rings = []
    for y in body_rng_y:
        w, zb, zt = interp_keys(BODY_KEYS, y)
        rings.append(sring(y, w, zb, zt, npts=BODY_NPTS, p_top=BODY_P_TOP, p_bot=BODY_P_BOT))
    bv, bf = loft_rings(rings)
    body = new_obj('body', bv, bf, [mats['paint'], mats['dark']], smooth=True,
                   parent=root, collection=collection, recalc=True)

    # 輪拱切口（四顆橫向圓柱，只切兩側 0.50–1.30）；先切再細分，切口會被平滑成圓弧
    cut_buf = MeshBuf()
    for yc in (AXLE_F, AXLE_R):
        for sgn in (-1.0, 1.0):
            xa, xb = sorted((sgn * 0.50, sgn * 1.30))
            cv, cf = cyl_x_data(xa, xb, ARCH_R, segs=40, cy=yc, cz=WHEEL_R)
            cut_buf.add(cv, cf, 0)
    cutter = new_obj('arch_cutter', cut_buf.v, cut_buf.f, mats['dark'], smooth=False,
                     parent=None, collection=collection, recalc=True)
    bool_md = body.modifiers.new('ArchCut', 'BOOLEAN')
    bool_md.operation = 'DIFFERENCE'
    bool_md.solver = 'EXACT'
    try:
        bool_md.material_mode = 'INDEX'
    except Exception:
        pass
    bool_md.object = cutter
    apply_modifiers(body)
    try:
        bpy.data.objects.remove(cutter, do_unlink=True)
    except Exception:
        pass

    sub = body.modifiers.new('Subsurf', 'SUBSURF')
    sub.levels = 1
    sub.render_levels = 1
    apply_modifiers(body)

    # 輪拱內壁（圓柱壁與內側壁）全改深色材質、切邊設銳利角度
    me = body.data
    for p in me.polygons:
        c = p.center
        if abs(c.x) > 0.455 and abs(c.x) < 1.32:
            for yc in (AXLE_F, AXLE_R):
                if math.hypot(c.y - yc, c.z - WHEEL_R) < ARCH_R + 0.015:
                    p.material_index = 1
                    break
    for p in me.polygons:
        p.use_smooth = True
    mark_sharp_edges(me, 46.0)
    me.update()

    # 2) 座艙玻璃罩（放樣 → 屋頂面指定車漆 → 細分）
    cab_ys = [k[0] for k in CABIN_KEYS]
    cab_lines = []
    for i in range(len(cab_ys) - 1):
        y0, y1 = cab_ys[i], cab_ys[i + 1]
        steps = 3
        for s in range(steps):
            cab_lines.append(y0 + (y1 - y0) * (s / steps))
    cab_lines.append(cab_ys[-1])
    cab_rings = []
    for y in cab_lines:
        w, zt = interp_keys(CABIN_KEYS, y)
        cab_rings.append(sring(y, w, CABIN_ZB, zt, npts=32, p_top=3.1, p_bot=3.6,
                               top_scale=CABIN_TOP_SCALE))
    cverts, cfaces = loft_rings(cab_rings)
    cface_mats = []
    npts = 32
    for i in range(len(cab_rings) - 1):
        ya, yb = cab_lines[i], cab_lines[i + 1]
        for k in range(npts):
            p0 = cab_rings[i][k]
            p1 = cab_rings[i][(k + 1) % npts]
            p2 = cab_rings[i + 1][(k + 1) % npts]
            p3 = cab_rings[i + 1][k]
            cy = 0.25 * (p0.y + p1.y + p2.y + p3.y)
            cz = 0.25 * (p0.z + p1.z + p2.z + p3.z)
            _, zt_c = interp_keys(CABIN_KEYS, cy)
            is_roof = (-1.08 < cy < 0.12) and (cz > CABIN_ZB + 0.78 * (zt_c - CABIN_ZB))
            cface_mats.append(1 if is_roof else 0)
    # 端蓋也給玻璃
    cab_face_count_loft = (len(cab_rings) - 1) * npts
    total_cab_faces = len(cfaces)
    while len(cface_mats) < cab_face_count_loft:
        cface_mats.append(0)
    cface_mats = cface_mats[:cab_face_count_loft]
    cface_mats += [0] * (total_cab_faces - len(cface_mats))
    cabin = new_obj('greenhouse', cverts, cfaces, [mats['glass'], mats['paint']],
                    face_mats=cface_mats, smooth=True, parent=root, collection=collection,
                    recalc=True)
    sub2 = cabin.modifiers.new('Subsurf', 'SUBSURF')
    sub2.levels = 1
    sub2.render_levels = 1
    apply_modifiers(cabin)
    mark_sharp_edges(cabin.data, 55.0)

    # 3) 車頭：貼合車身表面的細長 LED 燈帶（含深色燈殼）、前進氣口、前下擾流
    for sgn in (-1.0, 1.0):
        bz_v, bz_f = surface_band_data(sgn, 1.920, 2.105, 0.570, 0.642, 0.0035, -0.004, 10)
        new_obj('headlight_bezel_' + ('R' if sgn > 0 else 'L'), bz_v, bz_f, mats['dark'],
                smooth=False, parent=root, collection=collection, recalc=True)
        lt_v, lt_f = surface_band_data(sgn, 1.955, 2.075, 0.598, 0.612, 0.0075, -0.001, 9)
        new_obj('headlight_' + ('R' if sgn > 0 else 'L'), lt_v, lt_f, mats['headlight'],
                smooth=False, parent=root, collection=collection, recalc=True)
        sg_v, sg_f = surface_band_data(sgn, 1.885, 1.945, 0.592, 0.612, 0.0065, -0.001, 3)
        new_obj('turn_signal_' + ('R' if sgn > 0 else 'L'), sg_v, sg_f, mats['taillight'],
                smooth=False, parent=root, collection=collection, recalc=True)

    intake = MeshBuf()
    iv, ifc = prism_data([(-0.50, 0.285), (0.50, 0.285), (0.62, 0.405), (-0.62, 0.405)], 0.07, plane='XZ')
    intake.add(iv, ifc, 0, xform((0.0, 2.20, 0.0)))
    new_obj('front_intake', intake.v, intake.f, mats['dark'], smooth=False, parent=root,
            collection=collection, recalc=True, bevel=(0.012, 2))
    splitter = MeshBuf()
    sv, sf = box_data(1.44, 0.11, 0.026)
    splitter.add(sv, sf, 0, xform((0.0, 2.155, 0.166)))
    new_obj('front_splitter', splitter.v, splitter.f, mats['carbon'], smooth=False,
            parent=root, collection=collection, recalc=True, bevel=(0.010, 2))

    # 5) 車尾：平面尾門板（Kamm tail）、貫穿尾燈、鴨尾、後下擾流
    def rounded_rect(hw, hh, r, seg=5):
        pts = []
        corners = [(hw - r, hh - r, 0.0), (-(hw - r), hh - r, 0.5 * math.pi),
                   (-(hw - r), -(hh - r), math.pi), (hw - r, -(hh - r), 1.5 * math.pi)]
        for cx, cz, a0 in corners:
            for i in range(seg + 1):
                a = a0 + (0.5 * math.pi) * i / seg
                pts.append((cx + math.cos(a) * r, cz + math.sin(a) * r))
        return pts

    tail_panel = MeshBuf()
    tp_v, tp_f = prism_data(rounded_rect(0.79, 0.30, 0.13), 0.10, plane='XZ')
    tail_panel.add(tp_v, tp_f, 0, xform((0.0, -2.195, 0.595)))
    new_obj('rear_panel', tail_panel.v, tail_panel.f, mats['paint'], smooth=False,
            parent=root, collection=collection, recalc=True, bevel=(0.024, 2))
    tail = MeshBuf()
    tv, tf = box_data(1.08, 0.026, 0.040)
    tail.add(tv, tf, 0, xform((0.0, -2.253, 0.780)))
    for sgn in (-1.0, 1.0):
        wv, wf = box_data(0.16, 0.022, 0.034)
        tail.add(wv, wf, 0, xform((sgn * 0.585, -2.234, 0.780), (0.0, 0.0, sgn * 0.38)))
    new_obj('tail_light', tail.v, tail.f, mats['taillight'], smooth=False, parent=root,
            collection=collection, recalc=True, bevel=(0.006, 2))
    tail_housing = MeshBuf()
    hv, hf = box_data(1.14, 0.016, 0.064)
    tail_housing.add(hv, hf, 0, xform((0.0, -2.246, 0.778)))
    new_obj('tail_housing', tail_housing.v, tail_housing.f, mats['dark'], smooth=False,
            parent=root, collection=collection, recalc=True, bevel=(0.008, 2))
    plate = MeshBuf()
    pv2, pf2 = box_data(0.40, 0.014, 0.095)
    plate.add(pv2, pf2, 0, xform((0.0, -2.253, 0.545)))
    new_obj('plate', plate.v, plate.f, mats['chrome'], smooth=False, parent=root,
            collection=collection, recalc=True, bevel=(0.006, 2))
    spoiler = MeshBuf()
    spv, spf = box_data(1.18, 0.11, 0.020)
    spoiler.add(spv, spf, 0, xform((0.0, -2.115, 0.944), (math.radians(-6.0), 0.0, 0.0)))
    new_obj('ducktail', spoiler.v, spoiler.f, mats['carbon'], smooth=False, parent=root,
            collection=collection, recalc=True, bevel=(0.008, 2))
    diff = MeshBuf()
    dv, df = box_data(1.30, 0.20, 0.030)
    diff.add(dv, df, 0, xform((0.0, -2.200, 0.285), (math.radians(-12.0), 0.0, 0.0)))
    for i in range(4):
        fv, ff = box_data(0.022, 0.15, 0.065)
        diff.add(fv, ff, 0, xform((-0.36 + i * 0.24, -2.215, 0.245), (math.radians(-12.0), 0.0, 0.0)))
    new_obj('rear_diffuser', diff.v, diff.f, mats['carbon'], smooth=False, parent=root,
            collection=collection, recalc=True, bevel=(0.006, 2))

    # 6) 後視鏡、側裙、底盤
    for sgn in (-1.0, 1.0):
        bx = body_surface_x(0.64, 0.845)
        m = MeshBuf()
        pv, pf = box_data(0.125, 0.075, 0.050)
        m.add(pv, pf, 0, xform((sgn * (bx + 0.070), 0.640, 0.905), (0.0, sgn * -0.10, sgn * 0.22)))
        mv, mf = box_data(0.085, 0.030, 0.020)
        m.add(mv, mf, 0, xform((sgn * (bx + 0.018), 0.655, 0.862), (0.0, 0.0, sgn * 0.35)))
        new_obj('mirror_' + ('R' if sgn > 0 else 'L'), m.v, m.f, mats['paint'], smooth=False,
                parent=root, collection=collection, recalc=True, bevel=(0.014, 2))
        gm = MeshBuf()
        gv, gf = box_data(0.098, 0.010, 0.036)
        gm.add(gv, gf, 0, xform((sgn * (bx + 0.074), 0.600, 0.905), (0.0, 0.0, sgn * 0.22)))
        new_obj('mirror_glass_' + ('R' if sgn > 0 else 'L'), gm.v, gm.f, mats['chrome'],
                smooth=False, parent=root, collection=collection, recalc=True, bevel=(0.004, 1))
        skirt = MeshBuf()
        skv, skf = box_data(0.042, 1.82, 0.050)
        skirt.add(skv, skf, 0, xform((sgn * 0.950, 0.02, 0.148)))
        new_obj('skirt_' + ('R' if sgn > 0 else 'L'), skirt.v, skirt.f, mats['carbon'],
                smooth=False, parent=root, collection=collection, recalc=True, bevel=(0.011, 2))

    ub = MeshBuf()
    uv, uf = box_data(1.58, 3.85, 0.05)
    ub.add(uv, uf, 0, xform((0.0, 0.0, 0.155)))
    new_obj('underbody', ub.v, ub.f, mats['dark'], smooth=False, parent=root,
            collection=collection, recalc=True)

    # 7) 車輪（單一網格、共用 mesh 資料，四輪各一物件）
    wheel_objs = []
    wheel_me = build_wheel_mesh(mats)
    for i, (sx, sy) in enumerate(((-1, 1), (1, 1), (-1, -1), (1, -1))):
        ob = bpy.data.objects.new('wheel_%d' % i, wheel_me)
        collection.objects.link(ob)
        ob.parent = root
        ob.location = (sx * WHEEL_X, AXLE_F if sy > 0 else AXLE_R, WHEEL_R)
        ob.rotation_euler = (0.0, 0.0, 0.0 if sx > 0 else math.pi)
        wheel_objs.append(ob)

    return body, cabin, wheel_objs


def build_wheel_mesh(mats):
    """單一輪圈總成：輪胎、輪圈桶＋亮唇、5 輻、中心蓋、螺帽、碟盤、紅色卡鉗（外側朝 +X）。"""
    buf = MeshBuf()
    # 材質索引：0 輪胎、1 輪圈、2 碟盤、3 卡鉗、4 鍍鉻
    tire_profile = [
        (-0.105, 0.255), (-0.125, 0.285), (-0.132, 0.325), (-0.118, 0.352), (-0.085, 0.360),
        (0.085, 0.360), (0.118, 0.352), (0.132, 0.325), (0.125, 0.285), (0.105, 0.255),
        (0.085, 0.248), (-0.085, 0.248)
    ]
    tv, tf = revolve_x_data(tire_profile, segs=32)
    buf.add(tv, tf, 0)

    # 輪圈桶（薄壁環）
    barrel_profile = [(-0.060, 0.250), (0.086, 0.250), (0.086, 0.238), (-0.060, 0.238)]
    bv, bf = revolve_x_data(barrel_profile, segs=28)
    buf.add(bv, bf, 1)
    # 外唇（亮面金屬）
    lip_profile = [(0.084, 0.256), (0.104, 0.256), (0.104, 0.242), (0.084, 0.242)]
    lpv, lpf = revolve_x_data(lip_profile, segs=28)
    buf.add(lpv, lpf, 4)

    # 5 輻（寬輻，略收斂）
    for i in range(5):
        a = i * (2.0 * math.pi / 5.0)
        ca, sa = math.cos(a), math.sin(a)
        ta, tb = -sa, ca
        r0, r1 = 0.050, 0.238
        w0, w1 = 0.050, 0.032
        x0, x1 = 0.052, 0.090
        v = []
        for (r, w, x) in ((r0, w0, x0), (r1, w1, x1)):
            for sx in (-1.0, 1.0):
                for st in (-1.0, 1.0):
                    px = r * ca + ta * st * w
                    py = r * sa + tb * st * w
                    v.append(Vector((px, py, sx * 0.017 + x)))
        faces = [
            (0, 1, 3, 2), (4, 6, 7, 5),
            (0, 4, 5, 1), (2, 3, 7, 6),
            (0, 2, 6, 4), (1, 5, 7, 3),
        ]
        buf.add(v, faces, 1)

    # 輪轂、中心蓋與 5 顆螺帽
    hv, hf = cyl_x_data(0.050, 0.098, 0.070, segs=20)
    buf.add(hv, hf, 1)
    cv, cf = cyl_x_data(0.098, 0.108, 0.034, segs=16)
    buf.add(cv, cf, 4)
    for i in range(5):
        a = i * (2.0 * math.pi / 5.0) + math.pi / 5.0
        lv, lf = cyl_x_data(0.094, 0.106, 0.0090, segs=8,
                            cy=math.cos(a) * 0.050, cz=math.sin(a) * 0.050)
        buf.add(lv, lf, 4)

    # 碟盤與碟盤帽（深色鋼）
    dv, df = cyl_x_data(0.008, 0.034, 0.150, segs=28)
    buf.add(dv, df, 2)
    dhv, dhf = cyl_x_data(0.034, 0.058, 0.056, segs=16)
    buf.add(dhv, dhf, 2)

    # 紅色卡鉗（碟盤後上方）
    ang = math.radians(150.0)
    kcy, kcz = math.cos(ang) * 0.135, math.sin(ang) * 0.135
    kv, kf = box_data(0.046, 0.085, 0.150)
    buf.add(kv, kf, 3, xform((0.028, kcy, kcz), (ang, 0.0, 0.0)))

    me = bpy.data.meshes.new('wheelMesh')
    me.from_pydata([tuple(p) for p in buf.v], [], buf.f)
    me.validate()
    for m in (mats['tire'], mats['rim'], mats['steel'], mats['caliper'], mats['chrome']):
        me.materials.append(m)
    for p, mi in zip(me.polygons, buf.fm):
        p.material_index = mi
        p.use_smooth = True
    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(me)
    bm.free()
    mark_sharp_edges(me, 38.0)
    me.update()
    return me


# ── 攝影棚與渲染 ─────────────────────────────────────────────────────────────
def build_studio(mats, collection):
    # 地板
    fv, ff = box_data(40.0, 40.0, 0.05)
    floor = new_obj('studio_floor', fv, ff, mats['floor'], smooth=False,
                    collection=collection, recalc=False)
    floor.location = (0.0, 0.0, -0.025)

    def add_area(name, loc, target, energy, size_x, size_y, color=(1.0, 1.0, 1.0)):
        ld = bpy.data.lights.new(name, 'AREA')
        ld.energy = energy
        ld.shape = 'RECTANGLE'
        ld.size = size_x
        ld.size_y = size_y
        ld.color = color
        ob = bpy.data.objects.new(name, ld)
        collection.objects.link(ob)
        ob.location = loc
        d = Vector(target) - Vector(loc)
        ob.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()
        return ob

    # 主光（上方大柔光箱）、左前補光、右後輪廓光、前下低補光
    add_area('key_top', (0.6, 1.2, 4.6), (0.0, 0.3, 0.4), 720.0, 5.0, 3.2, (1.0, 0.98, 0.95))
    add_area('fill_left', (-4.0, 3.0, 2.2), (0.0, 0.2, 0.6), 420.0, 2.4, 2.0, (0.88, 0.94, 1.0))
    add_area('rim_right', (3.6, -3.8, 2.6), (0.0, -0.4, 0.6), 620.0, 2.2, 1.6, (0.85, 0.92, 1.0))
    add_area('front_low', (0.0, 5.2, 0.9), (0.0, 0.6, 0.5), 230.0, 3.2, 0.9, (1.0, 0.98, 0.95))

    # 世界背景
    world = bpy.data.worlds.new('StudioWorld')
    world.use_nodes = True
    bg = world.node_tree.nodes.get('Background')
    if bg is not None:
        bg.inputs[0].default_value = (0.012, 0.015, 0.022, 1.0)
        bg.inputs[1].default_value = 1.0
    bpy.context.scene.world = world


def make_camera(name, loc, target, lens, collection):
    cd = bpy.data.cameras.new(name)
    cd.lens = lens
    cd.sensor_width = 36.0
    ob = bpy.data.objects.new(name, cd)
    collection.objects.link(ob)
    ob.location = loc
    d = Vector(target) - Vector(loc)
    ob.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()
    return ob


# ── 主程式 ──────────────────────────────────────────────────────────────────
def main():
    args = parse_args()
    out_dir = os.path.abspath(args.out)
    os.makedirs(out_dir, exist_ok=True)
    t0 = time.time()

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene

    car_col = bpy.data.collections.new('Car')
    studio_col = bpy.data.collections.new('Studio')
    scene.collection.children.link(car_col)
    scene.collection.children.link(studio_col)

    paint_col = hex_linear(args.paint)
    mats = {
        'paint': make_mat('CarPaint', paint_col, metallic=0.75, roughness=0.30, coat=1.0, coat_rough=0.03),
        'glass': make_mat('Glass', (0.008, 0.012, 0.020, 1.0), metallic=0.0, roughness=0.04, coat=0.8, coat_rough=0.02),
        'dark': make_mat('TrimDark', (0.018, 0.019, 0.022, 1.0), metallic=0.0, roughness=0.52),
        'carbon': make_mat('Carbon', (0.010, 0.011, 0.013, 1.0), metallic=0.15, roughness=0.34),
        'chrome': make_mat('Chrome', (0.78, 0.80, 0.83, 1.0), metallic=1.0, roughness=0.08),
        'rim': make_mat('RimGunmetal', (0.46, 0.48, 0.53, 1.0), metallic=1.0, roughness=0.22),
        'tire': make_mat('Tire', (0.015, 0.015, 0.016, 1.0), metallic=0.0, roughness=0.86),
        'steel': make_mat('BrakeSteel', (0.14, 0.15, 0.17, 1.0), metallic=0.85, roughness=0.42),
        'caliper': make_mat('CaliperRed', (0.50, 0.03, 0.02, 1.0), metallic=0.2, roughness=0.35),
        'headlight': make_mat('HeadlightLED', (0.85, 0.93, 1.0, 1.0), metallic=0.0, roughness=0.12,
                              emission=(0.72, 0.86, 1.0, 1.0), emission_strength=4.5),
        'taillight': make_mat('TailLightLED', (0.55, 0.02, 0.02, 1.0), metallic=0.0, roughness=0.18,
                              emission=(1.0, 0.05, 0.03, 1.0), emission_strength=4.0),
        'floor': make_mat('StudioFloor', (0.030, 0.033, 0.040, 1.0), metallic=0.0, roughness=0.28),
    }

    root = bpy.data.objects.new('Car', None)
    root.empty_display_size = 0.5
    car_col.objects.link(root)

    body, cabin, wheels = build_car(mats, car_col, root)
    build_studio(mats, studio_col)

    # 統計
    dg = bpy.context.evaluated_depsgraph_get()
    total_tris = 0
    per_obj = {}
    for ob in car_col.objects:
        if ob.type != 'MESH':
            continue
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        me.calc_loop_triangles()
        n = len(me.loop_triangles)
        per_obj[ob.name] = n
        total_tris += n
        ev.to_mesh_clear()

    # GLB 匯出（只選 Car 集合）
    glb_path = os.path.join(out_dir, 'car.glb')
    bpy.ops.object.select_all(action='DESELECT')
    for ob in car_col.objects:
        try:
            ob.select_set(True)
        except Exception:
            pass
    bpy.context.view_layer.objects.active = root
    try:
        bpy.ops.export_scene.gltf(
            filepath=glb_path, export_format='GLB', use_selection=True,
            export_apply=True, export_materials='EXPORT', export_cameras=False,
            export_lights=False, export_yup=True, export_animations=False)
    except TypeError:
        bpy.ops.export_scene.gltf(filepath=glb_path, export_format='GLB', use_selection=True)

    # 攝影機與渲染
    render_files = []
    if not args.no_render:
        res_w, res_h = (int(x) for x in args.res.lower().split('x'))
        scene.render.engine = 'CYCLES'
        scene.cycles.device = 'CPU'
        scene.cycles.samples = args.samples
        scene.cycles.use_denoising = True
        try:
            scene.cycles.denoiser = 'OPENIMAGEDENOISE'
        except Exception:
            pass
        scene.cycles.max_bounces = 4
        scene.cycles.glossy_bounces = 3
        scene.cycles.transmission_bounces = 2
        scene.render.resolution_x = res_w
        scene.render.resolution_y = res_h
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = 'PNG'
        scene.render.film_transparent = False
        try:
            scene.view_settings.view_transform = 'AgX'
            scene.view_settings.look = 'AgX - Medium High Contrast'
        except Exception:
            pass
        cams = [
            ('car_hero', make_camera('cam_hero', (4.55, 4.85, 1.85), (0.0, 0.25, 0.60), 58.0, studio_col)),
            ('car_rear', make_camera('cam_rear', (-4.35, -4.95, 1.75), (0.0, -0.30, 0.62), 58.0, studio_col)),
            ('car_side', make_camera('cam_side', (8.4, 0.0, 1.05), (0.0, 0.05, 0.62), 66.0, studio_col)),
        ]
        for fname, cam in cams:
            scene.camera = cam
            scene.render.filepath = os.path.join(out_dir, fname + '.png')
            bpy.ops.render.render(write_still=True)
            render_files.append(fname + '.png')

    # 存 .blend
    blend_path = os.path.join(out_dir, 'car.blend')
    try:
        bpy.context.preferences.filepaths.save_version = 0
    except Exception:
        pass
    try:
        bpy.ops.wm.save_as_mainfile(filepath=blend_path, compress=True)
    except Exception as e:
        print('save blend failed:', e)

    # stats.json
    stats = {
        'tool': 'build_car.py',
        'blender_version': bpy.app.version_string,
        'paint_hex': args.paint,
        'triangles_total': total_tris,
        'objects': len(per_obj),
        'tris_by_object': per_obj,
        'dimensions_m': {'length': 4.50, 'width': 1.97, 'height': 1.24, 'wheelbase': 2.75},
        'wheel_radius_m': WHEEL_R,
        'materials': sorted(m.name for m in mats.values()),
        'glb_bytes': os.path.getsize(glb_path) if os.path.exists(glb_path) else 0,
        'blend_bytes': os.path.getsize(blend_path) if os.path.exists(blend_path) else 0,
        'renders': render_files,
        'render_samples': args.samples,
        'render_resolution': args.res,
        'build_seconds': round(time.time() - t0, 1),
        'headless': True,
    }
    with open(os.path.join(out_dir, 'stats.json'), 'w', encoding='utf-8') as f:
        json.dump(stats, f, ensure_ascii=False, indent=2)

    print('=== CAR BUILD OK ===')
    print(json.dumps({k: stats[k] for k in ('triangles_total', 'objects', 'glb_bytes', 'renders', 'build_seconds')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
