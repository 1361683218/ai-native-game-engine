#!/usr/bin/env python3
"""写实路线场景编排器：Poly Haven CC0 PBR 资产 + 编码布光规则 + 数据化运镜。

与 town_composer.py（风格化）互补，把"美术决策编码成可复用流程"扩展到写实路线。
复用项目既有的 scene_model.py（blank_scene / new_entity / new_light / validate）。

实测沉淀的布光规则（2026-11-29 从 gallery / gallery-dark 两版对照得出）：
- 浅色版 fog 0.018 + bloom 0.8 → 画面发灰像技术演示
- 深色版 fog 0.004 + bloom 0.35 + SSR 0.75 + 强主光 → 金属/锁链/反射全出来
→ 布光预设必须成套调整（雾/曝光/环境光/SSR/bloom 联动），不能只改单项。

用法：
  python3 tools/gallery_composer.py --mood noir --seed 42 --out scenes/generated-gallery.json
  python3 tools/render_video.py scenes/generated-gallery.json output/gallery.mp4 --frames 96
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
from scene_model import blank_scene, new_entity, new_light, MODELS, MODEL_SCALES, validate  # noqa: E402

# 布光预设：成套参数（雾/曝光/环境光/SSR/bloom 联动，实测规则）
MOODS = {
    'noir': {
        'desc': '深色画廊：冷暗背景 + 暖金侧光 + 强地面反射，突出金属与石材质感',
        'light': {'direction': [-0.5, 0.75, 0.4], 'color': [1.0, 0.85, 0.68], 'intensity': 4.0, 'sun_disc': 2.0},
        'fog_color': [0.06, 0.07, 0.10], 'fog_density': 0.004, 'fog_start': 8.0,
        'exposure': 1.3, 'bloom_intensity': 0.35, 'bloom_threshold': 1.1,
        'ambient_sky': [0.10, 0.12, 0.18], 'ambient_ground': [0.03, 0.03, 0.04],
        'sky_horizon': [0.05, 0.06, 0.09], 'sky_zenith': [0.01, 0.01, 0.02],
        'ssr_intensity': 0.75, 'ssr_max_roughness': 0.45,
        'ground_color': [0.05, 0.055, 0.065], 'ground_metallic': 0.35, 'ground_roughness': 0.18,
        'fill': [0.35, 0.62, 1.0], 'rim': [1.0, 0.72, 0.4],
    },
    'atelier': {
        'desc': '明亮工作室：中性天光 + 柔和补光，适合看清材质本色',
        'light': {'direction': [-0.4, 0.8, 0.5], 'color': [1.0, 0.95, 0.88], 'intensity': 3.0, 'sun_disc': 3.0},
        'fog_color': [0.62, 0.68, 0.78], 'fog_density': 0.008, 'fog_start': 12.0,
        'exposure': 1.15, 'bloom_intensity': 0.5, 'bloom_threshold': 1.2,
        'ambient_sky': [0.22, 0.25, 0.32], 'ambient_ground': [0.10, 0.10, 0.12],
        'sky_horizon': [0.42, 0.48, 0.58], 'sky_zenith': [0.18, 0.22, 0.32],
        'ssr_intensity': 0.4, 'ssr_max_roughness': 0.6,
        'ground_color': [0.28, 0.30, 0.34], 'ground_metallic': 0.15, 'ground_roughness': 0.45,
        'fill': [0.55, 0.75, 1.0], 'rim': [1.0, 0.88, 0.7],
    },
    'sunset': {
        'desc': '暮色展厅：暖金逆光 + 蓝紫天空，强轮廓与体积感',
        'light': {'direction': [-0.72, 0.34, -0.62], 'color': [1.0, 0.62, 0.3], 'intensity': 6.0, 'sun_disc': 4.0},
        'fog_color': [0.16, 0.10, 0.14], 'fog_density': 0.012, 'fog_start': 5.0,
        'exposure': 1.05, 'bloom_intensity': 0.7, 'bloom_threshold': 1.6,
        'ambient_sky': [0.10, 0.09, 0.18], 'ambient_ground': [0.03, 0.02, 0.04],
        'sky_horizon': [0.32, 0.14, 0.12], 'sky_zenith': [0.04, 0.03, 0.10],
        'ssr_intensity': 0.55, 'ssr_max_roughness': 0.5,
        'ground_color': [0.10, 0.08, 0.09], 'ground_metallic': 0.45, 'ground_roughness': 0.25,
        'fill': [0.4, 0.55, 1.0], 'rim': [1.0, 0.5, 0.25],
    },
}

# 展品位：三类雕塑的实测摆放尺度（gothic 1.74m / horse 0.22m / ray 0.59m）
EXHIBITS = [
    ('gothic-statue', -2.8, 0.0, 1.5, 180.0, 0.7),
    ('porcelain-horse', 0.0, -0.4, 1.0, 25.0, 0.72),
    ('bronze-ray', 2.8, 0.2, 1.8, -30.0, 1.15),
]


def build(mood='noir', seed=42, name=None):
    rng = random.Random(seed)
    p = MOODS[mood]
    s = blank_scene(name or f'generated-gallery-{mood}', 'custom')
    s['description'] = (f'程序化写实展厅（mood={mood}, seed={seed}）：'
                        f'{p["desc"]}。tools/gallery_composer.py 生成，Poly Haven CC0 资产。')

    # 布光预设成套应用
    s['light'] = p['light']
    s['fog'] = {'color': p['fog_color'], 'density': p['fog_density'],
                'start': p['fog_start'], 'max_distance': 90.0, 'steps': 24}
    s['post'].update({
        'auto_exposure': False, 'exposure': p['exposure'],
        'bloom_threshold': p['bloom_threshold'], 'bloom_intensity': p['bloom_intensity'],
        'fog_color': p['fog_color'], 'fog_density': p['fog_density'],
        'fog_start': p['fog_start'], 'fog_max_distance': 90.0,
        'ambient_sky': p['ambient_sky'], 'ambient_ground': p['ambient_ground'],
        'sky_horizon': p['sky_horizon'], 'sky_zenith': p['sky_zenith'],
        'ssr_intensity': p['ssr_intensity'], 'ssr_max_roughness': p['ssr_max_roughness'],
        'dof_enabled': False, 'taa_enabled': True,
    })

    # 地面：抛光反射面（深色版靠它托起展品）
    ground = s['entities'][0]
    ground['size'] = 60.0
    ground['position'] = [0.0, -0.02, 0.0]
    ground['color'] = p['ground_color']
    ground['metallic'] = p['ground_metallic']
    ground['roughness'] = p['ground_roughness']

    # 展台：三级递进，把视线托向展品
    for i, (x, y, half) in enumerate([(-2.8, 0.35, 0.9), (0.0, 0.42, 0.95), (2.8, 0.35, 0.9)]):
        s['entities'].append(new_entity(
            f'pedestal_{i}', 'cylinder', position=[x, y, 0.0 if i != 0 else 0.0],
            scale=[half, y * 2, half], color=[0.14, 0.15, 0.17],
            metallic=0.15, roughness=0.5))

    # 展品：用注册表语义名 + 自动缩放
    for key, x, z, user_scale, ry, y in EXHIBITS:
        sc = MODEL_SCALES[key] * user_scale
        s['entities'].append(new_entity(
            key, 'cube', model=MODELS[key], position=[x, y, z],
            scale=[sc, sc, sc], rotation=[0.0, ry, 0.0]))

    # 吊灯（聚光焦点）：用 1k 贴图版，挂在展品上方
    chandelier = MODELS.get('chandelier')
    if chandelier:
        for i, x in enumerate([-2.8, 2.8]):
            s['entities'].append(new_entity(
                f'chandelier_{i}', 'cube', model=chandelier,
                position=[x, 3.2, -1.0], scale=[1.2, 1.2, 1.2]))

    # 灯光三件套：暖侧光（主）+ 冷补光 + 暖轮廓光
    s['lights'] = [
        new_light([-3.0, 2.6, 2.0], color=p['fill'], radius=9.0, intensity=2.6),
        new_light([3.0, 2.4, 1.6], color=p['rim'], radius=9.0, intensity=2.8),
        new_light([0.0, 3.0, -2.5], color=[0.7, 0.85, 1.0], radius=8.0, intensity=1.8),
    ]

    # 数据化运镜：远景 → 侧移 → 主体特写（用引擎 Hermite 插值）
    s['camera'] = {
        'distance': 9.0, 'height': 2.6, 'target_y': 1.4, 'fov': 42,
        'orbit_speed': 0.0, 'yaw': -18.0,
        'path': [
            {'t': 0.0, 'yaw': -35, 'distance': 11.5, 'height': 3.2, 'target_y': 1.6, 'fov': 46, 'easing': 'cubic'},
            {'t': 0.45, 'yaw': -8, 'distance': 8.5, 'height': 2.3, 'target_y': 1.4, 'fov': 42, 'easing': 'cubic'},
            {'t': 1.0, 'yaw': 22, 'distance': 6.5, 'height': 1.9, 'target_y': 1.3, 'fov': 38, 'easing': 'cubic'},
        ],
    }
    return s


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description='程序化生成写实展厅场景')
    ap.add_argument('--mood', choices=list(MOODS), default='noir', help='布光情绪预设')
    ap.add_argument('--seed', type=int, default=42, help='随机种子（可复现）')
    ap.add_argument('--name', default=None, help='场景名')
    ap.add_argument('--out', default='scenes/generated-gallery.json', help='输出路径')
    a = ap.parse_args()
    sc = build(a.mood, a.seed, a.name)
    errs = validate(sc)
    if errs:
        print('场景校验失败:', errs, file=sys.stderr)
        raise SystemExit(1)
    Path(a.out).write_text(json.dumps(sc, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'生成 {a.out}: mood={a.mood} seed={a.seed} 实体={len(sc["entities"])}')
