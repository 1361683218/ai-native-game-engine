"""生成电影级演示场景：暗调神殿 + 悬浮头盔 + 体积光 + 冷暖对比。

用法：python3 tools/make_sanctum.py [--name sanctum]
输出：scenes/<name>.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from scene_model import blank_scene, new_entity, new_light, MODELS, MODEL_SCALES, validate  # noqa: E402


def build(name: str = "sanctum") -> dict:
    s = blank_scene(name, "sunset")

    # ── 氛围：深蓝夜幕 + 暖金逆光，冷/暖对撞 ──
    s["light"] = {
        "direction": [-0.72, 0.34, -0.62],  # 光从右后上方来 → 主体逆光轮廓
        "color": [1.0, 0.68, 0.34],         # 暖金
        "intensity": 7.5,                   # 强主光，配合低 ambient 拉大光比
        "sun_disc": 4.5,
    }
    s["fog"] = {
        "color": [0.055, 0.065, 0.105], "density": 0.010,
        "height_falloff": 0.08, "scatter_g": 0.86, "inscatter": 2.4,
        "start": 4.0, "max_distance": 90.0, "steps": 24,
    }
    s["post"].update({
        "auto_exposure": False, "exposure": 1.05,
        "bloom_threshold": 1.9, "bloom_intensity": 0.75,
        "sky_horizon": [0.055, 0.065, 0.105], "sky_zenith": [0.008, 0.012, 0.032],
        "ambient_sky": [0.055, 0.08, 0.15], "ambient_ground": [0.018, 0.015, 0.022],
        "fog_color": [0.055, 0.065, 0.105], "fog_density": 0.010,
        "ao_intensity": 0.8, "ao_radius": 1.2,
        # SSGI：半球射线间接光，让左侧暗柱与基座从纯黑里浮出形体
        "ssgi_intensity": 1.2, "ssgi_distance": 14.0, "ssgi_step": 0.4,
        "ssgi_thickness": 0.6, "ssgi_denoise": 2,
        # 景深锁主体：近前景柱虚化、远背景虚化，视线被引到悬浮头盔
        "dof_enabled": True, "dof_focus_distance": 8.5,
        "dof_aperture": 5.5, "dof_max_coc": 9.0,
        "taa_enabled": True,
    })

    # ── 场景主体 ──
    ground = s["entities"][0]
    ground["size"] = 60.0
    ground["position"] = [0.0, -0.6, 0.0]
    ground["color"] = [0.085, 0.09, 0.11]   # 近黑石地，靠 SSR 反射出光
    ground["metallic"] = 0.55
    ground["roughness"] = 0.28

    # 中心基座：三级台阶，把视线托向主体
    for i, (y, half) in enumerate([(-0.55, 3.6), (-0.25, 2.9), (0.05, 2.2)]):
        s["entities"].append(new_entity(
            f"dais_{i}", "cube", position=[0.0, y, 0.0],
            scale=[half, 0.3, half], color=[0.055, 0.06, 0.075],
            metallic=0.55, roughness=0.35,
        ))

    # 悬浮主角：SciFiHelmet，金属 PBR 反射环境
    hs = MODEL_SCALES["scifi-helmet"] * 1.85
    s["entities"].append(new_entity(
        "hero", "cube", model=MODELS["scifi-helmet"],
        position=[0.0, 2.35, 0.0], scale=[hs, hs, hs],
        rotation=MODELS and [0.0, 0.0, 0.0], metallic=0.55, roughness=0.24,
        emissive=0.0, spin=0.28,
    ))

    # 背后的发光圣环：torus 默认平躺在 XZ 面，需绕 X 轴转 90° 才竖立面向镜头
    s["entities"].append(new_entity(
        "halo", "torus", position=[0.0, 2.45, -1.6],
        scale=[2.35, 2.35, 2.35], rotation=[90.0, 0.0, 0.0],
        color=[0.16, 0.55, 0.85], metallic=0.0, roughness=0.3, emissive=1.5,
    ))
    s["entities"].append(new_entity(
        "halo_core", "torus", position=[0.0, 2.45, -1.5],
        scale=[1.7, 1.7, 1.7], rotation=[90.0, 0.0, 0.0],
        color=[0.95, 0.48, 0.18], metallic=0.0, roughness=0.3, emissive=1.1,
    ))

    # 两侧柱廊：纵深引导线 + 前景画框（近柱虚化）
    for side in (-1, 1):
        for i, z in enumerate([2.2, 0.0, -2.6, -5.4]):
            x = side * (6.0 + i * 0.35)
            s["entities"].append(new_entity(
                f"pillar_{side}_{i}", "cylinder",
                position=[x, 2.3, z], scale=[0.62, 2.9, 0.62],
                color=[0.20, 0.20, 0.24], metallic=0.15, roughness=0.75,
            ))
            # 柱头暖光带，给柱廊节奏
            s["entities"].append(new_entity(
                f"brazier_{side}_{i}", "sphere",
                position=[x, 4.55, z], scale=[0.28, 0.28, 0.28],
                color=[1.0, 0.60, 0.24], emissive=2.2, roughness=0.4,
            ))

    # 悬浮水晶：冷青棱锥，放在柱廊之间做次级焦点
    for side in (-1, 1):
        s["entities"].append(new_entity(
            f"crystal_{side}", "cone",
            position=[side * 4.2, 1.5, -1.0], scale=[0.34, 1.6, 0.34],
            color=[0.32, 0.78, 1.0], emissive=1.6, roughness=0.2,
        ))

    # 4 个局部光：暖金主补 + 冷青轮廓 + 近景冷光
    s["lights"] = [
        # 正面主补光：让头盔面罩有可读的暖金高光（逆光方向光负责轮廓）
        new_light([1.2, 3.4, 3.2], [1.0, 0.72, 0.42], 9.0, 85.0),
        new_light([-3.6, 2.2, -1.8], [0.16, 0.58, 1.0], 8.0, 45.0),
        new_light([3.6, 2.2, -1.8], [0.16, 0.58, 1.0], 8.0, 45.0),
        new_light([0.0, 1.2, 2.2], [0.55, 0.82, 1.0], 5.0, 28.0),
    ]

    # 运镜：远景穿柱廊 → 侧移 → 推近主体仰视
    s["camera"] = {
        "distance": 16.0, "height": 3.2, "target_y": 2.3, "fov": 48.0, "yaw": -18.0,
        "orbit_speed": 0.0, "path_duration": 8.0, "path_loop": False,
        "path": [
            {"t": 0.0, "yaw": -32.0, "distance": 17.5, "height": 2.6, "target_y": 2.4, "fov": 50.0, "easing": "cubic"},
            {"t": 0.35, "yaw": -12.0, "distance": 12.5, "height": 2.2, "target_y": 2.4, "fov": 46.0, "easing": "cubic"},
            {"t": 0.7, "yaw": 12.0, "distance": 7.2, "height": 2.0, "target_y": 2.5, "fov": 40.0, "easing": "cubic"},
            {"t": 1.0, "yaw": 24.0, "distance": 5.6, "height": 2.3, "target_y": 2.45, "fov": 38.0, "easing": "smooth"},
        ],
    }
    s["env_map"] = "assets/hdri/aarfontein_dusk_1k.png"
    s["env_intensity"] = 1.1
    s["description"] = "暗调神殿：悬浮科幻头盔 + 冷青圣环 + 暖金逆光 + 体积光 + SSR 金属反射"
    return s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="sanctum")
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
