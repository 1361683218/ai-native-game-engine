"""生成骨骼动画演示场景：月夜石台上奔跑的狐狸。

用法：python3 tools/make_fox_demo.py [--name fox-run]
输出：scenes/<name>.json

Fox 来自 Khronos glTF-Sample-Assets（CC0 + CC-BY，见 LICENSE.txt），
24 骨骼 / 1728 顶点 / 三段动画（Survey / Walk / Run）。
场景实体用 animation 字段选动画，animation_speed 控制播放速度。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from scene_model import (  # noqa: E402
    blank_scene, new_entity, new_light, MODELS, validate,
)

FOX_MODEL = "assets/models/Fox/Fox.gltf"


def build(name: str = "fox-run") -> dict:
    s = blank_scene(name, "sunset")

    # ── 月夜氛围：冷蓝主调 + 暖金边缘光 ──
    s["light"] = {
        "direction": [-0.68, 0.42, 0.60],
        "color": [0.82, 0.86, 1.0],   # 冷月光
        "intensity": 4.6, "sun_disc": 3.2,
    }
    s["fog"] = {
        "color": [0.055, 0.065, 0.105], "density": 0.014,
        "height_falloff": 0.10, "scatter_g": 0.82, "inscatter": 1.6,
        "start": 3.0, "max_distance": 80.0, "steps": 20,
    }
    s["post"].update({
        "auto_exposure": False, "exposure": 1.2,
        "bloom_threshold": 1.5, "bloom_intensity": 0.85,
        "sky_horizon": [0.055, 0.065, 0.105], "sky_zenith": [0.008, 0.012, 0.032],
        "ambient_sky": [0.10, 0.14, 0.24], "ambient_ground": [0.03, 0.028, 0.035],
        "dof_enabled": True, "dof_focus_distance": 6.0,
        "dof_aperture": 4.5, "dof_max_coc": 8.0,
        "ao_intensity": 0.75, "ao_radius": 1.0, "taa_enabled": True,
    })
    s["env_map"] = "assets/hdri/aarfontein_dusk_1k.png"
    s["env_intensity"] = 0.9

    # ── 石台地面：复用堡垒砖贴图 ──
    ground = s["entities"][0]
    ground["size"] = 50.0
    ground["position"] = [0.0, -0.02, 0.0]
    ground["color"] = [0.10, 0.10, 0.12]
    ground["metallic"] = 0.45
    ground["roughness"] = 0.4
    ground["texture"] = "assets/models/FortModule/textures/modular_fort_01_wall_diff_1k.jpg"

    # 中心圆形石台，把主角托起来
    s["entities"].append(new_entity(
        "dais", "cylinder", position=[0.0, -0.18, 0.0],
        scale=[3.0, 0.16, 3.0], color=[0.055, 0.055, 0.07],
        metallic=0.3, roughness=0.6,
    ))

    # ── 主角：奔跑的狐狸（原地骨骼动画，靠运镜制造位移感）──
    fs = 0.018  # 原始高 78.9 → 1.42m；长 154 → 2.8m
    s["entities"].append(new_entity(
        "fox", "cube", model=FOX_MODEL,
        position=[0.0, -0.12, 0.0], scale=[fs, fs, fs],
        rotation=[0.0, 95.0, 0.0],  # 侧身朝镜头，能同时看到头/身/尾
        animation="Run", animation_speed=1.35,
        metallic=0.0, roughness=0.85, emissive=0.0, spin=0.0,
    ))

    # ── 前景画框：两侧发光水晶 + 远处暖光柱 ──
    for side in (-1, 1):
        s["entities"].append(new_entity(
            f"crystal_{side}", "cone",
            position=[side * 3.2, 1.4, -1.8], scale=[0.32, 1.9, 0.32],
            color=[0.28, 0.72, 1.0], emissive=1.4, roughness=0.25,
        ))
        s["entities"].append(new_entity(
            f"pillar_{side}", "cylinder",
            position=[side * 4.6, 1.6, 1.2], scale=[0.34, 1.8, 0.34],
            color=[0.16, 0.16, 0.2], metallic=0.2, roughness=0.7,
        ))

    s["lights"] = [
        new_light([1.6, 2.8, 2.0], [1.0, 0.68, 0.38], 6.0, 9.0),
        new_light([-2.6, 1.6, -1.0], [0.25, 0.6, 1.0], 6.0, 8.0),
        new_light([2.6, 1.6, -1.0], [0.25, 0.6, 1.0], 6.0, 8.0),
        new_light([0.0, 1.0, 3.0], [0.95, 0.82, 0.65], 3.5, 7.0),
    ]

    # ── 运镜：低机位侧移 → 绕到正面 → 贴近特写 ──
    s["camera"] = {
        "distance": 7.0, "height": 1.0, "target_y": 0.75,
        "fov": 42.0, "yaw": -35.0, "orbit_speed": 0.0,
        "path_duration": 6.0, "path_loop": False,
        "path": [
            {"t": 0.0, "yaw": -48.0, "distance": 8.6, "height": 1.5, "target_y": 0.85, "fov": 44.0, "easing": "cubic"},
            {"t": 0.35, "yaw": -18.0, "distance": 6.4, "height": 0.95, "target_y": 0.75, "fov": 42.0, "easing": "cubic"},
            {"t": 0.7, "yaw": 10.0, "distance": 4.8, "height": 0.7, "target_y": 0.7, "fov": 40.0, "easing": "cubic"},
            {"t": 1.0, "yaw": 22.0, "distance": 3.2, "height": 0.55, "target_y": 0.62, "fov": 37.0, "easing": "smooth"},
        ],
    }
    s["description"] = "月夜神殿：24 骨骼 Fox 奔跑动画 + 低机位侧移特写 + 体积光"
    return s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="fox-run")
    args = ap.parse_args()
    scene = build(args.name)
    errs = validate(scene)
    if errs:
        print("校验失败:", errs[:5])
        return 1
    out = ROOT / "scenes" / f"{args.name}.json"
    out.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已生成 {out}：{len(scene['entities'])} 实体")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
