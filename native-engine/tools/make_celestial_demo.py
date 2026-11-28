#!/usr/bin/env python3
"""生成粒子 + 程序化天空演示场景。

  celestial-demo.json    5 秒日夜流逝：黎明→正午→黄昏→星空→黎明，柱廊 + 萤火 + 火星
  particle-showcase.json 夜间粒子特写：玻璃球 + 火星 + 能量雨 + 萤火
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from camera_path import normalize_path  # noqa: E402
from scene_model import SKY_PRESETS, build_emitter, new_emitter, new_entity, validate  # noqa: E402

WALL_TEX = "assets/models/FortModule/textures/modular_fort_01_wall_diff_1k.jpg"


def celestial() -> dict:
    s = {
        "name": "celestial-demo",
        "description": "程序化天空日夜循环 + 柱廊 + 萤火与火星：5 秒走完黎明到星空",
        "camera": {
            "distance": 22.0, "height": 5.5, "target_y": 2.6, "fov": 52.0,
            "yaw": -33.0, "path_duration": 5.0, "path_loop": False,
            "path": normalize_path([
                # 相机留在柱廊（半径 8.5m）之外，且 yaw 限制在 [-33,-12]：
                # 视线角 = yaw+180 ∈ [147,168]，正对柱子间隙（157.5°），
                # 中心主体全程不被前排柱子遮挡；特写靠 FOV 收窄而非推进
                {"t": 0.00, "yaw": -33.0, "distance": 22.0, "height": 5.5, "target_y": 2.6, "fov": 52.0, "easing": "cubic"},
                {"t": 0.35, "yaw": -26.0, "distance": 19.0, "height": 4.6, "target_y": 2.5, "fov": 48.0, "easing": "cubic"},
                {"t": 0.70, "yaw": -19.0, "distance": 16.0, "height": 4.0, "target_y": 2.4, "fov": 43.0, "easing": "cubic"},
                {"t": 1.00, "yaw": -12.0, "distance": 14.0, "height": 3.6, "target_y": 2.3, "fov": 38.0, "easing": "smooth"},
            ]),
        },
        "light": {"direction": [-0.7, 0.4, 0.3], "color": [1.0, 0.9, 0.8],
                  "intensity": 4.0, "sun_disc": 2.0},
        "fog": {"color": [0.3, 0.4, 0.5], "density": 0.014, "height_falloff": 0.04,
                "scatter_g": 0.72, "inscatter": 1.6, "start": 3.0,
                "max_distance": 90.0, "steps": 20},
        "sky": dict(SKY_PRESETS["full-day-cycle"]),
        "post": {
            "auto_exposure": False, "exposure": 1.0,
            "bloom_threshold": 1.35, "bloom_intensity": 0.85,
            "ssr_intensity": 0.45, "ssr_max_roughness": 0.35,
            "ssgi_intensity": 0.8, "ssgi_distance": 12.0,
            "particle_intensity": 1.25,
            "ambient_sky": [0.28, 0.34, 0.48], "ambient_ground": [0.10, 0.09, 0.08],
        },
        "lights": [
            {"position": [0.0, 3.2, 0.0], "color": [0.4, 0.85, 1.0], "radius": 12.0, "intensity": 5.0},
        ],
        "entities": [],
        "particles": [],
    }

    ents = s["entities"]
    ents.append(new_entity("ground", "plane", size=45.0, position=[0.0, -0.6, 0.0],
                           color=[0.42, 0.40, 0.38], roughness=0.88, texture=WALL_TEX))
    # 八根环形石柱 + 柱顶冷色水晶
    for i in range(8):
        a = i / 8 * math.tau
        x, z = math.cos(a) * 8.5, math.sin(a) * 8.5
        ents.append(new_entity(f"pillar-{i}", "cylinder", position=[x, 3.4, z],
                               radius=0.62, height=7.0, color=[0.48, 0.46, 0.44],
                               roughness=0.82, texture=WALL_TEX))
        ents.append(new_entity(f"crystal-{i}", "cone", position=[x, 7.6, z],
                               radius=0.38, height=1.1, color=[0.18, 0.62, 0.85],
                               emissive=1.6, roughness=0.25, spin=0.22))
    # 中心悬浮发光环 + 内核
    ents.append(new_entity("halo", "torus", position=[0.0, 2.8, 0.0],
                           radius=1.9, scale=[1.0, 1.0, 1.0], rotation=[90.0, 0.0, 0.0],
                           color=[0.35, 0.85, 1.0], emissive=1.4, metallic=0.6, roughness=0.2,
                           spin=0.15))
    ents.append(new_entity("core", "sphere", position=[0.0, 2.8, 0.0], radius=0.62,
                           color=[0.75, 0.92, 1.0], emissive=2.2, metallic=0.3, roughness=0.15))
    # 台阶引导视线
    for i in range(3):
        ents.append(new_entity(f"step-{i}", "cube", position=[0.0, -0.2 + i * 0.28, 3.4 - i * 0.85],
                               scale=[4.0 - i * 0.7, 0.28, 1.0],
                               color=[0.38, 0.37, 0.36], roughness=0.9, texture=WALL_TEX))

    s["particles"] = [
        build_emitter("fireflies", "fireflies", {"position": [0.0, 2.2, 0.0], "count": 240}),
        build_emitter("embers", "heart-fire", {"position": [0.0, 0.1, 0.0], "count": 320,
                                                "color": [2.4, 1.0, 0.3]}),
    ]
    return s


def particle_showcase() -> dict:
    s = {
        "name": "particle-showcase",
        "description": "夜间粒子特写：玻璃球折射 + 火星 + 能量雨 + 萤火",
        "camera": {
            "distance": 10.5, "height": 2.6, "target_y": 2.0, "fov": 46.0,
            "yaw": -20.0, "path_duration": 4.0, "path_loop": False,
            "motion_blur_dt": 0.1,  # 等效 2.4 帧长快门；慢速运镜可省略（shader 自动直通）
            "path": normalize_path([
                {"t": 0.00, "yaw": -34.0, "distance": 12.0, "height": 3.0, "target_y": 2.0, "fov": 48.0, "easing": "cubic"},
                {"t": 0.50, "yaw": 0.0, "distance": 9.0, "height": 2.2, "target_y": 1.9, "fov": 44.0, "easing": "cubic"},
                {"t": 1.00, "yaw": 26.0, "distance": 7.0, "height": 2.0, "target_y": 1.8, "fov": 42.0, "easing": "smooth"},
            ]),
        },
        "light": {"direction": [0.4, 0.8, -0.3], "color": [0.55, 0.7, 1.0],
                  "intensity": 1.2, "sun_disc": 0.0},
        "fog": {"color": [0.03, 0.05, 0.11], "density": 0.02, "height_falloff": 0.06,
                "scatter_g": 0.8, "inscatter": 1.0, "start": 2.5,
                "max_distance": 60.0, "steps": 18},
        "sky": dict(SKY_PRESETS["starry-night"]),
        "post": {
            "auto_exposure": False, "exposure": 1.1,
            "bloom_threshold": 1.1, "bloom_intensity": 1.1,
            "particle_intensity": 1.5,
            "glass_ior": 1.45, "glass_dispersion": 0.13, "glass_blur": 2.0, "glass_thickness": 2.5,
            "ssr_intensity": 0.5, "ssgi_intensity": 0.6,
            "motion_blur_enabled": True, "motion_blur_intensity": 0.9,
            "motion_blur_samples": 16,
            "ambient_sky": [0.10, 0.16, 0.32], "ambient_ground": [0.03, 0.03, 0.06],
        },
        "lights": [
            {"position": [-3.4, 2.2, 0.0], "color": [0.2, 0.9, 1.0], "radius": 9.0, "intensity": 6.5},
            {"position": [3.4, 2.2, 0.0], "color": [1.0, 0.42, 0.18], "radius": 9.0, "intensity": 6.5},
        ],
        "entities": [],
        "particles": [],
    }
    ents = s["entities"]
    ents.append(new_entity("ground", "plane", size=30.0, position=[0.0, -0.4, 0.0],
                           color=[0.08, 0.10, 0.16], roughness=0.62, metallic=0.10))
    ents.append(new_entity("glass-orb", "sphere", position=[0.0, 2.0, 0.0], radius=1.25,
                           color=[0.85, 0.92, 1.0], glass=1.0, metallic=0.0, roughness=0.04,
                           spin=0.1))
    for i in range(6):
        a = i / 6 * math.tau
        x, z = math.cos(a) * 4.6, math.sin(a) * 4.6
        warm = i % 2 == 0
        ents.append(new_entity(f"neon-{i}", "cylinder", position=[x, 1.6, z],
                               radius=0.16, height=3.2,
                               color=[1.0, 0.4, 0.15] if warm else [0.15, 0.75, 1.0],
                               emissive=2.0, roughness=0.3))
    s["particles"] = [
        build_emitter("embers", "fire-core", {"position": [0.0, 0.1, 0.0], "count": 420}),
        build_emitter("energy-rain", "rain", {"position": [0.0, 8.0, 0.0], "count": 300,
                                               "direction": [0.0, -1.0, 0.0], "spread": 45.0}),
        build_emitter("fireflies", "floaters", {"position": [0.0, 1.6, 0.0], "count": 200}),
    ]
    return s


def main() -> int:
    for name, build in (("celestial-demo", celestial), ("particle-showcase", particle_showcase)):
        scene = build()
        problems = validate(scene)
        if problems:
            print(f"{name} 校验失败: {problems}", file=sys.stderr)
            return 1
        path = ROOT / "scenes" / f"{name}.json"
        path.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"生成 {path}：{len(scene['entities'])} 实体 / "
              f"{sum(p['count'] for p in scene['particles'])} 粒子")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
