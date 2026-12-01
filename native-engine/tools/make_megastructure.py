#!/usr/bin/env python3
"""生成巨构场景「COLOSSUS / 巨像之城」：极端尺度对比 + 自由相机穿越运镜。

这不是"围着小模型转圈"——核心是三件事：
1. 巨像：DamagedHelmet 放大 ~110 倍 → 约 200 米高，直插云霄。
2. 微城：脚下几百栋 5~25 米建筑 + 0.5 米人形列阵（360 倍尺度反差）。
3. 自由运镜：absolute position/look_at 关键帧 —— 高空俯瞰 → 俯冲穿越巨像 →
   贴脸掠过面罩 → 拉高俯瞰微城。全程不绕圈（需要本轮的 free camera 补丁）。

用法：
  python3 tools/make_megastructure.py
  python3 tools/render_video.py scenes/megastructure.json output/megastructure.mp4 \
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
    # 尺度基准：1 世界单位 = 1 米。巨像 200m，人 0.5m → 400 倍反差。
    s = {
        "name": "megastructure",
        "description": "巨像之城：200 米巨像 + 微城 + 人形列阵，自由相机俯冲穿越而非环绕",
        "camera": {
            # 自由相机关键帧：全部带 position + look_at → 引擎切到绝对坐标模式。
            # far=6000 保证巨构远景不被裁；near=0.5 抑制远景深度抖动。
            "distance": 300.0, "height": 120.0, "target_y": 90.0, "fov": 55.0,
            "far": 6000.0, "near": 0.5, "shadow_extent": 320.0,
            "path_duration": 7.0, "path_loop": False,
            "path": [
                # 1) 高空建立镜头：巨像全貌 + 脚下微城尽收眼底
                {"t": 0.00, "position": [260, 210, 520], "look_at": [0, 95, 0],
                 "fov": 52, "easing": "cubic"},
                # 2) 俯冲：朝巨像胸膛扎下去，微城在下方飞速掠过
                {"t": 0.28, "position": [95, 130, 210], "look_at": [0, 110, 0],
                 "fov": 62, "easing": "cubic"},
                # 3) 贴脸掠过面罩：巨大金属面罩填满画面（真正的"巨"）
                #    注意巨像半径约 100m，相机必须留在外壳之外，否则钻进模型内部拍到碎片。
                {"t": 0.50, "position": [48, 168, 255], "look_at": [0, 160, 0],
                 "fov": 50, "easing": "cubic"},
                # 4) 侧切到巨像肩部，露出身后天空与下方人形列阵
                {"t": 0.70, "position": [-154, 238, 172], "look_at": [0, 150, 0],
                 "fov": 55, "easing": "cubic"},
                # 5) 拉高回望：从巨像头顶俯瞰整座微城，人形小到看不见
                {"t": 1.00, "position": [-210, 330, 300], "look_at": [0, 60, 0],
                 "fov": 50, "easing": "smooth"},
            ],
        },
        # 太阳在巨像背后偏左：逆光勾出 200m 轮廓，正面靠点光与天空补光。
        "light": {
            "direction": [-0.55, 0.32, -0.45],
            "color": [1.0, 0.72, 0.48],
            "intensity": 4.5,
            "sun_disc": 4.0,
        },
        "fog": {
            "color": [0.38, 0.32, 0.30],
            "density": 0.0009,
            "height_falloff": 0.02,
            "scatter_g": 0.82,
            "inscatter": 1.2,
            "start": 30.0,
            "max_distance": 4000.0,
            "steps": 24,
        },
        "sky": dict(SKY_PRESETS["golden-hour"]),
        "post": {
            "tone_mapper": "agx", "agx_look": "punchy",
            "auto_exposure": False, "exposure": 1.15,
            "bloom_threshold": 1.9, "bloom_intensity": 0.42,
            "ambient_sky": [0.16, 0.20, 0.30],
            "ambient_ground": [0.05, 0.045, 0.04],
            "sky_horizon": [0.88, 0.52, 0.30],
            "sky_zenith": [0.05, 0.10, 0.22],
            "color_saturation": 1.12, "color_contrast": 1.20,
            "ssr_intensity": 0.55, "ssr_max_roughness": 0.3, "ssr_max_distance": 400.0,
            "ssgi_intensity": 0.5, "ssgi_distance": 60.0, "ssgi_denoise": 2,
            "ao_intensity": 0.8, "ao_radius": 6.0,
            "soft_shadow": True, "csm_enabled": False,
            "contact_shadow_enabled": False,
            "dof_enabled": False,
            "taa_enabled": True,
            "particle_intensity": 0.6,
            "fog_density": 0.0009, "fog_max_distance": 4000.0,
        },
        # 大半径点光（巨构尺度下半径必须够大，否则只照亮一小块）
        "lights": [
            new_light([-60, 120, 40], color=[1.0, 0.62, 0.32], radius=320.0, intensity=90.0),
            new_light([70, 90, 60], color=[0.35, 0.60, 1.0], radius=300.0, intensity=70.0),
            new_light([0, 40, -90], color=[1.0, 0.78, 0.42], radius=260.0, intensity=60.0),
            new_light([0, 260, 0], color=[0.6, 0.75, 1.0], radius=400.0, intensity=70.0),
        ],
        "entities": [],
        "particles": [],
    }

    ents = s["entities"]

    # 1. 无限地面（远处被雾吃掉，制造"世界没有边界"的错觉）
    ents.append(new_entity("ground", "plane", size=3000.0, position=[0.0, -2.0, 0.0],
                           color=[0.14, 0.13, 0.12], metallic=0.18, roughness=0.72,
                           texture=WALL_TEX))

    # 2. 巨像基座：三级巨型石台，每级 40~80 米，衬托 200 米本体
    for i, (y, r) in enumerate([(6.0, 92.0), (18.0, 74.0), (30.0, 58.0)]):
        ents.append(new_entity(f"mega-daise-{i}", "cylinder", position=[0.0, y, 0.0],
                               radius=r, height=18.0, color=[0.32, 0.29, 0.26],
                               metallic=0.08, roughness=0.78, texture=TRIM_TEX))

    # 3. 巨像本体：DamagedHelmet 放大约 110 倍（~200 米），面朝镜头方向
    scale = MODEL_SCALES["damaged-helmet"] * 112.0
    ents.append(new_entity(
        "COLOSSUS", "cube", model=MODELS["damaged-helmet"],
        position=[0.0, 148.0, 0.0], scale=[scale, scale, scale],
        rotation=[90.0, -16.0, 0.0], spin=0.0,
    ))

    # 4. 微城：中心周围 8 个扇区，每区 6~8 栋 5~25 米建筑 —— 与巨像形成尺度对比
    #    位置刻意离基座远一些（>110m），避免被基座遮挡。
    rng = 20261130
    def rand() -> float:
        nonlocal rng
        rng = (rng * 1664525 + 1013904223) & 0xFFFFFFFF
        return rng / 0xFFFFFFFF

    cid = 0
    for ring, (r0, r1, count) in enumerate([(120.0, 210.0, 28), (220.0, 380.0, 26)]):
        for i in range(count):
            a = (i / count) * math.tau + ring * 0.24 + rand() * 0.18
            r = r0 + (r1 - r0) * rand()
            x, z = math.cos(a) * r, math.sin(a) * r
            h = 6.0 + rand() * 22.0
            w = 4.0 + rand() * 8.0
            d = 4.0 + rand() * 8.0
            ents.append(new_entity(
                f"city-{cid}", "cube",
                position=[x, h * 0.5 - 1.0, z], scale=[w, h, d],
                color=[0.30 + rand() * 0.14, 0.29 + rand() * 0.12, 0.27 + rand() * 0.10],
                metallic=0.05, roughness=0.88, texture=WALL_TEX,
            ))
            cid += 1

    # 5. 人形列阵：0.5 米小球沿中轴排列，从巨像脚下延伸向远方 —— 尺度参照物
    #    在 200 米巨像面前这些点几乎看不见，正是"巨"的证据。
    for i in range(26):
        z = 105.0 + i * 9.0
        x = math.sin(i * 0.7) * 3.0
        ents.append(new_entity(
            f"human-{i}", "sphere", radius=0.5,
            position=[x, -0.4, z], scale=[1.0, 1.6, 1.0],
            color=[0.85, 0.55, 0.30], emissive=0.35, roughness=0.6,
        ))

    # 6. 巨柱遗迹：4 根 160~240 米断柱矗立四角，强化建筑尺度（不是发光柱）
    # 柱子避开建立镜头视线（相机在 +x/+z 侧看向原点，不要在 x≈0 的正前方立柱）。
    for i, (x, z, h) in enumerate([
        (-260.0, -80.0, 220.0), (300.0, -120.0, 180.0),
        (-300.0, 320.0, 150.0), (330.0, 380.0, 240.0),
    ]):
        ents.append(new_entity(
            f"mega-pillar-{i}", "cylinder",
            position=[x, h * 0.5 - 2.0, z], radius=9.0, height=h,
            color=[0.28, 0.27, 0.25], metallic=0.05, roughness=0.85,
            texture=WALL_TEX,
        ))

    # 7. 唯一的发光焦点：巨像胸口一枚小小的暖色信标（不是满屏灯管）
    ents.append(new_entity(
        "beacon", "sphere", radius=3.0,
        position=[0.0, 120.0, 34.0], scale=[1.0, 1.0, 1.0],
        color=[1.0, 0.7, 0.35], emissive=0.8, roughness=0.3,
    ))

    problems = validate(s)
    if problems:
        raise RuntimeError(f"场景校验失败: {problems}")
    return s


def main() -> int:
    scene = build()
    out = ROOT / "scenes" / "megastructure.json"
    out.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    saved = ROOT / "projects" / "saved" / "megastructure.json"
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    glow = [e for e in scene["entities"] if e.get("emissive", 0) > 0]
    print(f"生成 {out}: {len(scene['entities'])} 实体, "
          f"发光实体 {len(glow)} 个 (总 emissive {sum(e['emissive'] for e in glow):.2f}), "
          f"4 灯, far={scene['camera']['far']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
