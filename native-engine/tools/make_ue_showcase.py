#!/usr/bin/env python3
"""生成「黄昏废墟」UE 演示风格场景：主体 + 电影布光 + 环境叙事，非光污染。

和 neon-sanctum 克制版的区别：
- neon-sanctum 只有头盔 + 一圈平柱，缺少深度层；本场景加入远景巨像、破碎石梁、
  湿地反射、前景剪影，让画面有 UE 演示常见的「世界感」。
- 色彩来自低角度金色逆光 + 冷蓝补光 + 4 个分区点光，不靠堆 emissive。
- 全场只有 1 条极弱台座边缘光（emissive=0.45），bloom 0.5，避免回到光污染。

用法：
  python3 tools/make_ue_showcase.py
  python3 tools/render_video.py scenes/ue-showcase.json output/ue-showcase.mp4 \
      --frames 144 --fps 24 --width 1280 --height 720
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from camera_path import normalize_path  # noqa: E402
from scene_model import (  # noqa: E402
    MODELS, MODEL_ROTATIONS, MODEL_SCALES, SKY_PRESETS,
    build_emitter, new_entity, new_light, validate,
)

WALL_TEX = "assets/models/FortModule/textures/modular_fort_01_wall_diff_1k.jpg"
TRIM_TEX = "assets/models/FortModule/textures/modular_fort_01_trim_diff_1k.jpg"
PLASTER_TEX = "assets/models/FortModule/textures/modular_fort_01_plaster_diff_1k.jpg"


def _model_entity(entity_id: str, key: str, position: list[float],
                  scale_mul: float = 1.0, rotation: list[float] | None = None) -> dict:
    rot = list(rotation if rotation is not None else MODEL_ROTATIONS.get(key, [0.0, 0.0, 0.0]))
    s = float(MODEL_SCALES.get(key, 1.0)) * scale_mul
    return new_entity(
        entity_id, "cube", model=MODELS[key], position=position,
        scale=[s, s, s], rotation=rot,
    )


def build() -> dict:
    s = {
        "name": "ue-showcase",
        "description": "黄昏废墟：低角度金色逆光 + 冷蓝补光 + 湿地反射 + 远景巨像，电影感非光污染",
        "camera": {
            "distance": 14.0, "height": 1.5, "target_y": 2.6, "fov": 50.0,
            "yaw": -24.0, "orbit_speed": 0.0, "path_duration": 6.0, "path_loop": False,
            "path": normalize_path([
                # 相机从侧前方低机位推进到主体特写；全程走在空旷中轴，不穿前景柱子。
                {"t": 0.00, "yaw": -24.0, "distance": 15.0, "height": 1.25, "target_y": 2.7, "fov": 52.0, "easing": "cubic"},
                {"t": 0.45, "yaw": -10.0, "distance": 12.5, "height": 1.55, "target_y": 2.6, "fov": 47.0, "easing": "cubic"},
                {"t": 0.75, "yaw": 4.0, "distance": 10.5, "height": 1.8, "target_y": 2.5, "fov": 44.0, "easing": "cubic"},
                {"t": 1.00, "yaw": 14.0, "distance": 9.2, "height": 2.0, "target_y": 2.45, "fov": 42.0, "easing": "smooth"},
            ]),
        },
        # 太阳在主体背后偏左、贴近地平线：产生轮廓光、长阴影和体积光束。
        "light": {
            "direction": [-0.55, 0.18, -0.55],
            "color": [1.0, 0.55, 0.25],
            "intensity": 9.0,
            "sun_disc": 5.0,
        },
        "fog": {
            # 雾要「看得见光」而不是「盖住画面」：密度减半，散射前推，颜色压暗。
            "color": [0.35, 0.24, 0.22],
            "density": 0.011,
            "height_falloff": 0.12,
            "scatter_g": 0.85,
            "inscatter": 1.1,
            "start": 3.0,
            "max_distance": 120.0,
            "steps": 24,
        },
        "sky": dict(SKY_PRESETS["blue-hour"]),
        "post": {
            # UE5 AgX 电影色调 + 高对比 look：让金属高光和暗部层次同时保留。
            "tone_mapper": "agx",
            "agx_look": "punchy",
            "auto_exposure": False,
            "exposure": 1.25,
            "bloom_threshold": 1.8,
            "bloom_intensity": 0.45,
            "ambient_sky": [0.16, 0.22, 0.36],
            "ambient_ground": [0.05, 0.045, 0.04],
            "sky_horizon": [0.55, 0.28, 0.16],
            "sky_zenith": [0.03, 0.06, 0.14],
            "color_saturation": 1.15,
            "color_contrast": 1.22,
            "color_temperature": 0.02,
            "ssr_intensity": 0.85,
            "ssr_max_roughness": 0.32,
            "ssr_max_distance": 42.0,
            "ssgi_intensity": 1.0,
            "ssgi_distance": 16.0,
            "ssgi_denoise": 2,
            "ao_intensity": 1.0,
            "ao_radius": 2.2,
            "soft_shadow": True,
            "csm_enabled": True,
            "contact_shadow_enabled": True,
            "contact_shadow_length": 0.8,
            "contact_shadow_strength": 0.9,
            "dof_enabled": True,
            "dof_focus_distance": 10.0,
            "dof_aperture": 4.5,
            "dof_max_coc": 7.0,
            "taa_enabled": True,
            "motion_blur_enabled": True,
            "motion_blur_intensity": 0.35,
            "motion_blur_samples": 12,
            "particle_intensity": 0.8,
            "fog_density": 0.011,
            "fog_max_distance": 120.0,
        },
        # 四灯分区：暖主光塑形、冷补光拉开色温、背后轮廓光、低角度地面反弹。
        "lights": [
            new_light([-4.5, 4.5, 4.0], color=[1.0, 0.52, 0.24], radius=10.0, intensity=10.0),
            new_light([5.0, 3.0, 3.0], color=[0.22, 0.52, 1.0], radius=11.0, intensity=7.0),
            new_light([0.0, 5.0, -9.0], color=[1.0, 0.78, 0.38], radius=14.0, intensity=14.0),
            new_light([0.0, 1.0, 5.0], color=[1.0, 0.35, 0.12], radius=7.0, intensity=3.0),
        ],
        "entities": [],
        "particles": [
            # 稀疏尘埃：只在逆光里捕捉亮点，不做能量雨，不制造光污染。
            build_emitter("dust-motes", "sun-dust", {
                "position": [0.0, 3.0, -1.0], "count": 90,
                "size": 0.05, "size_end": 0.025, "intensity": 0.5,
                "color": [1.0, 0.82, 0.52], "color_end": [0.62, 0.52, 0.42],
            }),
        ],
    }

    ents = s["entities"]

    # 1. 湿石地面：低粗糙度让 SSR 把天空和点光反射出来，但自身不发光。
    ents.append(new_entity("ground", "plane", size=80.0, position=[0.0, -0.62, 0.0],
                           color=[0.07, 0.065, 0.06], metallic=0.45, roughness=0.16,
                           texture=WALL_TEX))

    # 2. 三处积水：被光打亮时提供镜面层次，而不是靠自发光“假亮”。
    for i, (x, z, w, d) in enumerate([(-3.2, 2.5, 4.0, 1.8),
                                      (3.6, 1.0, 3.2, 2.2),
                                      (0.0, -4.0, 5.0, 1.4)]):
        ents.append(new_entity(f"puddle-{i}", "cube", position=[x, -0.58, z],
                               scale=[w, 0.02, d], color=[0.045, 0.055, 0.07],
                               metallic=0.65, roughness=0.08))

    # 3. 三级石台：把视线托向悬浮主体。
    for i, (y, half) in enumerate([(-0.55, 4.4), (-0.20, 3.5), (0.15, 2.6)]):
        ents.append(new_entity(f"dais-{i}", "cylinder", position=[0.0, y, 0.0],
                               radius=half, height=0.42,
                               color=[0.30, 0.28, 0.26], metallic=0.12, roughness=0.55,
                               texture=TRIM_TEX))

    # 4. 一条极弱台座边缘光：全场唯一 emissive，只勾轮廓不做光源。
    ents.append(new_entity("rim-strip", "cube", position=[0.0, 0.72, -1.7],
                           scale=[2.4, 0.05, 0.08], color=[1.0, 0.58, 0.25],
                           emissive=0.45, metallic=0.2, roughness=0.35))

    # 5. 柱廊：左右两列，材质来自 FortModule 贴图；相机中轴留空。
    for side in (-1, 1):
        for i, z in enumerate([-10.0, -6.5, -3.0, 0.5, 4.0]):
            x = side * (7.6 + 0.25 * (i % 2))
            h = 7.6 + 0.8 * ((i + (side + 1)) % 3)
            ents.append(new_entity(f"col-{side}-{i}", "cylinder",
                                   position=[x, h * 0.5 - 0.4, z],
                                   radius=0.52, height=h,
                                   color=[0.30, 0.28, 0.26], metallic=0.05, roughness=0.82,
                                   texture=WALL_TEX))
            # 柱头改成圆柱：避免方块柱头变成 T 字形剪影，破坏石构建筑感。
            ents.append(new_entity(f"cap-{side}-{i}", "cylinder",
                                   position=[x, h - 0.35, z],
                                   radius=0.72, height=0.34,
                                   color=[0.32, 0.29, 0.27], metallic=0.08, roughness=0.68,
                                   texture=TRIM_TEX))

    # 6. 远景巨像与断梁：提供剪影和深度层，避免背景只有“一圈柱子”。
    for i, (key, x, z, mul) in enumerate([
        ("gothic-statue", -11.0, -10.0, 6.0),
        ("gothic-statue", 11.0, -10.0, 6.0),
    ]):
        ents.append(_model_entity(f"guardian-{i}", key, [x, 0.0, z], mul))
    # 横穿拱面的断梁会切断画框，移除；石拱本身已提供足够的结构叙事。
    # 6b. 巨型残破拱门：真正的半圆网格模型（tools/make_stone_arch.py 生成），
    #     不是方块拼台阶。逆光从拱后打过来，形成主体背后的尺度画框。
    ents.append(_model_entity("stone-arch", "stone-arch", [0.0, 2.0, -7.5], scale_mul=1.0))

    # 7. 主体：DamagedHelmet。金属漆面承载金色逆光和青蓝补光的色彩分区。
    ents.append(_model_entity("hero-helmet", "damaged-helmet", [0.0, 2.55, 0.0],
                              scale_mul=1.9, rotation=[90.0, -18.0, 0.0]))

    problems = validate(s)
    if problems:
        raise RuntimeError(f"场景校验失败: {problems}")
    return s


def main() -> int:
    scene = build()
    out = ROOT / "scenes" / "ue-showcase.json"
    out.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    saved = ROOT / "projects" / "saved" / "ue-showcase.json"
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    emissive = [e for e in scene["entities"] if e.get("emissive", 0) > 0]
    print(f"生成 {out}: {len(scene['entities'])} 实体, "
          f"发光实体 {len(emissive)} 个 (总 emissive {sum(e['emissive'] for e in emissive):.2f}), "
          f"{len(scene['lights'])} 灯, {sum(p['count'] for p in scene['particles'])} 粒子")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
