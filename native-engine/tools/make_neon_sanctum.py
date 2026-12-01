#!/usr/bin/env python3
"""生成演示场景「星夜霓虹」克制版：暗调 + 精准布光 + 少量发光 + 主体突出。

2026-11-29 重做：前一版 38 个发光实体 / 总 emissive 49.2 = 光污染（用户否决）。
新版学 sanctum 的布光思路——柱子不发光靠点光照体积感，发光只留主体背后一个环。
绚丽 = 暗部有层次 + 亮部有节制 + 色彩和谐 + 主体有质感，不是堆发光。

用法：
  python3 tools/make_neon_sanctum.py
  python3 tools/render_video.py scenes/neon-sanctum.json output/neon-sanctum.mp4 --frames 144 --fps 24
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import mcp_server as m


def call(tool, args):
    r = m.handle_tool(tool, args)
    if not r.get('ok'):
        raise RuntimeError(f'{tool} 失败: {r}')
    return r


def build():
    # 1. 新场景 + 夜景基调
    call('new_scene', {'name': 'neon-sanctum', 'preset': 'night'})
    s = m._current

    # 2. 星空：深色干净背景，让彩色光照更突出
    call('apply_sky_preset', {'name': 'starry-night'})
    s['sky']['star_intensity'] = 1.3

    # 3. 轻雾：给光束一点体积感，不要 god_rays 那么重
    call('apply_fog_preset', {'name': 'night_fog'})
    s['fog']['density'] = 0.010
    s['post'].update({'fog_density': 0.010, 'fog_max_distance': 90.0})

    # 4. 后处理：克制的 bloom（只在真正的高光上发光）
    s['post'].update({
        'auto_exposure': False, 'exposure': 1.4,
        'bloom_threshold': 1.6, 'bloom_intensity': 0.4,   # 大幅收敛（原 1.1/0.85）
        'ambient_sky': [0.08, 0.10, 0.16], 'ambient_ground': [0.025, 0.025, 0.035],
        'sky_horizon': [0.04, 0.05, 0.10], 'sky_zenith': [0.008, 0.012, 0.03],
        'ssr_intensity': 0.65, 'ssr_max_roughness': 0.35,
        'ssgi_intensity': 0.8, 'ssgi_distance': 12.0, 'ssgi_denoise': 2,
        'ao_intensity': 0.85, 'ao_radius': 1.2,
        'dof_enabled': True, 'dof_focus_distance': 8.0,
        'dof_aperture': 3.0, 'dof_max_coc': 6.0,
        'taa_enabled': True,
    })
    s['light'] = {
        'direction': [-0.6, 0.55, 0.4], 'color': [0.85, 0.88, 1.0],
        'intensity': 2.0, 'sun_disc': 2.0,   # 柔和冷色主光
    }

    # 5. 地面：深色镜面（反射光但不自发光）
    ground = s['entities'][0]
    ground.update({
        'size': 80.0, 'position': [0.0, -0.6, 0.0],
        'color': [0.055, 0.065, 0.085], 'metallic': 0.5, 'roughness': 0.22,
    })

    # 6. 三级石台，把视线托向主体
    for i, (y, half) in enumerate([(-0.55, 4.0), (-0.25, 3.1), (0.1, 2.3)]):
        s['entities'].append({
            'id': f'dais_{i}', 'shape': 'cylinder',
            'position': [0.0, y, 0.0], 'scale': [half, 0.4, half],
            'color': [0.10, 0.11, 0.14], 'metallic': 0.2, 'roughness': 0.5,
        })

    # 7b. 小柔环：主体背后，emissive 克制，只做轮廓不做光源
    s['entities'].append({
        'id': 'halo', 'shape': 'torus',
        'position': [0.0, 2.4, -1.5], 'scale': [1.5, 1.5, 1.5],
        'color': [0.9, 0.55, 0.25], 'emissive': 0.5,
        'metallic': 0.3, 'roughness': 0.4, 'rotation': [90.0, 0.0, 0.0],
    })

    # 8. 柱廊：深色石材，不发光——靠点光照出体积感（学 sanctum）
    for ring, (r, count, y) in enumerate([(10.0, 14, 2.4), (14.5, 18, 2.8)]):
        for i in range(count):
            a = 2 * math.pi * i / count
            # 交替两种石材色，靠光打出冷暖层次，而不是自己发光
            color = [0.22, 0.25, 0.32] if i % 2 == 0 else [0.28, 0.26, 0.24]
            s['entities'].append({
                'id': f'pillar_{ring}_{i}', 'shape': 'cylinder',
                'position': [r * math.cos(a), y, r * math.sin(a)],
                'scale': [0.35, y * 2, 0.35],
                'color': color, 'emissive': 0.0,
                'metallic': 0.15, 'roughness': 0.6,
            })

    # 9. 主体：DamagedHelmet（金属质感焦点，rotation X=90 转正，靠点光打亮）
    s['entities'].append({
        'id': 'hero-helmet', 'shape': 'cube',
        'model': m.MODELS['damaged-helmet'],
        'position': [0.0, 2.4, 0.0], 'scale': [m.MODEL_SCALES['damaged-helmet'] * 1.8] * 3,
        'rotation': [90.0, -15.0, 0.0], 'spin': 0.0,
    })

    # 10. 点光源：冷暖对撞但不过曝——照亮柱廊和主体，不是让物体自发光
    s['lights'] = [
        m.new_light([-3.0, 3.2, 2.5], color=[0.15, 0.85, 1.0], radius=10.0, intensity=5.5),
        m.new_light([3.0, 3.0, 2.5], color=[1.0, 0.35, 0.15], radius=10.0, intensity=5.0),
        m.new_light([0.0, 3.0, -2.5], color=[0.85, 0.2, 1.0], radius=9.0, intensity=5.0),
        m.new_light([0.0, 4.5, 1.0], color=[1.0, 0.75, 0.3], radius=8.0, intensity=3.0),
    ]

    # 11. 萤火粒子：稀疏柔和（不是密集能量雨）
    call('apply_particle_preset', {'name': 'fireflies',
                                   'overrides': {'count': 45, 'size': 0.06, 'size_end': 0.03, 'position': [0.0, 4.0, 0.0]}})

    # 12. 运镜：全程在柱廊内圈，推进 + 侧移，主体始终是焦点
    s['camera'] = {
        'distance': 9.0, 'height': 2.6, 'target_y': 2.9, 'fov': 50.0,
        'orbit_speed': 0.0, 'yaw': -20.0,
        'path': [
            {'t': 0.0,  'yaw': -28, 'distance': 9.0, 'height': 3.0, 'target_y': 3.0, 'fov': 50, 'easing': 'cubic'},
            {'t': 0.5,  'yaw': -5,  'distance': 7.5, 'height': 2.4, 'target_y': 2.9, 'fov': 47, 'easing': 'cubic'},
            {'t': 1.0,  'yaw': 20,  'distance': 6.5, 'height': 2.2, 'target_y': 3.0, 'fov': 44, 'easing': 'cubic'},
        ],
    }

    # 13. 校验 + 存档
    problems = m.validate(s)
    if problems:
        raise RuntimeError(f'场景校验失败: {problems}')
    out = ROOT / 'scenes' / 'neon-sanctum.json'
    out.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding='utf-8')
    emissive = [e for e in s['entities'] if e.get('emissive', 0) > 0]
    print(f'生成 {out}: {len(s["entities"])} 实体, 发光实体 {len(emissive)} 个 '
          f'(总 emissive {sum(e["emissive"] for e in emissive):.1f}), {len(s["lights"])} 灯')


if __name__ == '__main__':
    build()
