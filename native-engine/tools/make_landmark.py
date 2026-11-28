#!/usr/bin/env python3
"""地标复刻：埃菲尔铁塔（1:10 缩放）+ 可迭代参数化生成。

真实数据（官网 / 百度百科）：
  总高 330m（含天线）、本体 312m、底边 125m 见方、四腿倾角 54°
  平台高 57m / 115m / 276m，顶平台 300.65m
  底部四个装饰性大拱 + 全塔 X 形抗风斜撑网格

用法：
  python3 tools/make_landmark.py v1
  python3 tools/make_landmark.py v2
生成 scenes/eiffel-v1.json / scenes/eiffel-v2.json。
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from camera_path import normalize_path  # noqa: E402
from scene_model import new_entity, validate  # noqa: E402

# 1:10 缩放：塔高 33 单位、底宽 12.5 单位
LEVELS = [0.0, 5.7, 11.5, 27.6, 30.1, 33.0]
HALF = [6.25, 3.00, 1.90, 0.45, 0.30, 0.06]  # 各标高处的塔身半宽（v4 诊断：一层收得太快）
IRON = [0.19, 0.15, 0.13]      # 逆光下的深棕剪影（v4 诊断：浅棕与浅蓝天空对比不足）
IRON_LIGHT = [0.30, 0.24, 0.20]
DARK = [0.08, 0.09, 0.12]
GOLD = [1.8, 1.15, 0.45]


def beam(eid: str, a: list[float], b: list[float], thickness: float,
         color: list[float] | None = None, emissive: float = 0.0) -> dict:
    """用 cube 做一根对齐 a→b 的梁。引擎 rotation 顺序为 Ry*Rx，高度轴为 Y。"""
    d = [b[i] - a[i] for i in range(3)]
    length = math.sqrt(sum(v * v for v in d))
    if length < 1e-4:
        raise ValueError(f"{eid}: 梁长度为零")
    unit = [v / length for v in d]
    rx = math.acos(max(-1.0, min(1.0, unit[1])))
    ry = math.atan2(unit[0], unit[2])
    return new_entity(
        eid, "cube",
        position=[(a[i] + b[i]) * 0.5 for i in range(3)],
        scale=[thickness, length, thickness],
        rotation=[math.degrees(rx), math.degrees(ry), 0.0],
        color=color or IRON, metallic=0.68, roughness=0.55, emissive=emissive,
    )


def corner(y: float, half: float, i: int) -> list[float]:
    """第 i 根主柱（0..3）在标高 y 的位置。"""
    signs = [(1, 1), (-1, 1), (-1, -1), (1, -1)]
    sx, sz = signs[i]
    return [sx * half, y, sz * half]


def base_scene() -> dict:
    return {
        "name": "eiffel-replica",
        "description": "AI 用自研引擎复刻埃菲尔铁塔：程序化几何 + 数据化运镜，1:10 缩放",
        "camera": {
            "distance": 48.0, "height": 13.0, "target_y": 14.0, "fov": 42.0,
            "yaw": -28.0, "path_duration": 6.0,
            "path": [
                {"t": 0.00, "yaw": -42.0, "distance": 56.0, "height": 9.0, "target_y": 13.0, "fov": 44.0, "easing": "cubic"},
                {"t": 0.35, "yaw": -14.0, "distance": 42.0, "height": 12.0, "target_y": 15.0, "fov": 42.0, "easing": "cubic"},
                {"t": 0.70, "yaw": 12.0, "distance": 34.0, "height": 15.0, "target_y": 17.0, "fov": 40.0, "easing": "cubic"},
                {"t": 1.00, "yaw": 28.0, "distance": 27.0, "height": 18.0, "target_y": 19.0, "fov": 38.0, "easing": "smooth"},
            ],
        },
        "light": {"direction": [-0.55, 0.55, 0.35], "color": [1.0, 0.78, 0.55],
                  "intensity": 4.5, "sun_disc": 2.5},
        "fog": {"color": [0.42, 0.46, 0.52], "density": 0.006, "height_falloff": 0.02,
                "scatter_g": 0.55, "inscatter": 0.8, "start": 8.0,
                "max_distance": 140.0, "steps": 16},
        "sky": {"procedural": True, "time_of_day": 17.8, "cycle_speed": 0.0,
                "cloud_cover": 0.32, "cloud_speed": 0.2, "star_intensity": 0.4, "turbidity": 1.2},
        "post": {"auto_exposure": False, "exposure": 1.15,
                 "bloom_threshold": 1.4, "bloom_intensity": 0.7,
                 "ssao_intensity": 1.2, "ssao_radius": 3.0,
                 "ambient_sky": [0.30, 0.36, 0.48], "ambient_ground": [0.10, 0.09, 0.08]},
        "lights": [],
        "entities": [],
        "particles": [],
    }


def build_v1() -> dict:
    """v1：只做可辨识的轮廓——四条腿、三层平台、塔顶。故意不做桁架。"""
    s = base_scene()
    s["name"] = "eiffel-v1-silhouette"
    e = s["entities"]
    e.append(new_entity("ground", "plane", size=90.0, position=[0.0, -0.15, 0.0],
                        color=[0.22, 0.22, 0.23], roughness=0.95))
    # 四腿（底 → 一层）
    for i in range(4):
        e.append(beam(f"leg0-{i}", corner(0.0, HALF[0], i), corner(LEVELS[1], HALF[1], i), 0.62))
    # 一层平台
    e.append(new_entity("deck1", "cube", position=[0.0, LEVELS[1], 0.0],
                        scale=[HALF[1] * 2, 0.45, HALF[1] * 2],
                        color=IRON_LIGHT, metallic=0.6, roughness=0.6))
    # 一层 → 二层
    for i in range(4):
        e.append(beam(f"leg1-{i}", corner(LEVELS[1], HALF[1], i), corner(LEVELS[2], HALF[2], i), 0.34))
    e.append(new_entity("deck2", "cube", position=[0.0, LEVELS[2], 0.0],
                        scale=[HALF[2] * 2, 0.38, HALF[2] * 2],
                        color=IRON_LIGHT, metallic=0.6, roughness=0.6))
    # 二层 → 三层（几乎垂直）
    for i in range(4):
        e.append(beam(f"leg2-{i}", corner(LEVELS[2], HALF[2], i), corner(LEVELS[3], HALF[3], i), 0.20))
    e.append(new_entity("deck3", "cube", position=[0.0, LEVELS[3], 0.0],
                        scale=[HALF[3] * 2, 0.30, HALF[3] * 2],
                        color=IRON_LIGHT, metallic=0.6, roughness=0.6))
    # 顶平台 + 天线
    e.append(new_entity("top", "cylinder", position=[0.0, LEVELS[4], 0.0],
                        radius=0.42, height=1.5, color=IRON_LIGHT, metallic=0.7, roughness=0.45))
    e.append(new_entity("antenna", "cone", position=[0.0, LEVELS[5] - 0.7, 0.0],
                        radius=0.16, height=2.0, color=[0.75, 0.72, 0.68], metallic=0.8, roughness=0.3))
    return s


def build_v2() -> dict:
    """v2：在 v1 轮廓上加 X 形桁架 + 底层四拱 + 分层收分，逼近真实镂空感。"""
    s = build_v1()
    s["name"] = "eiffel-v2-truss"
    e = s["entities"]
    # 底层"伪拱"：v4 诊断显示多段折线像乱线，简化为每面一根横梁形成门框
    arch_y = 4.2
    arch_h = HALF[0] + (HALF[1] - HALF[0]) * arch_y / LEVELS[1]
    for face in range(4):
        e.append(beam(f"arch-{face}", corner(arch_y, arch_h, face),
                      corner(arch_y, arch_h, (face + 1) % 4), 0.16, IRON_LIGHT))

    # X 形抗风斜撑：每一段塔身分若干层，四个面各一组交叉梁
    # 行数受引擎 96 实体上限约束：2/2/2 共 48 根交叉撑，保留 X 形特征又不超容量
    # 上部是近乎垂直的方尖塔，不需要交叉撑（v4 诊断：上段 X 撑让塔顶像散开的筷子）
    sections = [(LEVELS[0], LEVELS[1], HALF[0], HALF[1], 2),
                (LEVELS[1], LEVELS[2], HALF[1], HALF[2], 2)]
    for si, (y0, y1, h0, h1, rows) in enumerate(sections):
        for row in range(rows):
            a = y0 + (y1 - y0) * row / rows
            b = y0 + (y1 - y0) * (row + 1) / rows
            ha = h0 + (h1 - h0) * row / rows
            hb = h0 + (h1 - h0) * (row + 1) / rows
            for face in range(4):
                def pt(y: float, h: float, u: float, f: int) -> list[float]:
                    # u ∈ [-1,1] 沿该面的水平方向
                    if f == 0:  return [h, y, u * h]
                    if f == 1:  return [u * h, y, h]
                    if f == 2:  return [-h, y, u * h]
                    return [u * h, y, -h]
                thick = 0.10 if si < 2 else 0.07
                e.append(beam(f"x-{si}-{row}-{face}-a", pt(a, ha, -1, face), pt(b, hb, 1, face), thick, IRON_LIGHT))
                e.append(beam(f"x-{si}-{row}-{face}-b", pt(a, ha, 1, face), pt(b, hb, -1, face), thick, IRON_LIGHT))
    # 平台边缘横梁：强化三层平台的"盘"感
    for li in (1, 2, 3):
        h = HALF[li]
        y = LEVELS[li] + 0.35
        for a in range(4):
            p0 = corner(y, h, a)
            p1 = corner(y, h, (a + 1) % 4)
            e.append(beam(f"rail-{li}-{a}", p0, p1, 0.10, IRON_LIGHT, emissive=0.25))
    return s


def build_final() -> dict:
    """最终版：v4 诊断后的收尾——细腿、简拱、深棕剪影、完整取景。"""
    s = build_v2()
    s["name"] = "eiffel-landmark-final"
    s["description"] = "AI 复刻埃菲尔铁塔：v1轮廓→v2桁架→v3工具层调参→v4修引擎变换→v5收尾"
    s["camera"]["distance"] = 68.0
    s["camera"]["height"] = 6.0
    s["camera"]["target_y"] = 17.0
    s["camera"]["fov"] = 42.0
    s["camera"]["yaw"] = -40.0
    # 全程后撤：v5 视频抽帧发现推进到 52m 时塔顶被裁，最小距离保 56m
    s["camera"]["path"] = normalize_path([
        {"t": 0.00, "yaw": -42.0, "distance": 74.0, "height": 5.0, "target_y": 16.0, "fov": 44.0, "easing": "cubic"},
        {"t": 0.35, "yaw": -15.0, "distance": 66.0, "height": 6.5, "target_y": 16.0, "fov": 44.0, "easing": "cubic"},
        {"t": 0.70, "yaw": 10.0, "distance": 60.0, "height": 8.0, "target_y": 16.0, "fov": 42.0, "easing": "cubic"},
        {"t": 1.00, "yaw": 28.0, "distance": 56.0, "height": 9.0, "target_y": 16.0, "fov": 42.0, "easing": "smooth"},
    ])
    # 夜景剪影：桁架亮灯、轮廓清晰，细节藏进暗部——比白天灰模更接近铁塔的标志性画面
    s["sky"]["time_of_day"] = 19.2  # 蓝调时刻：天空深蓝但塔体仍可辨
    s["sky"]["cloud_cover"] = 0.16
    s["sky"]["star_intensity"] = 1.6
    s["light"]["direction"] = [0.4, 0.75, -0.3]
    s["light"]["color"] = [0.45, 0.60, 0.95]
    s["light"]["intensity"] = 1.6
    s["light"]["sun_disc"] = 0.0
    s["fog"]["color"] = [0.035, 0.05, 0.10]
    s["fog"]["density"] = 0.003
    s["fog"]["inscatter"] = 0.5
    s["post"]["exposure"] = 1.75
    s["post"]["bloom_intensity"] = 1.25
    s["post"]["bloom_threshold"] = 1.0
    s["post"]["ambient_sky"] = [0.08, 0.12, 0.24]
    s["post"]["ambient_ground"] = [0.03, 0.03, 0.06]
    s["post"]["ssr_intensity"] = 0.55
    s["lights"] = [
        {"position": [0.0, 5.7, 0.0], "color": [1.0, 0.70, 0.30], "radius": 16.0, "intensity": 8.0},
        {"position": [0.0, 11.5, 0.0], "color": [1.0, 0.72, 0.34], "radius": 12.0, "intensity": 6.0},
        {"position": [0.0, 27.6, 0.0], "color": [1.0, 0.80, 0.45], "radius": 9.0, "intensity": 5.0},
    ]
    # 栏杆与交叉撑点亮成金色线框：夜里铁塔的标志性亮灯效果
    for ent in s["entities"]:
        if ent["id"].startswith("rail-"):
            ent["emissive"] = 2.2
            ent["color"] = list(GOLD)
        elif ent["id"].startswith("x-"):
            ent["emissive"] = 0.9
    return s


def main() -> int:
    version = sys.argv[1] if len(sys.argv) > 1 else "v1"
    builders = {"v1": build_v1, "v2": build_v2, "final": build_final}
    if version not in builders:
        print(f"未知版本 {version}，可选 {list(builders)}", file=sys.stderr)
        return 1
    scene = builders[version]()
    problems = validate(scene)
    if problems:
        print(f"校验失败: {problems}", file=sys.stderr)
        return 1
    filename = "eiffel-landmark.json" if version == "final" else f"eiffel-{version}.json"
    path = ROOT / "scenes" / filename
    path.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"生成 {path}：{len(scene['entities'])} 实体 / "
          f"塔高 {LEVELS[-1] * 10:.0f}m（1:10 缩放）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
