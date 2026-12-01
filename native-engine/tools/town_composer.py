#!/usr/bin/env python3
"""程序化场景编排器：用 Kenney CC0 Fantasy Town 模块生成风格化小镇 JSON。

核心是把"美术编排"编码成可复用规则：
- 房子拼装：墙片几何 x≈0.45（贴 0.45 平面）、y∈[0,1]、z∈[-0.5,0.5]，
  4 面墙按偏移 ±0.05*S 围合，屋顶放 y=1.0*S（2026-11-29 实测得出）
- 街道网格：格子布局 + 中心广场留空
- 灯光三件套：暖主光 + 冷补光 + 点光点缀
- 分层：前景树（大）+ 中景建筑 + 远景地标（风车）
- 运镜：关键帧 path 让画面有叙事感

用法：
  python3 tools/town_composer.py --seed 42 --houses 8 --out scenes/generated-town.json
"""
import argparse, json, math, random

M = 'assets/models/kenney-town/'

# 房子墙面变体：不同门窗组合让房屋有差异
WALL_VARIANTS = ['wall.glb', 'wall-window-shutters.glb', 'wall-window-glass.glb',
                 'wall-window-round.glb', 'wall-door.glb', 'wall-wood.glb']
ROOF_VARIANTS = ['roof.glb', 'roof-high.glb', 'roof-gable.glb']


class TownComposer:
    def __init__(self, seed=42):
        self.rng = random.Random(seed)
        self.entities = []
        self.n = 0

    def add_model(self, file, x, y, z, scale=1.0, ry=0.0):
        self.n += 1
        self.entities.append({
            'id': f'm{self.n:03d}_{file.replace(".glb", "")}',
            'shape': 'cube',
            'position': [round(x, 3), round(y, 3), round(z, 3)],
            'scale': [scale, scale, scale],
            'rotation': [0, round(ry, 1), 0],
            'model': M + file,
        })

    def house(self, cx, cz, scale=2.5, ry=0.0, style=None):
        """拼一栋完整房子：4 面墙 + 屋顶。几何偏移经实测校准。"""
        s = scale
        walls = style or [self.rng.choice(WALL_VARIANTS) for _ in range(4)]
        roof = self.rng.choice(ROOF_VARIANTS)
        # 墙片局部坐标：贴在 0.45 平面，绕 Y 旋转后偏移方向随 ry 变
        c, sn = math.cos(math.radians(ry)), math.sin(math.radians(ry))
        for dx, dz, wall_ry, wfile in [
            (0.05, 0, 0, walls[0]), (-0.05, 0, 180, walls[1]),
            (0, -0.05, 90, walls[2]), (0, 0.05, -90, walls[3]),
        ]:
            wx = cx + (dx * c - dz * sn) * s
            wz = cz + (dx * sn + dz * c) * s
            self.add_model(wfile, wx, 0, wz, s, ry + wall_ry)
        self.add_model(roof, cx, s, cz, s, ry)

    def tree(self, x, z, scale=1.5, ry=0):
        self.add_model('tree.glb', x, 1.7 * scale, z, scale, ry)

    def prop(self, file, x, z, scale=1.0, ry=0, y=1.0):
        self.add_model(file, x, y, z, scale, ry)


def compose(args):
    c = TownComposer(args.seed)
    rng = c.rng

    # 地面
    c.entities.append({'id': 'ground', 'shape': 'plane', 'size': 80,
                       'position': [0, -0.02, 0], 'color': [0.46, 0.52, 0.42], 'roughness': 0.95})

    # 中心广场：喷泉 + 灯笼 + 摊位
    c.prop('fountain-round.glb', 0, 0, 1.4, 0)
    for dx, dz in [(-2.2, 1.4), (2.2, 1.4), (-2.2, -1.4), (2.2, -1.4)]:
        c.prop('lantern.glb', dx, dz, 1.0, 0)
    c.prop('stall-red.glb', -3.5, 2.5, 0.9, 15)
    c.prop('stall.glb', 3.5, 2.5, 0.9, -20)

    # 房屋群：围绕广场的环带，留出入口方向
    slots = []
    ring_r = [7.0, 11.5]
    for r in ring_r:
        count = 8 if r < 10 else 12
        for i in range(count):
            a = 2 * math.pi * i / count + rng.uniform(-0.08, 0.08)
            # 留出入口（yaw≈90°方向）不放房
            if r < 10 and abs(math.sin(a) - 1) < 0.12:
                continue
            slots.append((r * math.cos(a), r * math.sin(a), -math.degrees(a) + 90))

    rng.shuffle(slots)
    for x, z, ry in slots[:args.houses]:
        scale = rng.uniform(2.0, 3.0)
        c.house(x, z, scale, ry)

    # 树阵：广场与房屋之间填充，近大远小
    for i in range(args.trees):
        a = 2 * math.pi * i / args.trees + rng.uniform(-0.15, 0.15)
        r = rng.uniform(8.0, 16.0)
        c.tree(r * math.cos(a), r * math.sin(a), rng.uniform(0.9, 1.4), rng.uniform(0, 360))

    # 远景地标：风车（放大成天际线锚点）
    c.prop('windmill.glb', -12, -13, 3.0, 72, y=3.0 * 1.55)

    # 散落道具
    for _ in range(4):
        a = rng.uniform(0, 2 * math.pi)
        r = rng.uniform(5, 12)
        c.prop(rng.choice(['rock-large.glb', 'rock-wide.glb', 'cart.glb']),
               r * math.cos(a), r * math.sin(a), rng.uniform(0.8, 1.2), rng.uniform(0, 360))

    # 灯光三件套
    lights = [
        {'position': [-5, 5, 4], 'radius': 18, 'color': [1.0, 0.78, 0.48], 'intensity': 3.2},
        {'position': [6, 4, -3], 'radius': 16, 'color': [0.52, 0.8, 1.0], 'intensity': 2.4},
        {'position': [0, 3, 6], 'radius': 12, 'color': [1.0, 0.88, 0.65], 'intensity': 1.8},
    ]

    scene = {
        'name': f'generated-town-s{args.seed}',
        'description': f'程序化编排小镇（seed={args.seed}, {args.houses}栋房）：'
                       'tools/town_composer.py 用 Kenney CC0 模块 + 实测墙片几何自动生成',
        'camera': {
            'distance': 19.0, 'height': 7.0, 'target_y': 2.0, 'fov': 48, 'orbit_speed': 0.0,
            'yaw': -28,
            'path': [
                {'t': 0.0, 'yaw': -30, 'distance': 20, 'height': 7.5, 'target_y': 2.0, 'fov': 50, 'easing': 'cubic'},
                {'t': 0.5, 'yaw': 15, 'distance': 17, 'height': 5.5, 'target_y': 1.8, 'fov': 46, 'easing': 'cubic'},
                {'t': 1.0, 'yaw': 60, 'distance': 19, 'height': 6.5, 'target_y': 2.2, 'fov': 48, 'easing': 'cubic'},
            ],
        },
        'light': {'direction': [-0.45, 0.82, 0.35], 'color': [1.0, 0.88, 0.7],
                  'intensity': 3.6, 'sun_disc': 2.0},
        'fog': {'color': [0.58, 0.72, 0.9], 'density': 0.005},
        'post': {
            'exposure': 1.2, 'bloom_intensity': 0.4, 'bloom_threshold': 1.05,
            'fog_density': 0.005, 'fog_color': [0.58, 0.72, 0.9],
            'fog_start': 14.0, 'fog_max_distance': 90.0,
            'ambient_sky': [0.3, 0.36, 0.46], 'ambient_ground': [0.13, 0.14, 0.16],
            'sky_horizon': [0.52, 0.7, 0.92], 'sky_zenith': [0.2, 0.42, 0.78],
            'ssr_intensity': 0.28, 'auto_exposure': False, 'dof_enabled': False,
        },
        'lights': lights,
        'entities': c.entities,
    }
    with open(args.out, 'w', encoding='utf-8') as f:
        json.dump(scene, f, ensure_ascii=False, indent=2)
    print(f'生成 {args.out}: {len(c.entities)} 实体 ({args.houses} 栋房 + {args.trees} 棵树 + 道具)')


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description='程序化生成 Kenney 风格化小镇场景')
    ap.add_argument('--seed', type=int, default=42, help='随机种子（可复现）')
    ap.add_argument('--houses', type=int, default=8, help='房屋数量')
    ap.add_argument('--trees', type=int, default=12, help='树木数量')
    ap.add_argument('--out', default='scenes/generated-town.json', help='输出场景路径')
    compose(ap.parse_args())
