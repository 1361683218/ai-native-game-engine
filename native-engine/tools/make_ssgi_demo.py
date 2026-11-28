"""生成 SSGI 演示场景：暗室 + 彩色发光墙 + 灰球，展示间接光反弹染色。

用法：python3 tools/make_ssgi_demo.py [--name ssgi-room] [--intensity 1.2]
输出：scenes/<name>.json
SSGI 开/关对比：把 --intensity 设 0 生成对照场景。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from scene_model import blank_scene, new_entity, new_light, validate  # noqa: E402


def build(name: str, intensity: float) -> dict:
    s = blank_scene(name, "studio")
    # 暗室：低环境光，只有彩色墙的间接光能照亮中央灰球
    s["light"] = {
        "direction": [0.2, 0.8, 0.3], "color": [1.0, 0.95, 0.85],
        "intensity": 1.2, "sun_disc": 0.8,
    }
    s["fog"] = {"color": [0.03, 0.035, 0.05], "density": 0.0,
                "height_falloff": 0.1, "inscatter": 0.0, "start": 10.0}
    s["post"].update({
        "auto_exposure": False, "exposure": 1.3,
        "bloom_threshold": 2.0, "bloom_intensity": 0.4,
        "sky_horizon": [0.02, 0.025, 0.04], "sky_zenith": [0.008, 0.01, 0.02],
        "ambient_sky": [0.01, 0.012, 0.02], "ambient_ground": [0.005, 0.005, 0.008],
        "ssgi_intensity": intensity,
        "ssgi_distance": 18.0, "ssgi_step": 0.4,
        "ssgi_thickness": 0.8, "ssgi_denoise": 2,
        "taa_enabled": True,
    })

    ground = s["entities"][0]
    ground["size"] = 12.0
    ground["position"] = [0.0, -0.5, 0.0]
    ground["color"] = [0.12, 0.12, 0.14]
    ground["metallic"] = 0.0
    ground["roughness"] = 0.8

    # 三面彩色墙：红 / 绿 / 蓝，作为间接光的彩色反弹源
    walls = [
        ("wall_red", [-4.5, 1.8, -2.0], [1.0, 0.12, 0.08]),
        ("wall_green", [4.5, 1.8, -2.0], [0.10, 0.9, 0.25]),
        ("wall_blue", [0.0, 1.8, -5.5], [0.12, 0.35, 1.0]),
    ]
    for wid, pos, color in walls:
        s["entities"].append(new_entity(
            wid, "cube", position=pos, scale=[2.6, 2.2, 0.2],
            color=color, emissive=1.5, roughness=0.9,
        ))

    # 中央中性灰球：本身不发光，只应被彩色间接光染色
    s["entities"].append(new_entity(
        "gray_orb", "sphere", position=[0.0, 1.1, 0.0],
        scale=[1.5, 1.5, 1.5], color=[0.5, 0.5, 0.5],
        metallic=0.0, roughness=0.85,
    ))
    # 后方灰柱：检验角落是否也被反弹照亮
    s["entities"].append(new_entity(
        "gray_pillar", "cylinder", position=[2.0, 1.4, 1.2],
        scale=[0.5, 1.6, 0.5], color=[0.45, 0.45, 0.45], roughness=0.9,
    ))

    s["lights"] = [new_light([0.0, 4.0, 3.0], [1.0, 0.9, 0.8], 5.0, 8.0)]
    s["camera"] = {
        "distance": 11.0, "height": 2.4, "target_y": 1.4,
        "fov": 46.0, "yaw": 0.0, "orbit_speed": 0.0,
    }
    s["description"] = f"SSGI 演示：暗室彩色墙的间接光反弹染色灰球（intensity={intensity}）"
    return s


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="ssgi-room")
    ap.add_argument("--intensity", type=float, default=1.2)
    args = ap.parse_args()
    scene = build(args.name, args.intensity)
    errs = validate(scene)
    if errs:
        print("校验失败:", errs[:5])
        return 1
    out = ROOT / "scenes" / f"{args.name}.json"
    out.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已生成 {out}：{len(scene['entities'])} 实体")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
