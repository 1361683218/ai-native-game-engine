"""生成玻璃折射演示场景：暗调陈列室 + 背后彩色发光柱廊 + 中央大玻璃球。

玻璃球用 Glass pass 的屏幕空间折射：背后的冷暖色柱在球内扭曲、色散，
镜头从全景推进到玻璃球特写，让 Liquid Glass 效果一眼可见。

用法：python3 tools/make_glass_demo.py [--name glass-orbit]
输出：scenes/<name>.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from scene_model import blank_scene, new_entity, new_light, validate  # noqa: E402


def build(name: str = "glass-orbit") -> dict:
    s = blank_scene(name, "sunset")

    # ── 暗调环境：深蓝夜幕 + 暖金/冷青对撞，给玻璃折射提供高对比背景 ──
    s["light"] = {
        "direction": [-0.55, 0.42, -0.72],
        "color": [1.0, 0.74, 0.45],
        "intensity": 5.5,
        "sun_disc": 1.5,
    }
    s["fog"] = {
        "color": [0.045, 0.055, 0.09], "density": 0.008,
        "height_falloff": 0.10, "scatter_g": 0.82, "inscatter": 1.2,
        "start": 5.0, "max_distance": 90.0, "steps": 20,
    }
    s["post"].update({
        "auto_exposure": False, "exposure": 1.15,
        "bloom_threshold": 1.6, "bloom_intensity": 0.6,
        "sky_horizon": [0.05, 0.06, 0.10], "sky_zenith": [0.008, 0.012, 0.032],
        "ambient_sky": [0.07, 0.10, 0.17], "ambient_ground": [0.02, 0.02, 0.03],
        "fog_color": [0.045, 0.055, 0.09], "fog_density": 0.008,
        "ao_intensity": 0.7, "ao_radius": 1.5, "taa_enabled": True,
        # Glass pass 参数：ior=冕玻璃级折射，dispersion 给可见彩虹边，
        # thickness 2.5 让折射射线走出球体采到背后柱廊，blur 磨砂边缘
        "glass_ior": 1.45, "glass_dispersion": 0.12,
        "glass_blur": 1.2, "glass_thickness": 2.5,
        "dof_enabled": False,
    })

    # 地面：近黑反射地板，Spy出玻璃与发光柱的倒影
    ground = s["entities"][0]
    ground["size"] = 45.0
    ground["position"] = [0.0, -0.6, 0.0]
    ground["color"] = [0.08, 0.09, 0.12]
    ground["metallic"] = 0.0
    ground["roughness"] = 0.7

    # 基座：低矮圆台，托住玻璃球
    s["entities"].append(new_entity(
        "plinth", "cylinder", position=[0.0, -0.15, 0.0],
        scale=[2.0, 0.18, 2.0], color=[0.09, 0.10, 0.13],
        metallic=0.4, roughness=0.4,
    ))

    # 背后彩色发光柱廊：红/橙/绿/青/蓝/紫，玻璃球正对它们 → 折射扭曲可见
    palette = [
        [1.0, 0.18, 0.12], [1.0, 0.45, 0.10], [0.95, 0.85, 0.15],
        [0.15, 0.85, 0.35], [0.12, 0.55, 1.0], [0.55, 0.20, 1.0],
    ]
    for i, c in enumerate(palette):
        x = (i - 2.5) * 1.35
        s["entities"].append(new_entity(
            f"lightbar_{i}", "cube", position=[x, 2.0, -5.5],
            scale=[0.34, 2.6, 0.3], color=c, emissive=2.2, roughness=0.5,
        ))
        # 顶部小灯球强化节奏
        s["entities"].append(new_entity(
            f"lightcap_{i}", "sphere", position=[x, 3.45, -5.5],
            scale=[0.2, 0.2, 0.2], color=c, emissive=2.6, roughness=0.4,
        ))

    # 主角：大玻璃球，背后正是彩色柱廊
    s["entities"].append(new_entity(
        "glass_orb", "sphere", position=[0.0, 1.55, 0.0],
        scale=[1.55, 1.55, 1.55], color=[0.75, 0.88, 1.0],
        glass=1.0, metallic=0.0, roughness=0.05, emissive=0.0,
    ))

    # 两侧小玻璃球：次级折射焦点，随镜头产生不同偏折
    for side in (-1, 1):
        s["entities"].append(new_entity(
            f"glass_small_{side}", "sphere", position=[side * 3.3, 1.0, 0.6],
            scale=[0.7, 0.7, 0.7], color=[0.85, 0.92, 1.0],
            glass=1.0, metallic=0.0, roughness=0.05,
        ))

    # 局部光：暖金正面补 + 冷青侧轮廓
    s["lights"] = [
        new_light([2.0, 3.2, 3.0], [1.0, 0.72, 0.42], 7.0, 26.0),
        new_light([-3.0, 2.0, -1.0], [0.2, 0.6, 1.0], 7.0, 26.0),
    ]

    # 运镜：全景展示柱廊 → 推进玻璃球 → 特写折射细节
    s["camera"] = {
        "distance": 12.0, "height": 2.4, "target_y": 1.8, "fov": 48.0, "yaw": -8.0,
        "orbit_speed": 0.0, "path_duration": 8.0, "path_loop": False,
        "path": [
            {"t": 0.0, "yaw": -16.0, "distance": 12.5, "height": 2.6, "target_y": 1.9, "fov": 50.0, "easing": "cubic"},
            {"t": 0.4, "yaw": -4.0, "distance": 8.0, "height": 2.2, "target_y": 1.7, "fov": 46.0, "easing": "cubic"},
            {"t": 0.75, "yaw": 8.0, "distance": 5.6, "height": 1.9, "target_y": 1.6, "fov": 42.0, "easing": "cubic"},
            {"t": 1.0, "yaw": 16.0, "distance": 4.8, "height": 1.8, "target_y": 1.6, "fov": 40.0, "easing": "smooth"},
        ],
    }
    s["env_map"] = "assets/hdri/aarfontein_dusk_1k.png"
    s["env_intensity"] = 1.0
    s["description"] = "玻璃折射陈列室：大玻璃球扭曲背后彩色柱廊 + 色散彩虹边 + 屏幕空间折射"
    return s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="glass-orbit")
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
