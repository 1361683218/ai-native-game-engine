#!/usr/bin/env python3
"""程序化生成一个半圆石拱 glTF，避免用方块拼出台阶状假拱。

输出：assets/models/stone_arch/stone_arch.gltf + stone_arch.bin
- 网格：矩形截面沿半圆扫掠，64 段；四个侧面 + 两端封口，独立法线与 UV。
- 材质：复用 FortModule 石墙 albedo 贴图 + PBR 参数，拱体不是塑料灰环。
- 坐标：局部 XY 平面成拱，中心 (0, 0)，半径 R=6.6，拱脚 y=0、拱顶 y=6.6，
  Z 深度 ±0.45；场景里整体平移到主体背后即可。
"""
from __future__ import annotations

import json
import math
import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "assets" / "models" / "stone_arch"
TEX_URI = "../FortModule/textures/modular_fort_01_wall_diff_1k.jpg"

R = 6.6
RADIAL_HALF = 0.45
DEPTH_HALF = 0.45
SEGMENTS = 64


def build_mesh():
    positions: list[list[float]] = []
    normals: list[list[float]] = []
    uvs: list[list[float]] = []
    indices: list[int] = []

    def add_quad(a, b, c, d, n, quad_uvs):
        """按外法线自动修正绕序，加入一个四边形（两个三角形）。"""
        u = [b[i] - a[i] for i in range(3)]
        v = [c[i] - a[i] for i in range(3)]
        cross = [u[1] * v[2] - u[2] * v[1],
                 u[2] * v[0] - u[0] * v[2],
                 u[0] * v[1] - u[1] * v[0]]
        if sum(cross[i] * n[i] for i in range(3)) < 0:
            a, b, c, d = a, d, c, b
            quad_uvs = [quad_uvs[0], quad_uvs[3], quad_uvs[2], quad_uvs[1]]
        base = len(positions)
        positions.extend([a, b, c, d])
        normals.extend([n] * 4)
        uvs.extend(quad_uvs)
        indices.extend([base, base + 1, base + 2, base, base + 2, base + 3])

    def point(theta, radius, z):
        return [math.cos(theta) * radius, math.sin(theta) * radius, z]

    inner, outer = R - RADIAL_HALF, R + RADIAL_HALF
    zlo, zhi = -DEPTH_HALF, DEPTH_HALF

    for i in range(SEGMENTS):
        t0 = math.pi * i / SEGMENTS
        t1 = math.pi * (i + 1) / SEGMENTS
        tm = (t0 + t1) * 0.5
        radial = [math.cos(tm), math.sin(tm), 0.0]
        u0, u1 = t0 / math.pi, t1 / math.pi

        # 外弧面 / 内弧面：u 沿弧长，v 沿深度。
        add_quad(point(t0, outer, zlo), point(t1, outer, zlo),
                 point(t1, outer, zhi), point(t0, outer, zhi), radial,
                 [[u0, 0.0], [u1, 0.0], [u1, 1.0], [u0, 1.0]])
        add_quad(point(t0, inner, zlo), point(t1, inner, zlo),
                 point(t1, inner, zhi), point(t0, inner, zhi),
                 [-radial[0], -radial[1], 0.0],
                 [[u0, 0.0], [u1, 0.0], [u1, 1.0], [u0, 1.0]])

        # 前 / 后切面：u 沿弧长，v 沿径向厚度。
        add_quad(point(t0, inner, zhi), point(t1, inner, zhi),
                 point(t1, outer, zhi), point(t0, outer, zhi), [0.0, 0.0, 1.0],
                 [[u0, 0.0], [u1, 0.0], [u1, 1.0], [u0, 1.0]])
        add_quad(point(t0, inner, zlo), point(t1, inner, zlo),
                 point(t1, outer, zlo), point(t0, outer, zlo), [0.0, 0.0, -1.0],
                 [[u0, 0.0], [u1, 0.0], [u1, 1.0], [u0, 1.0]])

    # 两端封口：法线沿 ±切线。
    cap_uv = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
    add_quad(point(0.0, inner, zlo), point(0.0, outer, zlo),
             point(0.0, outer, zhi), point(0.0, inner, zhi), [0.0, -1.0, 0.0], cap_uv)
    add_quad(point(math.pi, inner, zlo), point(math.pi, outer, zlo),
             point(math.pi, outer, zhi), point(math.pi, inner, zhi), [0.0, 1.0, 0.0], cap_uv)

    return positions, normals, uvs, indices


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    positions, normals, uvs, indices = build_mesh()

    pos_bytes = b"".join(struct.pack("<3f", *p) for p in positions)
    nor_bytes = b"".join(struct.pack("<3f", *n) for n in normals)
    uv_bytes = b"".join(struct.pack("<2f", *t) for t in uvs)
    idx_bytes = b"".join(struct.pack("<H", i) for i in indices)
    # 每个 bufferView 起始地址按 4 字节对齐。
    while len(pos_bytes) % 4:
        pos_bytes += b"\x00"
    while len(nor_bytes) % 4:
        nor_bytes += b"\x00"
    while len(uv_bytes) % 4:
        uv_bytes += b"\x00"
    while len(idx_bytes) % 4:
        idx_bytes += b"\x00"
    blob = pos_bytes + nor_bytes + uv_bytes + idx_bytes
    (OUT_DIR / "stone_arch.bin").write_bytes(blob)

    nor_off = len(pos_bytes)
    uv_off = nor_off + len(nor_bytes)
    idx_off = uv_off + len(uv_bytes)
    xs = [p[0] for p in positions]
    ys = [p[1] for p in positions]
    zs = [p[2] for p in positions]

    gltf = {
        "asset": {"version": "2.0", "generator": "native-engine tools/make_stone_arch.py"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "name": "stone_arch"}],
        "meshes": [{
            "name": "stone_arch_mesh",
            "primitives": [{
                "attributes": {"POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 2},
                "indices": 3,
                "material": 0,
            }],
        }],
        "materials": [{
            "name": "weathered_stone",
            "pbrMetallicRoughness": {
                "baseColorTexture": {"index": 0},
                "baseColorFactor": [0.52, 0.48, 0.44, 1.0],
                "metallicFactor": 0.0,
                "roughnessFactor": 0.92,
            },
        }],
        "images": [{"uri": TEX_URI}],
        "samplers": [{"magFilter": 9729, "minFilter": 9987, "wrapS": 10497, "wrapT": 10497}],
        "textures": [{"sampler": 0, "source": 0}],
        "buffers": [{"byteLength": len(blob), "uri": "stone_arch.bin"}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes), "target": 34962},
            {"buffer": 0, "byteOffset": nor_off, "byteLength": len(nor_bytes), "target": 34962},
            {"buffer": 0, "byteOffset": uv_off, "byteLength": len(uv_bytes), "target": 34962},
            {"buffer": 0, "byteOffset": idx_off, "byteLength": len(idx_bytes), "target": 34963},
        ],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": len(positions), "type": "VEC3",
             "min": [min(xs), min(ys), min(zs)], "max": [max(xs), max(ys), max(zs)]},
            {"bufferView": 1, "componentType": 5126, "count": len(normals), "type": "VEC3"},
            {"bufferView": 2, "componentType": 5126, "count": len(uvs), "type": "VEC2"},
            {"bufferView": 3, "componentType": 5123, "count": len(indices), "type": "SCALAR"},
        ],
    }
    (OUT_DIR / "stone_arch.gltf").write_text(
        json.dumps(gltf, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"生成 stone_arch.gltf: {len(positions)} 顶点 / {len(indices) // 3} 三角形 / "
          f"{len(blob) // 1024}KB（带石墙贴图）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
