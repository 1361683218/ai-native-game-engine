"""把 Poly Haven 的散落式堡垒模块拼装成环形城墙场景。

用法：python3 tools/assemble_fort.py [--radius 26] [--name fortress]
输出：scenes/<name>.json

原理：FortModule 资产在 glTF 里是"模块展示布局"（22 个组件散布在 50x50 米），
每个组件由 1-3 个 primitive 组成。这里按 glTF 节点顺序读出每个组件的 primitive
索引与几何中心，再用场景实体的 primitive / ignore_node_transform 字段把它们
重新摆到环形城墙上——AI 不改 Rust 代码就能拼装大场景。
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
    """从 glTF 读出 (name, primitive indices, 几何中心) 分组。"""
    d = json.loads(GLTF_PATH.read_text(encoding="utf-8"))
    groups: list[dict] = []
    sub = 0
    for node in d.get("nodes", []):
        mi = node.get("mesh")
        if mi is None:
            continue
        prims = d["meshes"][mi]["primitives"]
        inds = []
        center = [0.0, 0.0, 0.0]
        for p in prims:
            acc = d["accessors"][p["attributes"]["POSITION"]]
            lo, hi = acc["min"], acc["max"]
            for j in range(3):
                center[j] += (lo[j] + hi[j]) / 2
            inds.append(sub)
            sub += 1
        n = len(prims)
        groups.append({
            "name": node.get("name", f"module_{mi}"),
            "mesh": mi,
            "primitives": inds,
            "center": [c / n for c in center],
        })
    return groups


def build(radius: float = 26.0, name: str = "fortress") -> dict:
    groups = module_groups()
    scene = blank_scene(name, "sunset")
    scene["description"] = "环形城堡：22 个 CC0 建筑模块用 primitive 重摆位拼成可漫游大场景"
    # 大场地 + 黄昏侧光
    scene["entities"][0]["size"] = 90.0
    scene["entities"][0]["color"] = [0.18, 0.20, 0.17]
    scene["light"] = {
        "direction": [-0.55, 0.42, 0.72], "color": [1.0, 0.78, 0.52],
        "intensity": 4.2, "sun_disc": 3.0,
    }
    scene["fog"] = {"color": [0.62, 0.58, 0.55], "density": 0.004, "height_falloff": 0.04}
    scene["post"].update({
        "auto_exposure": False, "exposure": 1.25, "bloom_threshold": 1.4,
        "bloom_intensity": 0.5, "fog_density": 0.005, "fog_start": 35.0,
        "fog_max_distance": 180.0, "fog_steps": 16, "fog_inscatter": 1.0,
        "fog_scatter_g": 0.6, "fog_color": [0.55, 0.52, 0.58],
        "sky_horizon": [0.36, 0.28, 0.30], "sky_zenith": [0.09, 0.11, 0.22],
        "ambient_sky": [0.30, 0.32, 0.42], "ambient_ground": [0.16, 0.14, 0.12],
        "dof_enabled": False,
    })
    scene["camera"] = {
        "distance": 72.0, "height": 22.0, "target_y": 4.0,
        "fov": 52.0, "yaw": 35.0, "orbit_speed": 0.0,
        "path_duration": 6.0,
        "path": [
            {"t": 0.0, "yaw": -20.0, "distance": 82.0, "height": 28.0, "target_y": 5.0, "fov": 54.0, "easing": "cubic"},
            {"t": 0.5, "yaw": 35.0, "distance": 66.0, "height": 18.0, "target_y": 4.0, "fov": 50.0, "easing": "cubic"},
            {"t": 1.0, "yaw": 95.0, "distance": 48.0, "height": 10.0, "target_y": 3.0, "fov": 46.0, "easing": "smooth"},
        ],
    }

    # 组件分类：塔楼 / 直墙 / 转角 / 门 / 台阶步道
    towers = [g for g in groups if "tower" in g["name"]]
    gates = [g for g in groups if "gate" in g["name"]]
    walls = [g for g in groups if "straight" in g["name"] and "walkway" not in g["name"]]
    corners = [g for g in groups if "corner" in g["name"] and "walkway" not in g["name"]]
    others = [g for g in groups if g not in towers + gates + walls + corners]

    # 环形城墙：12 个方位，每处放直墙/转角/门
    ring = walls + corners + gates
    used = 0
    for i, g in enumerate(ring):
        if used >= 12:
            break
        ang = (i / min(len(ring), 12)) * math.tau
        x, z = math.cos(ang) * radius, math.sin(ang) * radius
        # 墙段长边沿局部 Z；环形切线方向 = (-sin, cos)，对应绕 Y 轴 -ang 度
        yaw_deg = math.degrees(ang)
        for pi, prim in enumerate(g["primitives"]):
            eid = f"{g['name']}_{pi}"
            # 几何中心补偿：ignore_node_transform 后几何留在局部坐标，减去中心让它绕原点
            cx, cy, cz = g["center"]
            scene["entities"].append({
                "id": eid, "shape": "cube", "model": MODEL_PATH,
                "primitive": prim, "ignore_node_transform": True,
                "position": [x - cx, -cy, z - cz],
                "scale": [1.0, 1.0, 1.0], "rotation": [0.0, -yaw_deg, 0.0],
                "color": [1.0, 1.0, 1.0], "metallic": 0.0, "roughness": 1.0,
                "emissive": 0.0, "spin": 0.0,
            })
        used += 1

    # 四座塔楼放在环外四角
    for i, g in enumerate(towers):
        ang = (i / max(len(towers), 1)) * math.tau + math.pi / 4
        x, z = math.cos(ang) * (radius + 6), math.sin(ang) * (radius + 6)
        cx, cy, cz = g["center"]
        for pi, prim in enumerate(g["primitives"]):
            scene["entities"].append({
                "id": f"{g['name']}_{pi}", "shape": "cube", "model": MODEL_PATH,
                "primitive": prim, "ignore_node_transform": True,
                "position": [x - cx, -cy, z - cz], "scale": [0.8, 0.8, 0.8],
                "rotation": [0.0, -i * 37.0, 0.0],
                "color": [1.0, 1.0, 1.0], "metallic": 0.0, "roughness": 1.0,
                "emissive": 0.0, "spin": 0.0,
            })

    # 入口广场：台阶 + 步道放中心（跟随主门方位）
    for k, g in enumerate(others[:3]):
        cx, cy, cz = g["center"]
        for pi, prim in enumerate(g["primitives"][:1]):
            scene["entities"].append({
                "id": f"plaza_{g['name']}_{pi}", "shape": "cube", "model": MODEL_PATH,
                "primitive": prim, "ignore_node_transform": True,
                "position": [-cx, -cy, 6 - cz], "scale": [1.0, 1.0, 1.0],
                "rotation": [0.0, 0.0, 0.0], "color": [1.0, 1.0, 1.0],
                "metallic": 0.0, "roughness": 1.0, "emissive": 0.0, "spin": 0.0,
            })

    scene["lights"] = [
        new_light([-8, 6, 14], [1.0, 0.65, 0.35], 22.0, 6.0),
        new_light([9, 5, -12], [0.4, 0.65, 1.0], 20.0, 4.0),
    ]
    return scene


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--radius", type=float, default=26.0)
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
