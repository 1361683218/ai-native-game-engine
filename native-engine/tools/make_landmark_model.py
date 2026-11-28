#!/usr/bin/env python3
"""用现成 CC0 铁塔 GLB（已转 gltf）生成引擎场景。

对照程序化版 make_landmark.py：同样的机位/天色，一个用 66 根梁件拼，
一个直接用 19k 三角形的真实资产。用法：python3 tools/make_landmark_model.py day|night
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scene_model import new_entity, validate  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
MODEL = "assets/models/EiffelTower/eiffel-light.glb"
# 模型真实高度 329.5m；引擎场景按 1:10 建模（33m），与程序化版同尺度以便对比
SCALE = 0.1


def base_scene() -> dict:
    # 与 make_landmark.py 的 base_scene 同构，便于同机位对比程序化 vs 真实资产
    s = {
        "name": "eiffel-asset",
        "description": "埃菲尔铁塔：CC0 GLB 资产（grab3d）经 glb_to_gltf.py 拆包，直读引擎",
        "camera": {"yaw": -40.0, "distance": 74.0, "height": 6.0, "target_y": 17.0, "fov": 44.0,
                   "path_duration": 6.0, "path_loop": False,
                   "path": [
                       {"t": 0.00, "yaw": -42.0, "distance": 56.0, "height": 6.0, "target_y": 16.5, "fov": 46.0, "easing": "cubic"},
                       {"t": 0.35, "yaw": -14.0, "distance": 51.0, "height": 7.5, "target_y": 16.5, "fov": 46.0, "easing": "cubic"},
                       {"t": 0.70, "yaw": 12.0, "distance": 47.0, "height": 9.0, "target_y": 16.5, "fov": 45.0, "easing": "cubic"},
                       {"t": 1.00, "yaw": 30.0, "distance": 44.0, "height": 10.0, "target_y": 16.5, "fov": 44.0, "easing": "smooth"},
                   ]},
        "light": {"direction": [-0.55, 0.55, 0.35], "color": [1.0, 0.78, 0.55],
                  "intensity": 4.5, "sun_disc": 2.5},
        "fog": {"color": [0.42, 0.46, 0.52], "density": 0.006, "height_falloff": 0.02,
                "scatter_g": 0.55, "inscatter": 0.8, "start": 8.0,
                "max_distance": 140.0, "steps": 16},
        "sky": {"procedural": True, "time_of_day": 17.8, "cycle_speed": 0.0,
                "cloud_cover": 0.32, "cloud_speed": 0.2, "star_intensity": 0.4, "turbidity": 1.2},
        "post": {"auto_exposure": False, "exposure": 1.15, "bloom_threshold": 1.4,
                 "bloom_intensity": 0.7, "ssao_intensity": 1.2, "ssao_radius": 3.0,
                 "ambient_sky": [0.30, 0.36, 0.48], "ambient_ground": [0.10, 0.09, 0.08]},
        "lights": [],
        "particles": [],
        "entities": [],
    }
    s["entities"] = [
        new_entity("ground", "plane", size=320.0, position=[0.0, -0.42, 0.0],
                   color=[0.045, 0.035, 0.045], roughness=0.90, metallic=0.0),
        new_entity("eiffel-tower", "cube", model=MODEL, position=[0.0, 0.0, 0.0],
                   scale=[SCALE, SCALE, SCALE]),
    ]
    return s


def day() -> dict:
    s = base_scene()
    s["name"] = "eiffel-asset-day"
    s["sky"]["procedural"] = True
    s["sky"]["time_of_day"] = 9.5
    s["sky"]["cloud_cover"] = 0.32
    s["sky"]["star_intensity"] = 0.0
    s["light"]["direction"] = [0.55, 0.72, -0.42]
    s["light"]["color"] = [1.0, 0.80, 0.58]
    s["light"]["intensity"] = 9.0
    s["fog"]["color"] = [0.38, 0.48, 0.62]
    s["fog"]["density"] = 0.008
    s["fog"]["start"] = 18.0
    s["post"]["exposure"] = 1.0
    s["post"]["ambient_sky"] = [0.32, 0.36, 0.44]
    s["post"]["ambient_ground"] = [0.14, 0.12, 0.10]
    s["post"]["bloom_intensity"] = 0.35
    s["post"]["auto_exposure"] = False
    return s


def night() -> dict:
    s = base_scene()
    s["name"] = "eiffel-asset-night"
    s["sky"]["procedural"] = True
    s["sky"]["time_of_day"] = 19.2
    s["sky"]["cloud_cover"] = 0.16
    s["sky"]["star_intensity"] = 1.6
    s["light"]["direction"] = [0.4, 0.75, -0.3]
    s["light"]["color"] = [0.45, 0.60, 0.95]
    s["light"]["intensity"] = 2.0
    s["light"]["sun_disc"] = 0.0
    s["fog"]["color"] = [0.10, 0.055, 0.06]
    s["fog"]["density"] = 0.010
    s["fog"]["start"] = 18.0
    s["fog"]["inscatter"] = 0.5
    s["post"]["exposure"] = 1.7
    s["post"]["ambient_sky"] = [0.10, 0.14, 0.28]
    s["post"]["ambient_ground"] = [0.03, 0.03, 0.06]
    s["post"]["bloom_intensity"] = 0.8
    s["post"]["bloom_threshold"] = 1.1
    s["post"]["auto_exposure"] = False
    s["lights"] = [
        {"position": [0.0, 5.7, 0.0], "color": [1.0, 0.70, 0.30], "radius": 20.0, "intensity": 9.0},
        {"position": [0.0, 11.5, 0.0], "color": [1.0, 0.72, 0.34], "radius": 16.0, "intensity": 7.0},
        {"position": [0.0, 27.6, 0.0], "color": [1.0, 0.80, 0.45], "radius": 12.0, "intensity": 6.0},
    ]
    return s


def main() -> int:
    variant = sys.argv[1] if len(sys.argv) > 1 else "day"
    builders = {"day": day, "night": night}
    if variant not in builders:
        print(f"未知变体 {variant}，可选 {list(builders)}", file=sys.stderr)
        return 1
    scene = builders[variant]()
    problems = validate(scene)
    if problems:
        print("场景校验失败:", problems, file=sys.stderr)
        return 1
    path = ROOT / "scenes" / f"eiffel-asset-{variant}.json"
    path.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"生成 {path} ({len(scene['entities'])} 实体)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
