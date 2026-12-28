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
import zlib
import struct
import argparse
import numpy as np
from mathutils import Vector, Matrix, Euler

# 細節貼圖（normal／albedo／ORM）每張平鋪覆蓋的實際尺寸（公尺）：UV 以絕對座標除以這個值。
TEX_TILE_M = 1.2

# ── 參數 ────────────────────────────────────────────────────────────────────
def parse_args():
    argv = sys.argv
    args = argv[argv.index('--') + 1:] if '--' in argv else []
    p = argparse.ArgumentParser()
    p.add_argument('--out', default='out')
    p.add_argument('--samples', type=int, default=36)
    p.add_argument('--res', default='960x600')
    p.add_argument('--tex', type=int, default=512)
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
        'nozzle': make_mat('JetNozzle', (0.160, 0.150, 0.140, 1.0), metallic=0.70, roughness=0.48, culling=False),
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
    # UV：立方投影（以絕對遊戲座標／TEX_TILE_M），細節貼圖以真實尺寸平鋪、跨分件連續。
    uv_layer = me.uv_layers.new(name='UVMap')
    npoly = min(len(me.polygons), len(buf.f))
    for pi in range(npoly):
        face = buf.f[pi]
        p0, p1, p2 = buf.v[face[0]], buf.v[face[1]], buf.v[face[2]]
        e1x, e1y, e1z = p1.x - p0.x, p1.y - p0.y, p1.z - p0.z
        e2x, e2y, e2z = p2.x - p0.x, p2.y - p0.y, p2.z - p0.z
        nx = e1y * e2z - e1z * e2y
        ny = e1z * e2x - e1x * e2z
        nz = e1x * e2y - e1y * e2x
        ax, ay, az = abs(nx), abs(ny), abs(nz)
        poly = me.polygons[pi]
        ls = poly.loop_start
        for k, vi in enumerate(face):
            co = buf.v[vi]
            if ax >= ay and ax >= az:
                uvv = (co.y / TEX_TILE_M, co.z / TEX_TILE_M)
            elif ay >= az:
                uvv = (co.x / TEX_TILE_M, co.z / TEX_TILE_M)
            else:
                uvv = (co.x / TEX_TILE_M, co.y / TEX_TILE_M)
            uv_layer.data[ls + k].uv = uvv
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


def rotate_z(verts, ang, cx=0.0, cy=0.0):
    c, s = math.cos(ang), math.sin(ang)
    out = []
    for (x, y, z) in verts:
        dx, dy = x - cx, y - cy
        out.append((cx + dx * c - dy * s, cy + dx * s + dy * c, z))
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
    (1.62, 0.350, 0.300, -0.005),
    (1.88, 0.285, 0.240, 0.000),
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

    # 兩側進氣道（翼根下方融合式進氣口；前端面深色）
    for sgn in (-1.0, 1.0):
        keys = [
            (-0.84, 0.24, 0.600, -0.36, -0.095),
            (-0.62, 0.22, 0.600, -0.36, -0.10),
            (-0.15, 0.20, 0.560, -0.33, -0.11),
            (0.45, 0.18, 0.470, -0.27, -0.15),
        ]
        ducts = []
        for (z, xi, xo, yb, yt) in keys:
            cx = sgn * (xi + xo) * 0.5
            hw = (xo - xi) * 0.5
            cy = (yb + yt) * 0.5
            hh = (yt - yb) * 0.5
            ring = lift_super(0, 0, z, cx, cy, hw, hh, npts=16, p=2.3)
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
    xs = [0.40, 0.72, 1.15, 1.70, 2.25, 2.52, 2.62, 2.92]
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
                ro.append(Vector((math.cos(a) * (r + 0.011), math.sin(a) * (r + 0.011), 1.88 + t * 0.56)))
                ri.append(Vector((math.cos(a) * (r - 0.011), math.sin(a) * (r - 0.011), 1.88 + t * 0.56)))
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
    # 內側暗色排氣道（薄殼；中心 z=1.88）
    inner = [(-0.02, 0.300), (0.12, 0.286), (0.46, 0.268), (0.56, 0.315), (0.56, 0.300), (0.46, 0.255), (0.12, 0.272), (-0.02, 0.286)]
    iv, ifc = revolve_data(inner, axis='z', segs=28, center=(0, 0, 1.88))
    buf.add(iv, ifc, 1)
    # 引擎端面（暗）
    ev, ef = revolve_data([(0.10, 0.24), (0.10, 0.001)], axis='z', segs=20, center=(0, 0, 1.88))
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
        # 彈翼 ×4（後段，X 形）
        for a in range(4):
            ang = math.pi * 0.5 * a + math.pi * 0.25
            rad0, rad1 = 0.062, 0.172
            fin_v, fin_f = box_data(rad1 - rad0, 0.012, 0.16)
            fin_v = translate(fin_v, (rad0 + rad1) * 0.5, 0.0, 0.0)
            fin_v = rotate_z(fin_v, ang)
            fin_v = translate(fin_v, sgn * 1.45, -0.335, 0.80)
            buf.add(fin_v, fin_f, 2)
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
            rad0, rad1 = 0.066, 0.150
            fin_v, fin_f = box_data(rad1 - rad0, 0.010, 0.12)
            fin_v = translate(fin_v, (rad0 + rad1) * 0.5, 0.0, 0.0)
            fin_v = rotate_z(fin_v, ang)
            fin_v = translate(fin_v, sgn * 3.00, -0.10, 0.92)
            buf.add(fin_v, fin_f, 2)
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
    # 地板：遊戲座標 x-z 水平面（厚 0.05，頂面 y = -0.625＝輪胎底）
    fv, ff = box_data(60.0, 0.05, 60.0)
    me = bpy.data.meshes.new('studio_floor_mesh')
    me.from_pydata([gb((p[0], p[1] - 0.650, p[2])) for p in fv], [], ff)
    me.validate()
    me.materials.append(mats['floor'])
    floor = bpy.data.objects.new('studio_floor', me)
    collection.objects.link(floor)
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


# ── 細節貼圖（Albedo／Normal／Roughness／Metallic／AO）：程序化可平鋪 ────────────
def _u8(a):
    return np.clip(a * 255.0 + 0.5, 0, 255).astype(np.uint8)


def _write_png(path, rgb):
    h, w, _ = rgb.shape
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        raw.extend(rgb[y].tobytes())

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)

    ihdr = struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n')
        f.write(chunk(b'IHDR', ihdr))
        f.write(chunk(b'IDAT', zlib.compress(bytes(raw), 9)))
        f.write(chunk(b'IEND', b''))


def _pblur(a, sig_u, sig_v=None):
    """週期性高斯模糊（FFT），讓貼圖四邊可平鋪。"""
    if sig_v is None:
        sig_v = sig_u
    h, w = a.shape
    fy = np.fft.fftfreq(h)[:, None]
    fx = np.fft.fftfreq(w)[None, :]
    k = np.exp(-2.0 * (np.pi ** 2) * ((sig_u * fx) ** 2 + (sig_v * fy) ** 2))
    return np.real(np.fft.ifft2(np.fft.fft2(a) * k)).astype(np.float32)


def _sstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0 if e1 != e0 else 1e-9), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _groove(d, w):
    """距離 d 處的溝槽遮罩：中心 1、外緣 0。"""
    return 1.0 - _sstep(w * 0.45, w * 1.7, d)


def _srgb_u8(lin):
    c = np.clip(lin, 0.0, 1.0)
    s = np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1.0 / 2.4) - 0.055)
    return _u8(s)


# albedo 家族：(hex 顏色, 基準粗糙度, 基準金屬度, 是否掉漆露金屬, ORM 家族)
TEX_FAMILY = {
    'paint':  ('#c8ccd1', 0.36, 0.30, True,  'paint'),
    'orange': ('#e2571a', 0.34, 0.25, True,  'paint'),
    'panel':  ('#6f757d', 0.44, 0.45, True,  'paint'),
    'metal':  ('#adb3ba', 0.30, 1.00, False, 'metal'),
    'dark':   ('#27292e', 0.52, 0.35, False, 'dark'),
    'nozzle': ('#6f6b68', 0.46, 0.75, False, 'nozzle'),
    'tire':   ('#1e1e1f', 0.86, 0.00, False, 'rubber'),
}
# Blender 材質鍵 → albedo 家族
TEX_MAT_FAMILY = {
    'paint': 'paint', 'orange': 'orange', 'panel': 'panel', 'metal': 'metal',
    'dark': 'dark', 'nozzle': 'nozzle', 'tire': 'tire',
}


def build_detail_maps(size):
    """產生一張可平鋪的蒙皮細節母圖：面板縫、鉚釘、檢修蓋、百葉通風口、刮痕與微表面起伏。"""
    rng = np.random.RandomState(20260707)
    n = max(64, int(size))
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    u = (xx + 0.5) / n
    v = (yy + 0.5) / n

    def wrapd(a, b):
        d = np.abs(a - b)
        return np.minimum(d, 1.0 - d)

    # 面板縫：兩欄錯位排列（垂直縫 u=0／0.5；左欄水平縫 v=0.27、右欄 v=0.79）
    d_vert = np.minimum(wrapd(u, 0.0), wrapd(u, 0.5))
    row_seam = np.where(u < 0.5, 0.27, 0.79)
    d_horz = wrapd(v, row_seam)
    seam = _groove(np.minimum(d_vert, d_horz), 0.0032)
    col = (u >= 0.5).astype(np.float32)
    tone = np.where(col < 0.5, np.where(v < 0.27, -0.55, 0.35), np.where(v < 0.79, 0.8, -0.35)).astype(np.float32)

    # 鉚釘（沿焊縫兩側交錯排列）
    rivets = []
    for sx in (0.0, 0.5):
        for side in (-1.0, 1.0):
            t = 0.026 if side > 0 else 0.0
            while t < 1.0:
                if rng.uniform() > 0.06:
                    jx, jy = rng.uniform(-0.0012, 0.0012, 2)
                    rivets.append((sx + 0.011 * side + jx, t + jy, 0.0042, 0.9))
                t += 0.052
    for colx, sy in ((0.0, 0.27), (0.5, 0.79)):
        for side in (-1.0, 1.0):
            t = colx + (0.026 if side > 0 else 0.0)
            while t < colx + 0.49:
                if rng.uniform() > 0.06:
                    jx, jy = rng.uniform(-0.0012, 0.0012, 2)
                    rivets.append((t + jx, sy + 0.011 * side + jy, 0.0042, 0.9))
                t += 0.052

    def rrect(ux, vy, hw, hh, rad):
        qx = np.abs(wrapd(u, ux)) - (hw - rad)
        qy = np.abs(wrapd(v, vy)) - (hh - rad)
        ax = np.maximum(qx, 0.0)
        ay = np.maximum(qy, 0.0)
        return np.sqrt(ax * ax + ay * ay) + np.minimum(np.maximum(qx, qy), 0.0) - rad

    # 檢修蓋（左欄下半）與百葉通風口（右欄上半）輪廓與加大的固定扣
    hatch_d = rrect(0.27, 0.68, 0.085, 0.05, 0.016)
    hatch_b = _groove(np.abs(hatch_d), 0.0026)
    hatch_in = _sstep(0.0, -0.004, hatch_d)
    for (hx, hy) in ((0.208, 0.65), (0.332, 0.65), (0.208, 0.71), (0.332, 0.71)):
        rivets.append((hx, hy, 0.0055, 1.25))
    louver_d = rrect(0.75, 0.17, 0.06, 0.034, 0.012)
    louver_b = _groove(np.abs(louver_d), 0.0024)
    louver_in = _sstep(0.0, -0.003, louver_d)
    slots = np.zeros((n, n), np.float32)
    for i in range(5):
        sv = 0.17 + (i - 2) * 0.0105
        slots = np.maximum(slots, _groove(np.abs(v - sv), 0.0017) * louver_in)

    rivet_dome = np.zeros((n, n), np.float32)
    rivet_ring = np.zeros((n, n), np.float32)
    for (rx, ry, rr, rh) in rivets:
        dxa = u - rx
        dxa -= np.round(dxa)
        dya = v - ry
        dya -= np.round(dya)
        dist = np.sqrt(dxa * dxa + dya * dya)
        dome = 1.0 - _sstep(rr * 0.25, rr, dist)
        rivet_dome = np.maximum(rivet_dome, dome * (rh * 0.4))
        ring = _groove(np.abs(dist - rr * 1.08), rr * 0.45)
        rivet_ring = np.maximum(rivet_ring, ring)

    # 刮痕（細線，週期性）
    scratch = np.zeros((n, n), np.float32)
    for _ in range(26):
        x0, y0 = rng.uniform(0.0, 1.0, 2)
        ang = rng.uniform(0.0, math.pi)
        ln = rng.uniform(0.012, 0.06)
        c, s = math.cos(ang), math.sin(ang)
        dx = u - x0
        dx -= np.round(dx)
        dy = v - y0
        dy -= np.round(dy)
        along = dx * c + dy * s
        perp = -dx * s + dy * c
        t = np.clip(along / ln, 0.0, 1.0)
        ex = along - t * ln
        dist = np.sqrt(perp * perp + ex * ex)
        scratch = np.maximum(scratch, _groove(dist, 0.0011) * rng.uniform(0.45, 0.95))

    # 微表面：細顆粒、拉絲條紋、大尺度起伏（油罐效應）
    grain = _pblur(rng.randn(n, n).astype(np.float32), 1.3)
    grain /= (np.std(grain) + 1e-6)
    streak = _pblur(rng.randn(n, n).astype(np.float32), 16.0, 1.1)
    streak /= (np.std(streak) + 1e-6)
    lowfreq = _pblur(rng.randn(n, n).astype(np.float32), 38.0, 38.0)
    lowfreq /= (np.std(lowfreq) + 1e-6)
    grime = np.clip(0.5 + 0.28 * streak + 0.22 * lowfreq, 0.0, 1.0) * (0.35 + 0.65 * seam)
    grime_w = np.clip(0.5 + 0.30 * streak + 0.20 * lowfreq, 0.0, 1.0)

    # 高度場 → 切線空間法線（OpenGL／glTF：+Y 朝上）
    H = (0.14 * lowfreq - 0.62 * seam - 0.55 * hatch_b - 0.50 * louver_b - 0.62 * slots
         + 0.52 * rivet_dome - 0.32 * scratch + 0.012 * grain)
    du = (np.roll(H, -1, axis=1) - np.roll(H, 1, axis=1)) * 0.5
    dv = (np.roll(H, -1, axis=0) - np.roll(H, 1, axis=0)) * 0.5
    NS = 3.2
    nx = -du * NS
    ny = dv * NS
    nz = np.ones_like(nx)
    inv = 1.0 / np.sqrt(nx * nx + ny * ny + nz * nz)
    normal = np.stack([_u8(nx * inv * 0.5 + 0.5), _u8(ny * inv * 0.5 + 0.5), _u8(nz * inv * 0.5 + 0.5)], axis=2)

    # 遮蔽（AO）
    seam_soft = _pblur(seam, 1.6)
    ao = (1.0 - 0.50 * seam_soft - 0.42 * _pblur(hatch_b, 1.2) - 0.42 * _pblur(louver_b, 1.2)
          - 0.55 * _pblur(slots, 1.0) - 0.22 * _pblur(rivet_ring, 0.8) - 0.10 * grime_w * seam_soft)
    ao = _pblur(ao, 1.0)
    ao = np.clip(ao, 0.30, 1.0)

    return {
        'n': n, 'seam': seam, 'tone': tone, 'hatch_b': hatch_b, 'hatch_in': hatch_in,
        'louver_b': louver_b, 'louver_in': louver_in, 'slots': slots,
        'rivet_dome': rivet_dome, 'rivet_ring': rivet_ring, 'scratch': scratch,
        'grain': grain, 'grime': grime, 'grime_w': grime_w, 'ao': ao, 'normal': normal,
    }


def write_detail_textures(out_dir, size):
    """把細節貼圖寫成 PNG（albedo 逐材質家族著色、normal 共用、ORM 依表面類型分組），回傳檔案清單。"""
    tex_dir = os.path.join(out_dir, 'tex')
    os.makedirs(tex_dir, exist_ok=True)
    m = build_detail_maps(size)
    files = []
    normal_path = os.path.join(tex_dir, 'jet_detail_normal.png')
    _write_png(normal_path, m['normal'])
    files.append(normal_path)
    n = m['n']
    written_orm = set()
    for fam, spec in TEX_FAMILY.items():
        hex_col, rough0, metal0, wear, orm_key = spec
        base = np.array(hex_linear(hex_col)[:3], np.float32)
        metal_rgb = np.array([0.42, 0.45, 0.49], np.float32)
        lit = np.ones((n, n), np.float32)
        lit *= 1.0 + 0.040 * m['tone']
        lit *= 1.0 - 0.48 * m['seam'] - 0.28 * m['hatch_b'] - 0.28 * m['louver_b'] - 0.55 * m['slots']
        lit *= 1.0 - 0.18 * m['louver_in'] * (1.0 - 0.6 * m['slots']) - 0.05 * m['hatch_in']
        lit *= 1.0 - 0.22 * m['rivet_ring'] + 0.05 * m['rivet_dome']
        lit *= 1.0 - 0.07 * m['grime'] - 0.05 * (m['grime_w'] - 0.5)
        lit *= 1.0 + 0.012 * m['grain']
        col_lin = base[None, None, :] * np.clip(lit, 0.35, 1.25)[:, :, None]
        if wear:
            sc = np.clip(m['scratch'] * 0.85, 0.0, 1.0)[:, :, None]
            col_lin = col_lin * (1.0 - sc) + metal_rgb[None, None, :] * sc
        else:
            col_lin = col_lin * (1.0 + 0.10 * m['scratch'])[:, :, None]
        alb_path = os.path.join(tex_dir, 'jet_%s_albedo.png' % fam)
        _write_png(alb_path, _srgb_u8(col_lin))
        files.append(alb_path)

        # ORM：R＝AO，G＝roughness，B＝metallic（同 orm_key 的家族共用一張）
        if orm_key not in written_orm:
            written_orm.add(orm_key)
            rough = (rough0 + 0.030 * m['tone'] + 0.24 * m['seam'] + 0.16 * m['hatch_b']
                     + 0.14 * m['louver_b'] + 0.26 * m['slots'] + 0.10 * m['rivet_ring']
                     + 0.05 * m['grime_w'] - 0.10 * m['scratch'] + 0.012 * m['grain'])
            metal = (metal0 + 0.05 * m['tone'] - 0.16 * m['seam'] - 0.05 * m['grime']
                     + (0.55 if wear else 0.04) * m['scratch'])
            orm = np.stack([_u8(m['ao']), _u8(np.clip(rough, 0.04, 1.0)), _u8(np.clip(metal, 0.0, 1.0))], axis=2)
            orm_path = os.path.join(tex_dir, 'jet_%s_orm.png' % orm_key)
            _write_png(orm_path, orm)
            files.append(orm_path)
    return files


def apply_detail_textures(mats, out_dir):
    """把細節貼圖接進各材質的 Principled BSDF（Base Color／Normal／Roughness／Metallic／AO）。"""
    tex_dir = os.path.join(out_dir, 'tex')

    def load_img(name, srgb):
        p = os.path.join(tex_dir, name)
        img = bpy.data.images.load(p, check_existing=True)
        try:
            img.colorspace_settings.name = 'sRGB' if srgb else 'Non-Color'
        except Exception:
            pass
        return img

    nrm = load_img('jet_detail_normal.png', False)

    def gltf_occ_group():
        grp = bpy.data.node_groups.get('glTF Material Output')
        if grp is None:
            grp = bpy.data.node_groups.new('glTF Material Output', 'ShaderNodeTree')
            try:
                grp.interface.new_socket(name='Occlusion', in_out='INPUT', socket_type='NodeSocketFloat')
            except Exception:
                pass
        return grp

    for key, fam in TEX_MAT_FAMILY.items():
        material = mats.get(key)
        if material is None or material.node_tree is None:
            continue
        orm_key = TEX_FAMILY[fam][4]
        alb = load_img('jet_%s_albedo.png' % fam, True)
        orm = load_img('jet_%s_orm.png' % orm_key, False)
        nt = material.node_tree
        bsdf = nt.nodes.get('Principled BSDF')
        if bsdf is None:
            continue
        ta = nt.nodes.new('ShaderNodeTexImage')
        ta.image = alb
        ta.location = (-640, 320)
        nt.links.new(ta.outputs['Color'], bsdf.inputs['Base Color'])
        tn = nt.nodes.new('ShaderNodeTexImage')
        tn.image = nrm
        tn.location = (-640, 40)
        nm = nt.nodes.new('ShaderNodeNormalMap')
        nm.location = (-340, 40)
        nm.inputs['Strength'].default_value = 1.0
        nt.links.new(tn.outputs['Color'], nm.inputs['Color'])
        nt.links.new(nm.outputs['Normal'], bsdf.inputs['Normal'])
        to = nt.nodes.new('ShaderNodeTexImage')
        to.image = orm
        to.location = (-640, -260)
        sep = nt.nodes.new('ShaderNodeSeparateColor')
        sep.location = (-340, -260)
        nt.links.new(to.outputs['Color'], sep.inputs['Color'])
        nt.links.new(sep.outputs['Green'], bsdf.inputs['Roughness'])
        nt.links.new(sep.outputs['Blue'], bsdf.inputs['Metallic'])
        try:
            gn = nt.nodes.new('ShaderNodeGroup')
            gn.node_tree = gltf_occ_group()
            gn.location = (-340, -560)
            nt.links.new(sep.outputs['Red'], gn.inputs['Occlusion'])
        except Exception:
            pass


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
    tex_files = []
    if args.tex and args.tex > 0:
        tex_files = write_detail_textures(out_dir, args.tex)
        apply_detail_textures(mats, out_dir)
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
            export_lights=False, export_yup=True, export_animations=False,
            export_tangents=True)
    except TypeError:
        bpy.ops.export_scene.gltf(filepath=glb_path, export_format='GLB', use_selection=True, export_tangents=True)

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
            ('jet_top', make_camera('cam_top', (0.0, 0.05, 15.2), (0.0, 0.05, 0.0), 50.0, studio_col)),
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
        'texture_tile_m': TEX_TILE_M,
        'textures': [os.path.relpath(p, out_dir).replace('\\', '/') for p in tex_files],
        'texture_bytes': {os.path.basename(p): os.path.getsize(p) for p in tex_files},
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
