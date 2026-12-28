#!/usr/bin/env python3
"""
build_jet.py — 程序化 GY-1 戰鬥機建模腳本（Blender 4.5 LTS，headless）。

輸出（--out 目錄）：
    gy1.glb        玩家機 GY-1（分件節點：fuselage／wingL/R／elevonL/R／aileronL/R／
                   finL/R／rudderL/R／canardL/R／nozzle／canopy／gearN/L/R／doorNL/NR/ML/MR／detail）
    gy1.blend      完整 .blend（含攝影棚）
    jet_hero.png   前 3/4 展示渲染
    jet_rear.png   後 3/4 展示渲染
    jet_top.png    俯視（計畫形）渲染
    stats.json     三角面、分件、尺寸、材質統計

座標：腳本內全部用「遊戲座標」x 右、y 上、z 後（機鼻 z=-3.05、噴嘴 z=1.88..2.44）；
輸出時轉成 Blender Z 上、機鼻 +Y，glTF 匯出後即為 Y 上、機頭 −Z。
分件原點＝遊戲端 setJetControls 使用的樞軸；全部程序化、無外部貼圖。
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
    p.add_argument('--samples', type=int, default=36)
    p.add_argument('--res', default='960x600')
    p.add_argument('--no-render', action='store_true')
    return p.parse_args(args)


# ── 色彩／座標 ──────────────────────────────────────────────────────────────
def srgb_to_linear(c):
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def hex_linear(h):
    h = h.strip().lstrip('#')
    if len(h) == 3:
        h = ''.join(ch * 2 for ch in h)
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    return (srgb_to_linear(r), srgb_to_linear(g), srgb_to_linear(b), 1.0)


def gb(p):
    """遊戲座標 (x 右, y 上, z 後) → Blender 座標 (x 右, y 前, z 上)。"""
    return (p[0], -p[2], p[1])


def gbv(x, y, z):
    return (x, -z, y)


def clamp(v, a, b):
    return a if v < a else (b if v > b else v)


def lerp(a, b, t):
    return a + (b - a) * t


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


def build_materials():
    paint_c = hex_linear('#c8ccd1')
    dark_c = hex_linear('#6f757d')
    orange_c = hex_linear('#e2571a')
    return {
        'paint': make_mat('JetPaint', paint_c, metallic=0.35, roughness=0.34, coat=1.0, coat_rough=0.03),
        'panel': make_mat('JetPanel', dark_c, metallic=0.45, roughness=0.42, coat=0.6, coat_rough=0.05),
        'orange': make_mat('JetOrange', orange_c, metallic=0.25, roughness=0.32, coat=1.0, coat_rough=0.03),
        'dark': make_mat('JetDark', (0.020, 0.022, 0.027, 1.0), metallic=0.25, roughness=0.52),
        'metal': make_mat('JetMetal', (0.42, 0.45, 0.49, 1.0), metallic=1.0, roughness=0.26),
        'nozzle': make_mat('JetNozzle', (0.23, 0.21, 0.19, 1.0), metallic=1.0, roughness=0.34, culling=False),
        'glass': make_mat('JetGlass', (0.012, 0.022, 0.040, 1.0), metallic=0.0, roughness=0.035, coat=1.0, coat_rough=0.02),
        'tire': make_mat('JetTire', (0.014, 0.014, 0.015, 1.0), metallic=0.0, roughness=0.86),
        'lightRed': make_mat('JetLightRed', (0.5, 0.02, 0.02, 1.0), roughness=0.2,
                             emission=(1.0, 0.08, 0.05, 1.0), emission_strength=6.0),
        'lightGreen': make_mat('JetLightGreen', (0.02, 0.5, 0.08, 1.0), roughness=0.2,
                               emission=(0.08, 1.0, 0.25, 1.0), emission_strength=6.0),
        'lightWhite': make_mat('JetLightWhite', (0.8, 0.85, 0.9, 1.0), roughness=0.2,
                               emission=(0.85, 0.92, 1.0, 1.0), emission_strength=5.0),
        'floor': make_mat('StudioFloor', (0.030, 0.033, 0.040, 1.0), metallic=0.0, roughness=0.30),
    }


# ── 幾何緩衝（全部以遊戲座標存放）────────────────────────────────────────────
class MeshBuf:
    def __init__(self):
        self.v = []
        self.f = []
        self.fm = []

    def add(self, verts, faces, mat_index=0, face_mats=None):
        base = len(self.v)
        for p in verts:
            self.v.append(Vector((p[0], p[1], p[2])))
        for i, face in enumerate(faces):
            self.f.append(tuple(base + k for k in face))
            if face_mats is not None:
                self.fm.append(face_mats[i] if i < len(face_mats) else mat_index)
            else:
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


def emit_part(name, pivot_game, buf, mats, parent, collection, smooth=True,
              sharp_angle=None, recalc=True):
    """把遊戲座標緩衝轉成 Blender 物件：原點＝pivot（遊戲座標），網格座標相對原點。"""
    px, py, pz = pivot_game
    verts = [gb((p.x - px, p.y - py, p.z - pz)) for p in buf.v]
    me = bpy.data.meshes.new(name + 'Mesh')
    me.from_pydata(verts, [], [tuple(f) for f in buf.f])
    me.validate()
    for m in mats:
        me.materials.append(m)
    for p, mi in zip(me.polygons, buf.fm):
        p.material_index = mi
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
    collection.objects.link(ob)
    ob.parent = parent
    ob.location = gb(pivot_game)
    return ob


def emit_empty(name, loc_game, parent, collection):
    ob = bpy.data.objects.new(name, None)
    ob.empty_display_size = 0.4
    ob.empty_display_type = 'PLAIN_AXES'
    collection.objects.link(ob)
    ob.parent = parent
    ob.location = gb(loc_game)
    return ob


# ── 基本幾何（遊戲座標）─────────────────────────────────────────────────────
def box_data(sx, sy, sz):
    x, y, z = sx * 0.5, sy * 0.5, sz * 0.5
    v = [(-x, -y, -z), (x, -y, -z), (x, y, -z), (-x, y, -z),
         (-x, -y, z), (x, -y, z), (x, y, z), (-x, y, z)]
    f = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4),
         (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    return v, f


def translate(verts, dx, dy, dz):
    return [(p[0] + dx, p[1] + dy, p[2] + dz) for p in verts]


def rotate_x(verts, ang, cy=0.0, cz=0.0):
    c, s = math.cos(ang), math.sin(ang)
    out = []
    for (x, y, z) in verts:
        dy, dz = y - cy, z - cz
        out.append((x, cy + dy * c - dz * s, cz + dy * s + dz * c))
    return out


def mirror_x(verts, faces):
    v = [(-p[0], p[1], p[2]) for p in verts]
    f = [tuple(reversed(face)) for face in faces]
    return v, f


def naca_ring(n_chord=7, thickness=0.08, camber=0.0, camber_pos=0.4):
    """NACA 4 位翼型截面封閉環（u 沿弦 0=前緣→1=後緣；v 為厚度座標，單位弦長）。"""
    def yt(x):
        return 5.0 * thickness * (0.2969 * math.sqrt(max(x, 0)) - 0.1260 * x
                                  - 0.3516 * x * x + 0.2843 * x ** 3 - 0.1015 * x ** 4)

    def yc(x):
        if camber <= 1e-6:
            return 0.0
        p = camber_pos
        if x < p:
            return camber / (p * p) * (2 * p * x - x * x)
        return camber / ((1 - p) ** 2) * ((1 - 2 * p) + 2 * p * x - x * x)

    xs = [0.5 * (1.0 - math.cos(math.pi * i / n_chord)) for i in range(n_chord + 1)]
    upper = [(x, yc(x) + yt(x)) for x in xs]
    lower = [(x, yc(x) - yt(x)) for x in xs]
    ring = upper + lower[-2:0:-1]
    return ring


def airfoil_loft(keys, n_chord=7, cap=True):
    """沿展向放樣的翼面：keys = [(x, le_z, chord, y0, thickness, camber), ...]。
    回傳 (verts, faces, face_mats)；面索引 0 為第一段、之後每段同數。"""
    rings = []
    seg_f = None
    for (x, le, chord, y0, thick, camber) in keys:
        prof = naca_ring(n_chord, thick, camber)
        ring = [Vector((x, y0 + v * chord, le + u * chord)) for (u, v) in prof]
        rings.append(ring)
    n = len(rings[0])
    verts = [p for r in rings for p in r]
    faces = []
    for i in range(len(rings) - 1):
        a = i * n
        b = (i + 1) * n
        for k in range(n):
            k1 = (k + 1) % n
            faces.append((a + k, a + k1, b + k1, b + k))
    seg_f = (len(rings) - 1) * n
    if cap:
        c0 = len(verts)
        verts.append(sum(rings[0], Vector()) / n)
        for k in range(n):
            k1 = (k + 1) % n
            faces.append((c0, k1, k))
        c1 = len(verts)
        verts.append(sum(rings[-1], Vector()) / n)
        base = (len(rings) - 1) * n
        for k in range(n):
            k1 = (k + 1) % n
            faces.append((c1, base + k, base + k1))
    return verts, faces


def super_ring(z, half_w, half_h, cy=0.0, npts=32, p_top=2.4, p_bot=2.8):
    """XY 平面（遊戲座標）超橢圓環，沿 z 固定。"""
    pts = []
    for k in range(npts):
        t = 2.0 * math.pi * k / npts
        c, s = math.cos(t), math.sin(t)
        p = p_top if s >= 0 else p_bot
        e = 2.0 / p
        ux = math.copysign(abs(c) ** e, c) if c != 0 else 0.0
        uy = math.copysign(abs(s) ** e, s) if s != 0 else 0.0
        pts.append(Vector((ux * half_w, cy + uy * half_h, z)))
    return pts


def lift_super(x, y, z, cx, cy, half_w, half_h, npts=16, p=3.2):
    """XY 平面（固定 z）超橢圓環，中心 (cx, cy)。"""
    pts = []
    for k in range(npts):
        t = 2.0 * math.pi * k / npts
        c, s = math.cos(t), math.sin(t)
        e = 2.0 / p
        ux = math.copysign(abs(c) ** e, c) if c != 0 else 0.0
        uy = math.copysign(abs(s) ** e, s) if s != 0 else 0.0
        pts.append(Vector((cx + ux * half_w, cy + uy * half_h, z)))
    return pts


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
    quad_count = len(f)
    cap_start = cap_end = -1
    if close_start:
        cap_start = len(f)
        c = len(v)
        v.append(sum(rings[0], Vector()) / n)
        for k in range(n):
            k1 = (k + 1) % n
            f.append((c, k1, k))
    if close_end:
        cap_end = len(f)
        c = len(v)
        v.append(sum(rings[-1], Vector()) / n)
        base = (len(rings) - 1) * n
        for k in range(n):
            k1 = (k + 1) % n
            f.append((c, base + k, base + k1))
    return v, f, quad_count, cap_start, cap_end


def revolve_data(profile, axis='z', segs=20, center=(0, 0, 0)):
    """(t, r) 封閉截面繞軸旋轉（axis='z'：沿 z；axis='x'：沿 x）。t 為沿軸距離。"""
    m = len(profile)
    v = []
    f = []
    cx, cy, cz = center
    for s in range(segs):
        a = 2.0 * math.pi * s / segs
        ca, sa = math.cos(a), math.sin(a)
        for (t, r) in profile:
            if axis == 'z':
                v.append(Vector((cx + ca * r, cy + sa * r, cz + t)))
            else:
                v.append(Vector((cx + t, cy + ca * r, cz + sa * r)))
    for s in range(segs):
        s1 = (s + 1) % segs
        for k in range(m):
            k1 = (k + 1) % m
            f.append((s * m + k, s * m + k1, s1 * m + k1, s1 * m + k))
    return v, f


def tube_data(p0, p1, r0, r1, sides=10, caps=True):
    """兩點之間的圓錐管（遊戲座標）。"""
    a = Vector(p0)
    b = Vector(p1)
    d = b - a
    ln = d.length or 1e-6
    d = d / ln
    ref = Vector((0, 1, 0)) if abs(d.y) < 0.9 else Vector((1, 0, 0))
    u = ref - d * ref.dot(d)
    u.normalize()
    w = d.cross(u)
    v = []
    f = []
    for i, (c, r) in enumerate(((a, r0), (b, r1))):
        for s in range(sides):
            ang = 2.0 * math.pi * s / sides
            v.append(c + u * (math.cos(ang) * r) + w * (math.sin(ang) * r))
    for s in range(sides):
        s1 = (s + 1) % sides
        f.append((s, s1, sides + s1, sides + s))
    if caps:
        f.append(tuple(range(sides - 1, -1, -1)))
        f.append(tuple(range(sides, 2 * sides)))
    return v, f


def prism_xy(outline, z0, z1):
    """XY 平面多邊形沿 Z 擠出（封閉）；端面三角扇。"""
    n = len(outline)
    v = []
    for z in (z0, z1):
        for (x, y) in outline:
            v.append(Vector((x, y, z)))
    f = []
    ca = len(v)
    v.append(Vector((sum(p[0] for p in outline) / n, sum(p[1] for p in outline) / n, z0)))
    cb = len(v)
    v.append(Vector((sum(p[0] for p in outline) / n, sum(p[1] for p in outline) / n, z1)))
    for i in range(n):
        i1 = (i + 1) % n
        f.append((ca, i1, i))
        f.append((cb, n + i, n + i1))
        f.append((i, i1, n + i1, n + i))
    return v, f


# ── 機身資料 ────────────────────────────────────────────────────────────────
# 機身截面：[z, 半寬, 半高, 中心 y]
FUS_KEYS = [
    (-3.05, 0.030, 0.030, -0.020),
    (-2.92, 0.085, 0.075, -0.010),
    (-2.62, 0.155, 0.130, 0.000),
    (-2.22, 0.240, 0.195, 0.010),
    (-1.78, 0.315, 0.255, 0.015),
    (-1.34, 0.375, 0.295, 0.020),
    (-0.86, 0.455, 0.350, 0.015),
    (-0.30, 0.545, 0.420, 0.005),
    (0.28, 0.575, 0.450, 0.000),
    (0.82, 0.535, 0.425, -0.015),
    (1.28, 0.455, 0.370, -0.010),
    (1.62, 0.380, 0.320, -0.005),
    (1.88, 0.315, 0.275, 0.000),
]


def interp_keys(keys, z):
    if z <= keys[0][0]:
        return keys[0][1:]
    if z >= keys[-1][0]:
        return keys[-1][1:]
    for i in range(len(keys) - 1):
        z0, z1 = keys[i][0], keys[i + 1][0]
        if z0 <= z <= z1:
            t = (z - z0) / (z1 - z0) if z1 != z0 else 0.0
            t = t * t * (3 - 2 * t)
            return tuple(keys[i][j] + (keys[i + 1][j] - keys[i][j]) * t for j in range(1, len(keys[i])))
    return keys[-1][1:]


def fus_top(z):
    w, h, cy = interp_keys(FUS_KEYS, z)
    return cy + h


# ── 各分件 ──────────────────────────────────────────────────────────────────
def build_fuselage_buf(mats):
    buf = MeshBuf()
    # 主機身放樣（26 站 × 32 邊，平滑）
    zs = [-3.05 + 4.93 * i / 25.0 for i in range(26)]
    rings = []
    for z in zs:
        w, h, cy = interp_keys(FUS_KEYS, z)
        rings.append(super_ring(z, w, h, cy, npts=32, p_top=2.4, p_bot=2.8))
    v, f, qc, cs, ce = loft_rings(rings)
    fm = [0] * len(f)
    # 雷達罩深色（z < -2.58）
    base = 0
    idx = 0
    for i in range(len(rings) - 1):
        zc = 0.5 * (zs[i] + zs[i + 1])
        for k in range(32):
            if zc < -2.58:
                fm[idx] = 1
            idx += 1
    buf.add(v, f, 0, fm)

    # 背脊整流罩（引擎背脊）
    spine_rings = []
    for i in range(9):
        z = -0.60 + (1.55 + 0.60) * i / 8.0
        t = i / 8.0
        w = lerp(0.12, 0.075, t)
        hh = lerp(0.085, 0.025, t)
        cy = fus_top(z) - 0.02
        spine_rings.append(super_ring(z, w, hh, cy, npts=12, p_top=2.2, p_bot=2.6))
    sv, sf, _, _, _ = loft_rings(spine_rings)
    buf.add(sv, sf, 0)

    # 兩側進氣道（封閉放樣；前端面深色＝進氣口）
    for sgn in (-1.0, 1.0):
        keys = [
            (-0.96, 0.46, 0.615, -0.24, 0.02),
            (-0.72, 0.42, 0.655, -0.26, 0.05),
            (-0.22, 0.38, 0.64, -0.245, 0.04),
            (0.32, 0.36, 0.575, -0.205, 0.0),
        ]
        ducts = []
        for (z, xi, xo, yb, yt) in keys:
            cx = sgn * (xi + xo) * 0.5
            hw = (xo - xi) * 0.5
            cy = (yb + yt) * 0.5
            hh = (yt - yb) * 0.5
            ring = lift_super(0, 0, z, cx, cy, hw, hh, npts=18, p=3.4)
            ducts.append(ring)
        dv, df, dqc, dcs, dce = loft_rings(ducts)
        dfm = [0] * len(df)
        if dcs >= 0:
            dfm[dcs] = 1
        buf.add(dv, df, 0, dfm)

    return buf


def build_canopy_buf():
    keys = [
        (-2.06, 0.085, 0.020),
        (-1.90, 0.170, 0.150),
        (-1.70, 0.245, 0.280),
        (-1.48, 0.285, 0.340),
        (-1.25, 0.292, 0.335),
        (-1.02, 0.265, 0.285),
        (-0.80, 0.190, 0.170),
        (-0.62, 0.095, 0.045),
    ]
    arc = 14
    rings = []
    for (z, hw, dy) in keys:
        base = fus_top(z) - 0.035
        top = fus_top(z) + dy
        ring = []
        for i in range(arc + 1):
            th = math.pi * i / arc
            x = math.cos(th) * hw
            y = base + (top - base) * (math.sin(th) ** 0.92)
            ring.append(Vector((x, y, z)))
        # 底部封閉（沉入機身）
        ring.append(Vector((-hw * 0.5, base - 0.02, z)))
        ring.append(Vector((hw * 0.5, base - 0.02, z)))
        rings.append(ring)
    v, f, _, _, _ = loft_rings(rings)
    buf = MeshBuf()
    buf.add(v, f, 0)
    return buf


def build_wing_buf(sgn):
    keys = []
    xs = [0.72, 1.15, 1.70, 2.25, 2.52, 2.62, 2.92]
    for x in xs:
        u = (x - 0.72) / (2.92 - 0.72)
        le = lerp(-0.92, 0.60, u)
        chord = lerp(1.94, 0.42, u)
        thick = lerp(0.085, 0.055, u)
        keys.append((sgn * x, le, chord, -0.10, thick, 0.015))
    v, f = airfoil_loft(keys, n_chord=7)
    # 面順序：每段 n 面（n=2*(n_chord+1)-2 = 14）＋兩個端蓋
    nper = 14
    segs = len(keys) - 1
    fm = [0] * len(f)
    for i in range(segs - 1):  # 最後一段（2.62→2.92）橘色翼尖帶
        pass
    for i in range(segs):
        for k in range(nper):
            fm[i * nper + k] = 1 if i == segs - 1 else 0
    buf = MeshBuf()
    buf.add(v, f, 0, fm)
    return buf


def build_control_surface_buf(sgn, x0, x1, pivot_x, thickness, mats_orange=False):
    keys = []
    xs = [sgn * x0, sgn * lerp(x0, x1, 0.5), sgn * x1]
    for i, x in enumerate(xs):
        t = i / (len(xs) - 1)
        chord = 0.34
        thick = thickness * lerp(1.0, 0.72, t)
        keys.append((x, 0.98, chord, -0.10, thick, 0.0))
    v, f = airfoil_loft(keys, n_chord=5)
    buf = MeshBuf()
    buf.add(v, f, 0)
    return buf


def build_canard_buf(sgn):
    keys = []
    xs = [0.36, 0.62, 0.82, 0.98]
    for i, x in enumerate(xs):
        t = (x - 0.36) / (0.98 - 0.36)
        le = lerp(-2.18, -1.90, t)
        chord = lerp(0.84, 0.40, t)
        thick = lerp(0.05, 0.04, t)
        keys.append((sgn * x, le, chord, 0.095, thick, 0.0))
    v, f = airfoil_loft(keys, n_chord=5)
    buf = MeshBuf()
    buf.add(v, f, 0)
    return buf


# 垂尾參數（外傾 22°）
FIN_CANT = math.radians(22.0)
FIN_ROOT = (0.44, 0.20)
FIN_SPAN = 1.05
FIN_ROOT_LE = 0.72
FIN_ROOT_TE = 1.46
FIN_TIP_LE = 1.23
FIN_TIP_TE = 1.61
FIN_RUDDER_FRAC = 0.62
RUDDER_S0 = 0.30


def fin_point(sgn, s, z):
    x = sgn * (FIN_ROOT[0] + math.sin(FIN_CANT) * s)
    y = FIN_ROOT[1] + math.cos(FIN_CANT) * s
    return (x, y, z)


def fin_le_te(s):
    le = lerp(FIN_ROOT_LE, FIN_TIP_LE, s / FIN_SPAN)
    te = lerp(FIN_ROOT_TE, FIN_TIP_TE, s / FIN_SPAN)
    return le, te


def build_fin_buf(sgn):
    keys = []
    for s in (0.0, 0.34, 0.68, 0.86, 0.93, 1.05):
        le, te = fin_le_te(s)
        if s >= RUDDER_S0:
            te_full = te
            te = le + (te_full - le) * FIN_RUDDER_FRAC
        chord = te - le
        thick = lerp(0.055, 0.035, s / FIN_SPAN)
        x, y, _ = fin_point(sgn, s, 0)
        keys.append((x, le, chord, y, thick, 0.0, s))
    # 需要沿 x 放樣，但垂尾外傾 → 用自訂環
    rings = []
    for (x, le, chord, y, thick, camber, s) in keys:
        prof = naca_ring(5, thick, 0.0)
        rings.append([Vector((x, y, le + u * chord)) for (u, v) in prof])
    # 以上環在 XZ 平面？這裡改為自訂：垂尾弦向在 z、厚度在 x 方向偏法線；直接建環：
    rings = []
    for s in (0.0, 0.34, 0.68, 0.86, 0.93, 1.05):
        le, te_full = fin_le_te(s)
        te = te_full if s < RUDDER_S0 else le + (te_full - le) * FIN_RUDDER_FRAC
        chord = te - le
        thick = lerp(0.055, 0.035, s / FIN_SPAN)
        nx, ny = math.cos(FIN_CANT), -math.sin(FIN_CANT)  # 翼型厚度方向（垂直展向、向側外）
        bx, by, _ = fin_point(sgn, s, 0)
        prof = naca_ring(5, thick, 0.0)
        ring = []
        for (u, v) in prof:
            ring.append(Vector((bx + nx * sgn * v * chord, by + ny * sgn * v * chord, le + u * chord)))
        rings.append(ring)
    v, f, _, _, _ = loft_rings(rings)
    # 翼尖（s>=0.93）橘色
    nper = len(rings[0])
    segs = len(rings) - 1
    fm = [0] * len(f)
    for i in range(segs):
        for k in range(nper):
            if i == segs - 1:
                fm[i * nper + k] = 1
    buf = MeshBuf()
    buf.add(v, f, 0, fm)
    return buf


def rudder_pivot(sgn):
    s = 0.68
    le, te = fin_le_te(s)
    hz = le + (te - le) * FIN_RUDDER_FRAC
    bx, by, _ = fin_point(sgn, s, hz)
    return (bx, by, hz)


def build_rudder_buf(sgn):
    rings = []
    for s in (RUDDER_S0, 0.50, 0.68, 0.86, 0.95, 1.05):
        le, te = fin_le_te(s)
        hz = le + (te - le) * FIN_RUDDER_FRAC
        chord = te - hz
        thick = lerp(0.045, 0.030, (s - RUDDER_S0) / (FIN_SPAN - RUDDER_S0))
        nx, ny = math.cos(FIN_CANT), -math.sin(FIN_CANT)
        bx, by, _ = fin_point(sgn, s, 0)
        prof = naca_ring(5, thick, 0.0)
        ring = []
        for (u, v) in prof:
            ring.append(Vector((bx + nx * sgn * v * chord, by + ny * sgn * v * chord, hz + u * chord)))
        rings.append(ring)
    v, f, _, _, _ = loft_rings(rings)
    buf = MeshBuf()
    buf.add(v, f, 0)
    return buf


def build_nozzle_buf():
    """噴嘴：12 花瓣（實體薄殼）＋內側暗色排氣道；原點在 (0,0,1.88)。"""
    buf = MeshBuf()
    petals = 12
    ts = [0.0, 0.14, 0.28, 0.45, 0.70, 1.0]
    def rad(t):
        if t < 0.45:
            return lerp(0.315, 0.272, t / 0.45)
        return lerp(0.272, 0.338, (t - 0.45) / 0.55)
    half_ang = math.radians(13.2)
    for i in range(petals):
        a0 = 2.0 * math.pi * i / petals
        rows_out = []
        rows_in = []
        for t in ts:
            r = rad(t)
            ro, ri = [], []
            for side in (-1.0, 0.0, 1.0):
                a = a0 + side * half_ang
                ro.append(Vector((math.cos(a) * (r + 0.006), math.sin(a) * (r + 0.006), t * 0.56)))
                ri.append(Vector((math.cos(a) * (r - 0.006), math.sin(a) * (r - 0.006), t * 0.56)))
            rows_out.append(ro)
            rows_in.append(ri)
        v = []
        f = []
        # 外表面
        for row in rows_out:
            v.extend(row)
        for k in range(len(ts) - 1):
            for s in range(2):
                a = k * 3 + s
                b = (k + 1) * 3 + s
                f.append((a, a + 1, b + 1, b))
        # 內表面
        base_in = len(v)
        for row in rows_in:
            v.extend(row)
        for k in range(len(ts) - 1):
            for s in range(2):
                a = base_in + k * 3 + s
                b = base_in + (k + 1) * 3 + s
                f.append((a, b, b + 1, a + 1))
        # 兩側邊與前後緣封閉
        for k in range(len(ts) - 1):
            a = k * 3
            b = (k + 1) * 3
            f.append((a, b, base_in + b, base_in + a))
            a2 = k * 3 + 2
            b2 = (k + 1) * 3 + 2
            f.append((a2, base_in + a2, base_in + b2, b2))
        for s in range(2):
            a = s
            f.append((a, base_in + a, base_in + a + 1, a + 1))
            a2 = (len(ts) - 1) * 3 + s
            f.append((a2, a2 + 1, base_in + a2 + 1, base_in + a2))
        buf.add(v, f, 0)
    # 內側暗色排氣道（薄殼）
    inner = [(-0.02, 0.300), (0.12, 0.286), (0.46, 0.268), (0.56, 0.315), (0.56, 0.300), (0.46, 0.255), (0.12, 0.272), (-0.02, 0.286)]
    iv, ifc = revolve_data(inner, axis='z', segs=28)
    buf.add(iv, ifc, 1)
    # 引擎端面（暗）
    ev, ef = revolve_data([(0.10, 0.24), (0.10, 0.001)], axis='z', segs=20)
    buf.add(ev, ef, 1)
    return buf


def build_gear_buf(kind, sgn, mats):
    """起落架支柱＋輪（幾何相對樞軸原點）。kind: 'nose' | 'main'。"""
    buf = MeshBuf()
    if kind == 'nose':
        piv = (0.0, -0.18, -1.20)
        axle = (0.0, -0.50, -1.50)
        wr, ww = 0.12, 0.085
    else:
        piv = (sgn * 0.33, -0.22, 0.85)
        axle = (sgn * 0.33, -0.50, 0.85)
        wr, ww = 0.12, 0.09
    # 支柱
    sv, sf = tube_data(piv, axle, 0.032, 0.026, sides=10, caps=True)
    buf.add(sv, sf, 0)
    # 扭力臂
    mid = (piv[0], lerp(piv[1], axle[1], 0.62), lerp(piv[2], axle[2], 0.62))
    bv, bf = box_data(0.024, 0.10, 0.05)
    buf.add(translate(bv, mid[0] + 0.03, mid[1], mid[2]), bf, 0)
    # 車輪（軸向 X）
    prof = [(-ww * 0.46, wr * 0.62), (-ww * 0.5, wr * 0.78), (-ww * 0.5, wr * 0.90),
            (-ww * 0.34, wr * 0.99), (ww * 0.34, wr * 0.99), (ww * 0.5, wr * 0.90),
            (ww * 0.5, wr * 0.78), (ww * 0.46, wr * 0.62), (ww * 0.3, wr * 0.60), (-ww * 0.3, wr * 0.60)]
    tv, tf = revolve_data(prof, axis='x', segs=20, center=axle)
    buf.add(tv, tf, 1)
    # 輪圈
    rim = [(-ww * 0.32, wr * 0.60), (-ww * 0.32, wr * 0.22), (ww * 0.32, wr * 0.22), (ww * 0.32, wr * 0.60)]
    rv, rf = revolve_data(rim, axis='x', segs=14, center=axle)
    buf.add(rv, rf, 2)
    # 輪叉（主輪外側簡化）
    return buf, piv


def build_door_buf(kind, sgn):
    buf = MeshBuf()
    if kind == 'nose':
        hx, y, zc, length, width = 0.26, -0.262, -1.50, 0.46, 0.24
    else:
        hx, y, zc, length, width = 0.48, -0.443, 0.85, 0.44, 0.26
    # 面板由鉸鏈向內側延伸（右門往 -X、左門往 +X）
    v, f = box_data(width, 0.016, length)
    cx = sgn * (hx - width * 0.5)
    buf.add(translate(v, cx, y, zc), f, 0)
    return buf, (sgn * hx, y, zc)


def build_detail_buf(mats_list, mats_map):
    """外掛：翼下掛架＋飛彈、翼尖滑軌＋飛彈、空速管、IRST、天線、航行燈。"""
    buf = MeshBuf()
    # 材質索引：0 paint, 1 panel, 2 dark, 3 metal, 4 glass, 5 lightRed, 6 lightGreen, 7 lightWhite
    # 翼下掛架＋飛彈
    for sgn in (-1.0, 1.0):
        # 掛架
        pv, pf = box_data(0.05, 0.14, 0.56)
        buf.add(translate(pv, sgn * 1.45, -0.215, 0.10), pf, 1)
        # 飛彈（沿 z，前端 -z）
        mis = [
            (-0.95, 0.004), (-0.90, 0.028), (-0.82, 0.050), (-0.70, 0.060),
            (0.70, 0.060), (0.84, 0.048), (0.92, 0.028), (0.95, 0.004),
        ]
        mv, mf = revolve_data(mis, axis='z', segs=14, center=(sgn * 1.45, -0.335, 0.0))
        buf.add(mv, mf, 0)
        # 彈翼 ×4（後段）
        for a in range(4):
            ang = math.pi * 0.5 * a + math.pi * 0.25
            fin = box_data(0.11, 0.012, 0.16) if a % 2 == 0 else box_data(0.012, 0.11, 0.16)
            fv = []
            c, s = math.cos(ang), math.sin(ang)
            for (x, y, z) in fin:
                # 以半徑偏移旋轉
                rr = 0.070 + abs(x) + abs(y)
                fv.append((sgn * 1.45 + c * (rr if abs(x) > abs(y) else 0.0) + (c * 0.075 if abs(x) > abs(y) else -s * 0.075 * 0),
                           -0.335 + s * (rr if abs(y) >= abs(x) else 0.0) + (s * 0.075 if abs(y) >= abs(x) else c * 0.075 * 0),
                           z + 0.80))
            buf.add(fv, fin[1], 2)
    # 翼尖滑軌＋飛彈
    for sgn in (-1.0, 1.0):
        rv, rf = box_data(0.055, 0.075, 0.72)
        buf.add(translate(rv, sgn * 2.95, -0.10, 0.72), rf, 1)
        mis = [
            (-1.25, 0.003), (-1.20, 0.020), (-1.12, 0.036), (-1.0, 0.042),
            (0.55, 0.042), (0.68, 0.032), (0.76, 0.018), (0.80, 0.003),
        ]
        mv, mf = revolve_data(mis, axis='z', segs=12, center=(sgn * 3.00, -0.10, 0.30))
        buf.add(mv, mf, 0)
        for a in range(4):
            ang = math.pi * 0.5 * a
            c, s = math.cos(ang), math.sin(ang)
            fin = box_data(0.085, 0.010, 0.12) if a % 2 == 0 else box_data(0.010, 0.085, 0.12)
            fv = []
            for (x, y, z) in fin:
                base_r = 0.075
                if abs(x) >= abs(y):
                    fv.append((sgn * 3.00 + c * base_r + x, -0.10 + s * base_r, z + 0.92))
                else:
                    fv.append((sgn * 3.00 + c * base_r, -0.10 + s * base_r + y, z + 0.92))
            buf.add(fv, fin[1], 2)
    # 空速管
    pv, pf = tube_data((0.0, -0.02, -3.04), (0.0, -0.02, -3.44), 0.014, 0.004, sides=8, caps=True)
    buf.add(pv, pf, 3)
    # IRST 光電球（機鼻上方）
    ir = []
    r_irst = 0.062
    for i in range(6):
        z = -2.36 + (-2.22 + 2.36) * i / 5.0
        rr = math.sqrt(max(0.0, r_irst * r_irst - (z + 2.29) ** 2))
        if i == 0 or i == 5:
            rr = 0.004
        ir.append(lift_super(0, 0, z, 0.0, fus_top(z) + 0.005 + rr * 0.35, rr, rr, npts=10, p=2.2))
    iv, ifc, _, _, _ = loft_rings(ir)
    buf.add(iv, ifc, 4)
    # 刀形天線（背脊前後各一）
    for z, hh in ((-0.95, 0.16), (0.55, 0.12)):
        av, af = box_data(0.014, hh, 0.12)
        buf.add(translate(av, 0.0, fus_top(z) + hh * 0.5 - 0.01, z), af, 1)
    for z in (-0.3, 0.9):
        w, h, cy = interp_keys(FUS_KEYS, z)
        av, af = box_data(0.014, 0.08, 0.10)
        buf.add(translate(av, 0.0, cy - h - 0.03, z), af, 1)
    # 航行燈（翼尖左紅右綠、尾白）
    lv, lf = box_data(0.022, 0.03, 0.05)
    buf.add(translate(lv, -2.935, -0.075, 0.66), lf, 5)
    buf.add(translate(lv, 2.935, -0.075, 0.66), lf, 6)
    buf.add(translate(lv, 0.0, 0.26, 1.685), lf, 7)
    return buf


# ── 攝影棚與渲染 ─────────────────────────────────────────────────────────────
def build_studio(mats, collection):
    fv, ff = box_data(60.0, 60.0, 0.05)
    floor = bpy.data.objects.new('studio_floor', None)
    me = bpy.data.meshes.new('studio_floor_mesh')
    me.from_pydata([gb((p[0], p[1] - 0.025, p[2])) for p in fv], [], ff)
    me.validate()
    me.materials.append(mats['floor'])
    floor.data = me
    collection.objects.link(floor)
    # 地板 box_data 轉換：x 右、y 前、z 上 → 轉完後厚度 y
    floor.location = (0.0, 0.0, 0.0)

    def add_area(name, loc, target, energy, sx, sy, color=(1.0, 1.0, 1.0)):
        ld = bpy.data.lights.new(name, 'AREA')
        ld.energy = energy
        ld.shape = 'RECTANGLE'
        ld.size = sx
        ld.size_y = sy
        ld.color = color
        ob = bpy.data.objects.new(name, ld)
        collection.objects.link(ob)
        ob.location = (loc[0], loc[1], loc[2])
        d = Vector(target) - Vector(loc)
        ob.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()
        return ob

    add_area('key_top', (1.0, 2.0, 6.5), (0.0, 0.5, 0.5), 1500.0, 7.0, 4.5, (1.0, 0.98, 0.95))
    add_area('fill_left', (-6.0, 4.0, 3.2), (0.0, 0.3, 0.4), 700.0, 3.5, 2.8, (0.86, 0.93, 1.0))
    add_area('rim_right', (5.5, -5.5, 3.8), (0.0, -0.8, 0.5), 1000.0, 3.0, 2.2, (0.84, 0.91, 1.0))
    add_area('front_low', (0.0, 8.0, 1.4), (0.0, 1.5, 0.3), 420.0, 4.0, 1.2, (1.0, 0.98, 0.95))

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

    jet_col = bpy.data.collections.new('Jet')
    studio_col = bpy.data.collections.new('Studio')
    scene.collection.children.link(jet_col)
    scene.collection.children.link(studio_col)

    mats = build_materials()
    root = emit_empty('gy1', (0, 0, 0), None, jet_col)

    # 機身（主體＋背脊＋進氣道）
    fus_buf = build_fuselage_buf(mats)
    emit_part('fuselage', (0, 0, 0), fus_buf, [mats['paint'], mats['dark']], root, jet_col, sharp_angle=42.0)

    # 翼面與控制面
    for sgn, side in ((-1.0, 'L'), (1.0, 'R')):
        wb = build_wing_buf(sgn)
        emit_part('wing' + side, (sgn * 0.72, -0.10, 0.0), wb, [mats['paint'], mats['orange']], root, jet_col, sharp_angle=38.0)
        eb = build_control_surface_buf(sgn, 0.86, 2.26, 1.55, 0.10)
        emit_part('elevon' + side, (sgn * 1.55, -0.10, 0.98), eb, [mats['paint']], root, jet_col, sharp_angle=38.0)
        ab = build_control_surface_buf(sgn, 2.28, 2.86, 2.57, 0.085)
        emit_part('aileron' + side, (sgn * 2.57, -0.10, 0.98), ab, [mats['paint']], root, jet_col, sharp_angle=38.0)
        cb = build_canard_buf(sgn)
        emit_part('canard' + side, (0, 0, 0), cb, [mats['paint']], root, jet_col, sharp_angle=38.0)
        fb = build_fin_buf(sgn)
        emit_part('fin' + side, (0, 0, 0), fb, [mats['paint'], mats['orange']], root, jet_col, sharp_angle=38.0)
        rb = build_rudder_buf(sgn)
        emit_part('rudder' + side, rudder_pivot(sgn), rb, [mats['paint']], root, jet_col, sharp_angle=38.0)

    # 噴嘴（原點 pivot z=1.88）
    nb = build_nozzle_buf()
    emit_part('nozzle', (0, 0, 1.88), nb, [mats['nozzle'], mats['dark']], root, jet_col, sharp_angle=42.0)

    # 座艙罩
    canopy_buf = build_canopy_buf()
    emit_part('canopy', (0, 0, 0), canopy_buf, [mats['glass']], root, jet_col, sharp_angle=60.0)

    # 起落架與艙門
    for kind, sgn, name in (('nose', 0.0, 'gearN'), ('main', -1.0, 'gearL'), ('main', 1.0, 'gearR')):
        gb_buf, piv = build_gear_buf(kind, sgn, mats)
        emit_part(name, piv, gb_buf, [mats['metal'], mats['tire'], mats['metal']], root, jet_col, sharp_angle=40.0)
    for kind, sgn, name in (('nose', -1.0, 'doorNL'), ('nose', 1.0, 'doorNR'),
                            ('main', -1.0, 'doorML'), ('main', 1.0, 'doorMR')):
        db_buf, piv = build_door_buf(kind, sgn)
        emit_part(name, piv, db_buf, [mats['paint']], root, jet_col, sharp_angle=40.0)

    # 外掛與細節（三種燈材質各自索引）
    detail_mats = [mats['paint'], mats['panel'], mats['dark'], mats['metal'], mats['glass'],
                   mats['lightRed'], mats['lightGreen'], mats['lightWhite']]
    dbuf = build_detail_buf(detail_mats, mats)
    emit_part('detail', (0, 0, 0), dbuf, detail_mats, root, jet_col, sharp_angle=40.0)

    build_studio(mats, studio_col)

    # 統計
    dg = bpy.context.evaluated_depsgraph_get()
    total_tris = 0
    per_obj = {}
    for ob in jet_col.objects:
        if ob.type != 'MESH':
            continue
        ev = ob.evaluated_get(dg)
        me = ev.to_mesh()
        me.calc_loop_triangles()
        n = len(me.loop_triangles)
        per_obj[ob.name] = n
        total_tris += n
        ev.to_mesh_clear()

    # GLB 匯出
    glb_path = os.path.join(out_dir, 'gy1.glb')
    bpy.ops.object.select_all(action='DESELECT')
    for ob in jet_col.objects:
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

    # 渲染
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
        scene.render.resolution_x = res_w
        scene.render.resolution_y = res_h
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = 'PNG'
        try:
            scene.view_settings.view_transform = 'AgX'
            scene.view_settings.look = 'AgX - Medium High Contrast'
        except Exception:
            pass
        cams = [
            ('jet_hero', make_camera('cam_hero', (5.6, 7.2, 3.1), (0.0, 0.3, 0.35), 50.0, studio_col)),
            ('jet_rear', make_camera('cam_rear', (-5.2, -7.0, 2.9), (0.0, -0.4, 0.35), 50.0, studio_col)),
            ('jet_top', make_camera('cam_top', (0.2, 0.6, 11.0), (0.0, 0.2, 0.0), 44.0, studio_col)),
        ]
        for fname, cam in cams:
            scene.camera = cam
            scene.render.filepath = os.path.join(out_dir, fname + '.png')
            bpy.ops.render.render(write_still=True)
            render_files.append(fname + '.png')

    blend_path = os.path.join(out_dir, 'gy1.blend')
    try:
        bpy.context.preferences.filepaths.save_version = 0
    except Exception:
        pass
    try:
        bpy.ops.wm.save_as_mainfile(filepath=blend_path, compress=True)
    except Exception as e:
        print('save blend failed:', e)

    stats = {
        'tool': 'build_jet.py',
        'blender_version': bpy.app.version_string,
        'triangles_total': total_tris,
        'objects': len(per_obj),
        'tris_by_object': per_obj,
        'parts': sorted(per_obj.keys()),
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

    print('=== JET BUILD OK ===')
    print(json.dumps({k: stats[k] for k in ('triangles_total', 'objects', 'glb_bytes', 'renders', 'build_seconds')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
