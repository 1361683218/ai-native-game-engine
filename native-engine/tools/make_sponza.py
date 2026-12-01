#!/usr/bin/env python3
"""「石廊 / STONE COLONNADE」：Khronos Sponza（103 submesh / 19万顶点 / 26万三角形）
放大 12 倍做巨构宫殿内部。相机在柱廊内穿行——不是围着模型转圈。

画面核心：真实 PBR 石柱/拱顶/挂毯贴图 + 低角度侧光长影 + CSM/PCSS/接触阴影/FXAA。

用法：
  python3 tools/make_sponza.py
  python3 tools/render_video.py scenes/sponza.json output/sponza.mp4 \
      --frames 168 --fps 24 --width 1280 --height 720
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from scene_model import MODELS, validate  # noqa: E402

SCALE = 12.0  # 原场景约 30×11×18 单位 → 360×130×216 的巨构宫殿


def build() -> dict:
    s = {
        "name": "sponza",
        "description": "石廊：Sponza 巨构宫殿内部，柱廊穿行 + 全套光影 + 真实 PBR 材质",
        "camera": {
            "distance": 100.0, "height": 30.0, "target_y": 30.0, "fov": 58.0,
            "far": 4000.0, "near": 0.5, "shadow_extent": 400.0,
            "path_duration": 7.0, "path_loop": False,
            "path": [
                # 1) 建立：从柱廊斜侧看整个拱顶序列 + 彩色挂毯
                {"t": 0.00, "position": [60, 20, 40], "look_at": [-60, 30, -40],
                 "fov": 58, "easing": "cubic"},
                # 2) 推进：沿走廊向前，石柱从两侧掠过
                {"t": 0.30, "position": [-90, 14, 30], "look_at": [90, 20, -20],
                 "fov": 62, "easing": "cubic"},
                # 3) 仰视：抬头看层层拱顶，制造巨构压迫感
                {"t": 0.58, "position": [-30, 10, 10], "look_at": [20, 95, -30],
                 "fov": 68, "easing": "cubic"},
                # 4) 横移：柱廊中段，挂毯与长影
                {"t": 0.80, "position": [35, 16, -25], "look_at": [-45, 22, 30],
                 "fov": 60, "easing": "cubic"},
                # 5) 收尾：退回斜侧全景
                {"t": 1.00, "position": [75, 28, 65], "look_at": [-40, 35, -30],
                 "fov": 55, "easing": "smooth"},
            ],
        },
        # 低角度侧光：石柱投下长影，拱顶有明暗层次
        "light": {
            "direction": [0.72, 0.34, -0.30],
            "color": [1.0, 0.82, 0.62],
            "intensity": 4.2,
            "sun_disc": 2.5,
        },
        "fog": {
            "color": [0.30, 0.27, 0.26],
            "density": 0.0004,
            "height_falloff": 0.02,
            "scatter_g": 0.80,
            "inscatter": 0.8,
            "start": 40.0,
            "max_distance": 3000.0,
            "steps": 20,
        },
        "post": {
            "tone_mapper": "agx", "agx_look": "medium_high_contrast",
            "auto_exposure": False, "exposure": 1.5,  # 拱廊内部需要足够曝光，AgX 压住高光
            "bloom_threshold": 2.2, "bloom_intensity": 0.25,
            "ambient_sky": [0.38, 0.42, 0.52],
            "ambient_ground": [0.14, 0.12, 0.10],
            "color_saturation": 1.08, "color_contrast": 1.14,
            "ssr_intensity": 0.4, "ssr_max_roughness": 0.3, "ssr_max_distance": 200.0,
            "ao_intensity": 0.8, "ao_radius": 4.0,
            "soft_shadow": True, "csm_enabled": True, "contact_shadow_enabled": True,
            "contact_shadow_strength": 1.0, "contact_shadow_length": 1.0,
            "fxaa_enabled": True, "taa_enabled": True,
            "fog_density": 0.0004, "fog_max_distance": 3000.0,
        },
        "lights": [
            # 柱廊内两盏大半径暖/冷补光，避免拱顶死黑又不堆发光体
            {"position": [80, 60, 60], "color": [1.0, 0.70, 0.42],
             "radius": 400.0, "intensity": 70.0},
            {"position": [-80, 40, -40], "color": [0.42, 0.60, 1.0],
             "radius": 350.0, "intensity": 50.0},
        ],
        "entities": [
            new_entity_sponza(),
        ],
        "particles": [],
    }

    problems = validate(s)
    if problems:
        raise RuntimeError(f"场景校验失败: {problems}")
    return s


def new_entity_sponza() -> dict:
    return {
        "id": "SPONZA", "shape": "cube", "model": MODELS["sponza"],
        "position": [0.0, 0.0, 0.0], "scale": [SCALE, SCALE, SCALE],
        "rotation": [0.0, 0.0, 0.0],
        "color": [0.95, 0.93, 0.90],  # 接近原始贴图亮度
        "metallic": 0.0, "roughness": 0.85,
    }


def main() -> int:
    scene = build()
    out = ROOT / "scenes" / "sponza.json"
    out.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    saved = ROOT / "projects" / "saved" / "sponza.json"
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"生成 {out}: Sponza ×{SCALE}, 5 段柱廊穿行运镜, CSM+PCSS+接触阴影+FXAA")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
