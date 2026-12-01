#!/usr/bin/env python3
"""生成巨构场景「TITAN / 通天塔」：2000 米巨塔 + 微城 + 攀升穿越运镜。

与 make_megastructure.py（巨像版）互补，这版是更纯粹的巨构：
- 埃菲尔铁塔放大约 60 倍 → 高约 2000 米，从塔基仰视时塔尖直插云霄、抬头看不到顶。
- 塔基周围 5~30 米建筑群 + 0.5 米人形列阵 → 4000 倍尺度反差。
- 自由相机：塔基仰视 → 沿塔身攀升 → 穿越塔顶 → 高空俯瞰整座城市。
  全部用绝对 position/look_at 关键帧，不绕圈。

用法：
  python3 tools/make_titan.py
  python3 tools/render_video.py scenes/titan.json output/titan.mp4 \
      --frames 168 --fps 24 --width 1280 --height 720
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from scene_model import (  # noqa: E402
    MODELS, MODEL_SCALES, SKY_PRESETS, new_entity, new_light, validate,
)

WALL_TEX = "assets/models/FortModule/textures/modular_fort_01_wall_diff_1k.jpg"
TRIM_TEX = "assets/models/FortModule/textures/modular_fort_01_trim_diff_1k.jpg"


def build() -> dict:
    TITAN_SCALE = MODEL_SCALES["eiffel-tower"] * 60.0  # → 约 2000 米高

    s = {
        "name": "titan",
        "description": "通天塔：2000 米巨构 + 微城 + 人形列阵，自由相机从塔基攀升穿越而非环绕",
        "camera": {
            "distance": 600.0, "height": 20.0, "target_y": 800.0, "fov": 60.0,
            "far": 12000.0, "near": 1.0, "shadow_extent": 500.0,
            "path_duration": 7.0, "path_loop": False,
            "path": [
                # 1) 塔基仰视：抬头看不到顶，星空里塔尖直插云霄（最震撼的一帧）
                {"t": 0.00, "position": [260, 18, 420], "look_at": [0, 900, 0],
                 "fov": 62, "easing": "cubic"},
                # 2) 拉到极远，塔身全貌 + 脚下微城同框（建立尺度关系）
                {"t": 0.22, "position": [1500, 520, 2100], "look_at": [0, 620, 0],
                 "fov": 52, "easing": "cubic"},
                # 3) 沿塔身攀升：从 300m 高度贴着钢铁结构向上冲
                {"t": 0.45, "position": [120, 420, 260], "look_at": [0, 1100, 0],
                 "fov": 60, "easing": "cubic"},
                # 4) 接近塔顶：在 1700m 高度回望，塔尖触手可及
                {"t": 0.68, "position": [90, 1650, 180], "look_at": [0, 1950, 0],
                 "fov": 55, "easing": "cubic"},
                # 5) 高空侧后远眺：塔身全身 + 微城 + 地平线同框。
                #    不做垂直俯视——正上方看塔基是个大色块，反而丢掉尺度感。
                {"t": 1.00, "position": [-2100, 780, 2600], "look_at": [0, 700, 0],
                 "fov": 50, "easing": "smooth"},
            ],
        },
        "light": {
            "direction": [-0.5, 0.42, -0.38],
            "color": [1.0, 0.74, 0.52],
            "intensity": 4.5,
            "sun_disc": 3.0,
        },
        "fog": {
            "color": [0.34, 0.30, 0.30],
            "density": 0.00032,
            "height_falloff": 0.012,
            "scatter_g": 0.82,
            "inscatter": 1.3,
            "start": 60.0,
            "max_distance": 9000.0,
            "steps": 20,
        },
        # 用 golden-hour 程序化天空：日落暖色地平线 + 高空星空 + 月亮
        "sky": dict(SKY_PRESETS["golden-hour"]),
        "post": {
            "tone_mapper": "agx", "agx_look": "punchy",
            "auto_exposure": False, "exposure": 1.5,
            "bloom_threshold": 2.0, "bloom_intensity": 0.38,
            "ambient_sky": [0.14, 0.18, 0.30],
            "ambient_ground": [0.04, 0.04, 0.05],
            "sky_horizon": [0.85, 0.46, 0.27],
            "sky_zenith": [0.03, 0.05, 0.13],
            "color_saturation": 1.1, "color_contrast": 1.2,
            "ssr_intensity": 0.4, "ssr_max_roughness": 0.35, "ssr_max_distance": 500.0,
            "ssgi_intensity": 0.4, "ssgi_distance": 80.0, "ssgi_denoise": 2,
            "ao_intensity": 0.75, "ao_radius": 8.0,
            "soft_shadow": False, "csm_enabled": False,
            "contact_shadow_enabled": False,
            "dof_enabled": False, "taa_enabled": True,
            "particle_intensity": 0.5,
            "fog_density": 0.00032, "fog_max_distance": 9000.0,
        },
        "lights": [
            new_light([-180, 120, 140], color=[1.0, 0.60, 0.30], radius=600.0, intensity=140.0),
            new_light([200, 90, 180], color=[0.35, 0.58, 1.0], radius=500.0, intensity=100.0),
            new_light([0, 1500, 0], color=[1.0, 0.80, 0.50], radius=800.0, intensity=160.0),
            new_light([0, 2600, 0], color=[0.55, 0.72, 1.0], radius=900.0, intensity=120.0),
        ],
        "entities": [],
        "particles": [],
    }

    ents = s["entities"]

    # 1. 无边界地面
    ents.append(new_entity("ground", "plane", size=6000.0, position=[0.0, -3.0, 0.0],
                           color=[0.13, 0.12, 0.11], metallic=0.15, roughness=0.76,
                           texture=WALL_TEX))

    # 2. 2000 米通天塔本体
    ents.append(new_entity(
        "TITAN", "cube", model=MODELS["eiffel-tower"],
        position=[0.0, 0.0, 0.0], scale=[TITAN_SCALE] * 3,
        rotation=[0.0, 0.0, 0.0], spin=0.0,
    ))

    # 3. 塔基巨型台阶（给塔一个"地基"尺度锚）
    for i, (y, r) in enumerate([(10.0, 220.0), (26.0, 180.0), (42.0, 140.0)]):
        ents.append(new_entity(
            f"plinth-{i}", "cylinder", position=[0.0, y, 0.0],
            radius=r, height=20.0, color=[0.30, 0.27, 0.24],
            metallic=0.05, roughness=0.85, texture=TRIM_TEX,
        ))

    # 4. 微城：塔基外围 8 个扇区的低矮建筑（5~30 米）
    rng = 20491201
    def rand() -> float:
        nonlocal rng
        rng = (rng * 1664525 + 1013904223) & 0xFFFFFFFF
        return rng / 0xFFFFFFFF

    cid = 0
    for ring, (r0, r1, count) in enumerate([(260.0, 520.0, 26), (560.0, 1100.0, 28)]):
        for i in range(count):
            a = (i / count) * math.tau + ring * 0.3 + rand() * 0.2
            r = r0 + (r1 - r0) * rand()
            x, z = math.cos(a) * r, math.sin(a) * r
            h = 8.0 + rand() * 24.0
            w = 6.0 + rand() * 12.0
            d = 6.0 + rand() * 12.0
            ents.append(new_entity(
                f"city-{cid}", "cube",
                position=[x, h * 0.5 - 3.0, z], scale=[w, h, d],
                color=[0.28 + rand() * 0.14, 0.27 + rand() * 0.12, 0.25 + rand() * 0.10],
                metallic=0.04, roughness=0.9, texture=WALL_TEX,
            ))
            cid += 1

    # 5. 人形光点列阵：0.5 米，沿中轴延伸向塔基（尺度参照）
    for i in range(24):
        z = 160.0 + i * 16.0
        x = math.sin(i * 0.6) * 4.0
        ents.append(new_entity(
            f"human-{i}", "sphere", radius=0.5,
            position=[x, -1.0, z], scale=[1.0, 1.6, 1.0],
            color=[0.9, 0.6, 0.32], emissive=0.32, roughness=0.6,
        ))

    problems = validate(s)
    if problems:
        raise RuntimeError(f"场景校验失败: {problems}")
    return s


def main() -> int:
    scene = build()
    out = ROOT / "scenes" / "titan.json"
    out.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    saved = ROOT / "projects" / "saved" / "titan.json"
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    glow = [e for e in scene["entities"] if e.get("emissive", 0) > 0]
    print(f"生成 {out}: {len(scene['entities'])} 实体, "
          f"发光实体 {len(glow)} 个 (总 {sum(e['emissive'] for e in glow):.2f}), "
          f"4 灯, far={scene['camera']['far']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
