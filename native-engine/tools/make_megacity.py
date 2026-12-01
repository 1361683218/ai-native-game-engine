#!/usr/bin/env python3
"""巨构都市「MEGA CITY」：Khronos VirtualCity（Draco 压缩 CC0 城市）放大 12 倍，
变成摩天楼高 100~300 米的巨构都市。开全套光影（CSM/PCSS/接触阴影/FXAA），
自由相机做俯瞰 → 俯冲入城 → 街道仰视 → 拉升回望，全程不绕圈。

用法：
  python3 tools/make_megacity.py
  python3 tools/render_video.py scenes/megacity.json output/megacity.mp4 \
      --frames 168 --fps 24 --width 1280 --height 720
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from scene_model import (  # noqa: E402
    MODELS, MODEL_SCALES, SKY_PRESETS, new_entity, new_light, validate,
)

CITY_SCALE = 12.0  # 原城市约 40 单位 → 480 单位，建筑变百米级


def build() -> dict:
    s = {
        "name": "megacity",
        "description": "巨构都市：Khronos VirtualCity 放大 12 倍，摩天楼群 + 全套光影 + 自由相机穿越",
        "camera": {
            "distance": 300.0, "height": 180.0, "target_y": 60.0, "fov": 55.0,
            "far": 6000.0, "near": 0.5, "shadow_extent": 600.0,
            "path_duration": 7.0, "path_loop": False,
            "path": [
                # 1) 高空建立：整座巨城 + 弯曲地平线
                {"t": 0.00, "position": [420, 320, 620], "look_at": [0, 80, 0],
                 "fov": 56, "easing": "cubic"},
                # 2) 俯冲入城：扎向城市中心，楼宇快速放大
                {"t": 0.28, "position": [180, 150, 260], "look_at": [0, 90, 0],
                 "fov": 62, "easing": "cubic"},
                # 3) 街道级仰视：贴着楼群看天际线，制造失重感
                {"t": 0.52, "position": [90, 210, 150], "look_at": [0, 60, 0],
                 "fov": 60, "easing": "cubic"},
                # 4) 侧向穿越：掠过楼顶
                {"t": 0.76, "position": [-190, 170, 160], "look_at": [0, 80, 0],
                 "fov": 58, "easing": "cubic"},
                # 5) 拉升回望：巨城全貌收尾
                {"t": 1.00, "position": [-360, 380, 520], "look_at": [0, 70, 0],
                 "fov": 52, "easing": "smooth"},
            ],
        },
        # 低角度金色主光：百米楼宇投下长影，是体积感的来源
        "light": {
            "direction": [0.62, 0.42, 0.36],
            "color": [1.0, 0.74, 0.48],
            "intensity": 11.0,
            "sun_disc": 3.5,
        },
        "fog": {
            "color": [0.30, 0.32, 0.38],
            "density": 0.00012,
            "height_falloff": 0.02,
            "scatter_g": 0.80,
            "inscatter": 1.0,
            "start": 60.0,
            "max_distance": 5000.0,
            "steps": 24,
        },
        "sky": dict(SKY_PRESETS["starry-night"]),
        "post": {
            "tone_mapper": "agx", "agx_look": "punchy",
            "auto_exposure": False, "exposure": 1.5,
            "bloom_threshold": 1.9, "bloom_intensity": 0.38,
            "ambient_sky": [0.50, 0.55, 0.65],
            "ambient_ground": [0.20, 0.18, 0.16],
            "sky_horizon": [0.42, 0.36, 0.38],
            "sky_zenith": [0.04, 0.08, 0.18],
            "color_saturation": 1.10, "color_contrast": 1.18,
            "ssr_intensity": 0.45, "ssr_max_roughness": 0.35, "ssr_max_distance": 300.0,
            "ao_intensity": 0.7, "ao_radius": 5.0,
            # 关键：全套光影 + 抗锯齿
            "soft_shadow": True, "csm_enabled": True, "contact_shadow_enabled": True,
            "contact_shadow_strength": 0.9, "contact_shadow_length": 1.2,
            "fxaa_enabled": True, "taa_enabled": True,
            "fog_density": 0.00012, "fog_max_distance": 5000.0,
        },
        "lights": [
            new_light([-180, 220, 120], color=[1.0, 0.60, 0.30], radius=600.0, intensity=110.0),
            new_light([220, 180, 90], color=[0.32, 0.56, 1.0], radius=560.0, intensity=85.0),
        ],
        "entities": [
            # 城市自带圆形基座；额外地面承接远景与阴影
            new_entity("ground", "plane", size=4000.0, position=[0.0, -3.0, 0.0],
                       color=[0.16, 0.15, 0.14], metallic=0.10, roughness=0.80),
            new_entity(
                "MEGA-CITY", "cube", model=MODELS["virtual-city"],
                position=[0.0, 0.0, 0.0],
                scale=[CITY_SCALE, CITY_SCALE, CITY_SCALE],
                rotation=[0.0, 0.0, 0.0],
                color=[1.6, 1.45, 1.3],  # 贴图亮度乘数：原城市贴图偏暗
            ),
        ],
        "particles": [],
    }

    problems = validate(s)
    if problems:
        raise RuntimeError(f"场景校验失败: {problems}")
    return s


def main() -> int:
    scene = build()
    out = ROOT / "scenes" / "megacity.json"
    out.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    saved = ROOT / "projects" / "saved" / "megacity.json"
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"生成 {out}: {len(scene['entities'])} 实体, 城市放大 {CITY_SCALE}x, "
          f"CSM+PCSS+接触阴影+FXAA 全开")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
