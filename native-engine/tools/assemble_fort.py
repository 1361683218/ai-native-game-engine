"""把 Poly Haven 的散落式堡垒模块拼装成闭合八边形城堡。

用法：python3 tools/assemble_fort.py [--radius 17.6] [--name fortress]
输出：scenes/<name>.json

FortModule 资产在 glTF 里是"模块展示布局"（22 个组件散布在 50x50 米），
每个组件 1-3 个 primitive。这里按类型把墙段 / 转角 / 塔楼重新摆位：

  八边形边长 = 2 * R * tan(pi/8)，R=17.6 时边长 14.58m
  ≈ 资产墙段实长 14.56m → 墙段首尾相接，无缺口。

关键坑：实体旋转后，几何中心的补偿必须同步旋转：
  pos = target - Ry(yaw) * center
早期版本直接用 target - center，墙段旋转后整体偏移，接缝永远对不上。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from scene_model import blank_scene, new_light  # noqa: E402

MODEL_PATH = "assets/models/FortModule/FortModule.gltf"
GLTF_PATH = ROOT / MODEL_PATH


def module_groups() -> list[dict]:
    """从 glTF 读出 (name, primitive indices, 几何中心, 包围盒尺寸) 分组。"""
    d = json.loads(GLTF_PATH.read_text(encoding="utf-8"))
    groups: list[dict] = []
    sub = 0
    for node in d.get("nodes", []):
        mi = node.get("mesh")
        if mi is None:
            continue
        prims = d["meshes"][mi]["primitives"]
        inds = []
        lo = [1e9] * 3
        hi = [-1e9] * 3
        center = [0.0, 0.0, 0.0]
        for p in prims:
            acc = d["accessors"][p["attributes"]["POSITION"]]
            for j in range(3):
                lo[j] = min(lo[j], acc["min"][j])
                hi[j] = max(hi[j], acc["max"][j])
                center[j] += (acc["min"][j] + acc["max"][j]) / 2
            inds.append(sub)
            sub += 1
        n = len(prims)
        groups.append({
            "name": node.get("name", f"module_{mi}"),
            "mesh": mi,
            "primitives": inds,
            "center": [c / n for c in center],
            "size": [hi[j] - lo[j] for j in range(3)],
        })
    return groups


def place(scene: dict, g: dict, target: list[float], yaw_deg: float,
          scale: float = 1.0, eid: str | None = None, prims: list[int] | None = None) -> None:
    """把一个模块放到 target，几何中心按旋转后的位置反向补偿。"""
    # Ry(yaw) * center：列主序 rotate_y 为 (c*x + s*z, y, -s*x + c*z)
    a = math.radians(yaw_deg)
    c, s = math.cos(a), math.sin(a)
    cx, cy, cz = g["center"]
    rc = [cx * c + cz * s, cy, -cx * s + cz * c]
    pos = [target[j] - rc[j] * scale for j in range(3)]
    for pi in (prims if prims is not None else g["primitives"]):
        scene["entities"].append({
            "id": f"{eid or g['name']}_{pi}", "shape": "cube", "model": MODEL_PATH,
            "primitive": pi, "ignore_node_transform": True,
            "position": [round(v, 4) for v in pos],
            "scale": [scale, scale, scale], "rotation": [0.0, yaw_deg, 0.0],
            "color": [1.0, 1.0, 1.0], "metallic": 0.0, "roughness": 1.0,
            "emissive": 0.0, "spin": 0.0,
        })


def build(radius: float = 17.6, name: str = "fortress") -> dict:
    groups = module_groups()
    by_name = {g["name"].replace("modular_fort_01_", ""): g for g in groups}
    scene = blank_scene(name, "sunset")
    scene["description"] = "闭合八边形城堡：22 个 CC0 建筑模块重新摆位，可低机位漫游"
    scene["entities"][0]["size"] = 130.0
    scene["entities"][0]["color"] = [0.42, 0.40, 0.37]
    # 复用堡垒墙砖贴图做内场石砖地（每 4m 一块，UV 在 plane 里按尺寸重复）
    scene["entities"][0]["texture"] = (
        "assets/models/FortModule/textures/modular_fort_01_wall_diff_1k.jpg"
    )
    scene["light"] = {
        "direction": [-0.35, 0.82, 0.45], "color": [1.0, 0.79, 0.58],
        "intensity": 3.6, "sun_disc": 3.2,
    }
    # 注意：雾参数必须从 scene.fog 读；写进 post 会被 scene.rs 忽略
    scene["fog"] = {
        "color": [0.36, 0.28, 0.30], "density": 0.0035, "height_falloff": 0.05,
        "scatter_g": 0.7, "inscatter": 0.9, "start": 40.0,
        "max_distance": 150.0, "steps": 16,
    }
    scene["post"].update({
        "auto_exposure": False, "exposure": 1.18, "bloom_threshold": 1.5,
        "bloom_intensity": 0.45,
        "sky_horizon": [0.34, 0.24, 0.26], "sky_zenith": [0.06, 0.08, 0.18],
        "ambient_sky": [0.34, 0.37, 0.48], "ambient_ground": [0.20, 0.18, 0.16],
        "dof_enabled": False,
    })

    # 八边形：边中点角度 i*45°，顶点角度 i*45°+22.5°
    # 墙段长边沿局部 Z；切线方向 (-sin φ, cos φ) 对应绕 Y 轴 -φ
    r_edge = radius
    r_corner = radius / math.cos(math.pi / 8)
    scene["camera"] = {
        "distance": 62.0, "height": 26.0, "target_y": 4.0,
        "fov": 52.0, "yaw": 35.0, "orbit_speed": 0.0,
        "path_duration": 8.0,
        "path": [
            {"t": 0.0, "yaw": -30.0, "distance": 56.0, "height": 24.0, "target_y": 5.0, "fov": 54.0, "easing": "cubic"},
            {"t": 0.35, "yaw": 20.0, "distance": 40.0, "height": 12.0, "target_y": 4.0, "fov": 50.0, "easing": "cubic"},
            {"t": 0.7, "yaw": 85.0, "distance": 21.0, "height": 5.0, "target_y": 3.5, "fov": 48.0, "easing": "cubic"},
            {"t": 1.0, "yaw": 150.0, "distance": 11.0, "height": 2.6, "target_y": 3.2, "fov": 52.0, "easing": "smooth"},
        ],
    }

    # 七段完整墙 + 一条门（两扇半门拼成），按边中点排布
    wall_names = [
        "wall_thick_straight_01", "wall_thin_straight_01",
        "wall_thick_straight_02", "wall_thin_straight_02",
        "wall_walkway_straight_01", "wall_walkway_straight_02",
        "wall_stairs_straight_01",
    ]
    gate = by_name["wall_thin_gate_01"]
    for edge in range(8):
        phi = math.radians(edge * 45.0)
        tx, tz = math.cos(phi) * r_edge, math.sin(phi) * r_edge
        yaw = -edge * 45.0
        if edge == 0:
            # 主入口：两扇半门沿切线各占 7.41m，拼成 14.82m 边
            for k, offset in enumerate((3.705, -3.705)):
                ox, oz = -math.sin(phi) * offset, math.cos(phi) * offset
                place(scene, gate, [tx + ox, 0.0, tz + oz], yaw,
                      eid=f"gate_{k}")
        else:
            g = by_name[wall_names[(edge - 1) % len(wall_names)]]
            place(scene, g, [tx, 0.0, tz], yaw, eid=f"wall_{edge}")

    # 八个顶点放转角模块（含一个过渡模块），让墙段首尾闭合
    corner_names = [
        "wall_thick_corner_01", "wall_thick_corner_02",
        "wall_thin_corner_01", "wall_thin_corner_02",
        "wall_thin_corner_03", "wall_walkway_corner_01",
        "wall_walkway_corner_02", "wall_thick_thin_transition_01",
    ]
    for i, cname in enumerate(corner_names):
        theta = math.radians(22.5 + i * 45.0)
        tx, tz = math.cos(theta) * r_corner, math.sin(theta) * r_corner
        place(scene, by_name[cname], [tx, 0.0, tz], -(22.5 + i * 45.0),
              eid=f"corner_{i}")

    # 四座圆塔放在交替顶点外缘，缩放 0.62 避免压过城墙
    tower = by_name["tower_round"]
    for i, idx in enumerate((0, 2, 4, 6)):
        theta = math.radians(22.5 + idx * 45.0)
        rt = r_corner + 2.0
        tx, tz = math.cos(theta) * rt, math.sin(theta) * rt
        place(scene, tower, [tx, 0.0, tz], -(22.5 + idx * 45.0),
              scale=0.62, eid=f"tower_{i}")

    scene["lights"] = [
        new_light([12, 7, 0], [1.0, 0.62, 0.32], 26.0, 7.0),
        new_light([-10, 6, -12], [0.42, 0.64, 1.0], 22.0, 5.0),
    ]
    return scene


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--radius", type=float, default=17.6)
    ap.add_argument("--name", default="fortress")
    args = ap.parse_args()
    scene = build(args.radius, args.name)
    out = ROOT / "scenes" / f"{args.name}.json"
    out.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已生成 {out}：{len(scene['entities'])} 实体 / "
          f"{sum(1 for e in scene['entities'] if e.get('model'))} 个建筑模块")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
