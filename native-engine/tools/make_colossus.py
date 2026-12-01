#!/usr/bin/env python3
"""生成巨构场景「COLOSSUS / 万神殿塔」：实体巨构 + 真实光影，不玩线框把戏。

针对用户批评「没有光追/没有光影/像素感/塔模型烂」的正面回应：
- 弃用镂空铁塔（放大后全是闪烁细线），改用实心 PBR 石构神殿塔：
  收分塔身 + 逐层柱廊 + 巨型石拱 + 尖顶，全部带 FortModule 真实石墙贴图。
- 打开 CSM 两级级联 + PCSS 软阴影 + 接触阴影 + FXAA —— 地面有清晰长投影，
  柱廊在塔身投下条状阴影，物体不再是贴纸。
- 低角度强方向光（日落方向）+ 适度雾（不盖住阴影）+ AgX punchy。
- 自由相机：塔基仰视 → 拉远全貌 → 沿塔攀升 → 塔顶 → 高空俯瞰，全程不绕圈。

诚实边界：引擎无硬件光追，反射靠 SSR/SSGI 屏幕空间方案。

用法：
  python3 tools/make_colossus.py
  python3 tools/render_video.py scenes/colossus.json output/colossus.mp4 \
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
    MODELS, SKY_PRESETS, new_entity, new_light, validate,
)

WALL = "assets/models/FortModule/textures/modular_fort_01_wall_diff_1k.jpg"
TRIM = "assets/models/FortModule/textures/modular_fort_01_trim_diff_1k.jpg"
PLASTER = "assets/models/FortModule/textures/modular_fort_01_plaster_diff_1k.jpg"

# 塔身尺度：1 单位 = 1 米。塔高约 260 米，基座宽 120 米。
TOWER_H = 260.0


def build() -> dict:
    s = {
        "name": "colossus",
        "description": "万神殿塔：260 米实体 PBR 石构巨塔 + 真实光影 + 微城，自由相机攀升穿越",
        "camera": {
            "distance": 400.0, "height": 30.0, "target_y": 130.0, "fov": 55.0,
            "far": 6000.0, "near": 0.5, "shadow_extent": 420.0,
            "path_duration": 7.0, "path_loop": False,
            "path": [
                # 1) 塔基仰视：抬头看到塔身收分消失在暮色里
                {"t": 0.00, "position": [150, 14, 235], "look_at": [0, 150, 0],
                 "fov": 60, "easing": "cubic"},
                # 2) 拉远全貌：塔 + 基座 + 微城同框，长投影昭示尺度
                {"t": 0.22, "position": [420, 130, 620], "look_at": [0, 110, 0],
                 "fov": 52, "easing": "cubic"},
                # 3) 沿塔攀升：柱廊在身边掠过，塔身投下的条状阴影清晰可见
                {"t": 0.48, "position": [95, 175, 135], "look_at": [0, 215, 0],
                 "fov": 56, "easing": "cubic"},
                # 4) 塔顶回望：尖顶触手可及，脚下微城是第一层的立体拼图
                {"t": 0.72, "position": [70, 290, 110], "look_at": [0, 245, 0],
                 "fov": 54, "easing": "cubic"},
                # 5) 高空侧后远眺：整座巨构立在微城中央，黄昏长影铺满大地
                {"t": 1.00, "position": [-560, 240, 780], "look_at": [0, 110, 0],
                 "fov": 50, "easing": "smooth"},
            ],
        },
        # 主光从相机侧后方低角度打向塔身：既照亮正面，又在地面拖出长投影。
        # 之前方向放在塔背后 → 正面死黑，这不是"电影感"是没布光。
        "light": {
            "direction": [0.65, 0.38, 0.45],
            "color": [1.0, 0.78, 0.55],
            "intensity": 7.0,
            "sun_disc": 3.0,
        },
        "fog": {
            "color": [0.36, 0.31, 0.30],
            "density": 0.0007,
            "height_falloff": 0.015,
            "scatter_g": 0.78,
            "inscatter": 1.4,
            "start": 40.0,
            "max_distance": 5000.0,
            "steps": 20,
        },
        "sky": dict(SKY_PRESETS["golden-hour"]),
        "post": {
            "tone_mapper": "agx", "agx_look": "punchy",
            "auto_exposure": False, "exposure": 1.15,
            "bloom_threshold": 2.0, "bloom_intensity": 0.38,
            # 环境光提供基础可读性，但仍弱于主光以保留明暗对比
            "ambient_sky": [0.32, 0.36, 0.46],
            "ambient_ground": [0.10, 0.09, 0.08],
            "sky_horizon": [0.86, 0.48, 0.28],
            "sky_zenith": [0.03, 0.06, 0.14],
            "color_saturation": 1.08, "color_contrast": 1.25,
            # 屏幕空间反射/全局光照（引擎无硬件 RT，这是现有最强方案）
            "ssr_intensity": 0.75, "ssr_max_roughness": 0.4, "ssr_max_distance": 500.0,
            "ssgi_intensity": 0.85, "ssgi_distance": 90.0, "ssgi_denoise": 2,
            "ao_intensity": 1.1, "ao_radius": 10.0,
            # 全套真实光影
            "soft_shadow": True, "csm_enabled": True,
            "contact_shadow_enabled": True,
            "contact_shadow_length": 1.5, "contact_shadow_strength": 1.0,
            "contact_shadow_steps": 16,
            "dof_enabled": False,
            "taa_enabled": True,
            "fxaa_enabled": True,   # 抗锯齿：消除线框/远景细线闪烁
            "particle_intensity": 0.5,
            "fog_density": 0.0007, "fog_max_distance": 5000.0,
        },
        "lights": [
            new_light([-140, 90, 110], color=[1.0, 0.60, 0.30], radius=520.0, intensity=130.0),
            new_light([160, 70, 120], color=[0.32, 0.55, 1.0], radius=460.0, intensity=95.0),
            new_light([0, 240, 0], color=[1.0, 0.78, 0.45], radius=380.0, intensity=110.0),
            new_light([0, 30, 180], color=[1.0, 0.55, 0.25], radius=300.0, intensity=70.0),
        ],
        "entities": [],
        "particles": [],
    }

    ents = s["entities"]

    # 1. 地面：低粗糙度让 SSR 映出塔影， receives shadow
    ents.append(new_entity("ground", "plane", size=5000.0, position=[0.0, -2.0, 0.0],
                           color=[0.16, 0.145, 0.13], metallic=0.2, roughness=0.62,
                           texture=WALL))

    # 2. 巨型台基：三层收分，每级带 trim 贴图，接住塔的长投影
    for i, (y, r) in enumerate([(8.0, 96.0), (22.0, 80.0), (36.0, 66.0)]):
        ents.append(new_entity(
            f"plinth-{i}", "cylinder", position=[0.0, y, 0.0],
            radius=r, height=18.0, color=[0.44, 0.41, 0.37],
            metallic=0.04, roughness=0.84, texture=TRIM,
        ))

    # 3. 塔身：六层实心收分石构，逐层变窄，每层带 wall 贴图（真实石墙纹理）
    levels = [
        (52.0, 46.0, 32.0), (86.0, 42.0, 32.0), (120.0, 38.0, 30.0),
        (152.0, 34.0, 28.0), (182.0, 29.0, 26.0), (210.0, 24.0, 24.0),
    ]
    for i, (y, half, h) in enumerate(levels):
        ents.append(new_entity(
            f"tier-{i}", "cube", position=[0.0, y, 0.0],
            scale=[half * 2.0, h, half * 2.0],
            color=[0.50, 0.47, 0.43], metallic=0.02, roughness=0.88,
            texture=WALL,
        ))
        # 每层腰线（trim 贴图）提供横向层次和受光边缘
        ents.append(new_entity(
            f"belt-{i}", "cube", position=[0.0, y + h * 0.5 - 1.5, 0.0],
            scale=[half * 2.0 + 4.0, 3.0, half * 2.0 + 4.0],
            color=[0.54, 0.50, 0.45], metallic=0.03, roughness=0.8,
            texture=TRIM,
        ))

    # 4. 逐层柱廊：每层 8 根实心石柱，在塔身投下条状阴影（真正的"光影"）
    for li, (y, half, h) in enumerate(levels[:3]):
        for j in range(6):
            a = (j / 6) * math.tau + li * 0.18
            r = half + 4.0
            x, z = math.cos(a) * r, math.sin(a) * r
            ph = h - 8.0
            ents.append(new_entity(
                f"col-{li}-{j}", "cylinder",
                position=[x, y - h * 0.5 + ph * 0.5 + 3.0, z],
                radius=3.2, height=ph,
                color=[0.56, 0.52, 0.47], metallic=0.02, roughness=0.82,
                texture=WALL,
            ))

    # 5. 四面巨型石拱：用程序化 stone-arch 模型，给实体塔身的入口以建筑语言
    for j, (rot, off) in enumerate([(0.0, (0.0, 52.0)), (90.0, (52.0, 0.0)),
                                    (180.0, (0.0, -52.0)), (270.0, (-52.0, 0.0))]):
        ents.append(new_entity(
            f"gate-{j}", "cube", model=MODELS["stone-arch"],
            position=[off[0], 40.0, off[1]], scale=[6.5, 6.5, 6.5],
            rotation=[0.0, rot, 0.0],
        ))

    # 6. 尖顶：三层收分方锥 + 塔尖
    for i, (y, w, h) in enumerate([(232.0, 30.0, 18.0), (248.0, 18.0, 16.0), (262.0, 8.0, 14.0)]):
        ents.append(new_entity(
            f"spire-{i}", "cone", position=[0.0, y, 0.0],
            radius=w, height=h, color=[0.44, 0.41, 0.38],
            metallic=0.08, roughness=0.7, texture=PLASTER,
        ))

    # 7. 微城：塔基外围 5~30 米建筑群，低矮不抢主体
    rng = 20261130
    def rand() -> float:
        nonlocal rng
        rng = (rng * 1664525 + 1013904223) & 0xFFFFFFFF
        return rng / 0xFFFFFFFF

    cid = 0
    for ring, (r0, r1, count) in enumerate([(130.0, 260.0, 16), (280.0, 560.0, 18)]):
        for i in range(count):
            a = (i / count) * math.tau + ring * 0.31 + rand() * 0.2
            r = r0 + (r1 - r0) * rand()
            x, z = math.cos(a) * r, math.sin(a) * r
            h = 6.0 + rand() * 24.0
            w = 5.0 + rand() * 10.0
            d = 5.0 + rand() * 10.0
            ents.append(new_entity(
                f"city-{cid}", "cube",
                position=[x, h * 0.5 - 2.0, z], scale=[w, h, d],
                color=[0.31 + rand() * 0.12, 0.29 + rand() * 0.11, 0.26 + rand() * 0.09],
                metallic=0.03, roughness=0.9, texture=WALL,
            ))
            cid += 1

    # 8. 人形光点列阵：0.5 米，尺度参照（不是光污染，是标尺）
    for i in range(20):
        z = 110.0 + i * 14.0
        x = math.sin(i * 0.6) * 3.5
        ents.append(new_entity(
            f"human-{i}", "sphere", radius=0.5,
            position=[x, -1.0, z], scale=[1.0, 1.6, 1.0],
            color=[0.9, 0.6, 0.32], emissive=0.35, roughness=0.6,
        ))

    problems = validate(s)
    if problems:
        raise RuntimeError(f"场景校验失败: {problems}")
    return s


def main() -> int:
    scene = build()
    out = ROOT / "scenes" / "colossus.json"
    out.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    saved = ROOT / "projects" / "saved" / "colossus.json"
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    glow = [e for e in scene["entities"] if e.get("emissive", 0) > 0]
    print(f"生成 {out}: {len(scene['entities'])} 实体, "
          f"发光 {len(glow)} 个 (总 {sum(e['emissive'] for e in glow):.2f}), "
          f"光影 CSM+PCSS+接触+FXAA 全开")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
