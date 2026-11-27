"""native-engine 场景数据模型（Python 侧，供 AI 工具层操作）。

场景是纯 JSON 数据，Rust 引擎是解释器。这里定义 AI 能调用的字段与校验。
字段与 src/scene.rs 严格对齐。
"""
from __future__ import annotations

from typing import Any

# 引擎支持的形状（与 geometry.rs / scene.rs 对齐）
SHAPES = ("plane", "cube", "sphere")

# 场景级可设置参数：路径 → 默认值 / 类型说明
SCENE_FIELDS: dict[str, Any] = {
    "camera.distance": 13.0,
    "camera.height": 6.0,
    "camera.target_y": 2.0,
    "camera.fov": 50.0,
    "camera.orbit_speed": 0.0,
    "light.direction": [0.5, 0.85, 0.3],
    "light.color": [1.0, 0.93, 0.84],
    "light.intensity": 4.2,
    "light.sun_disc": 1.8,
    "fog.color": [0.68, 0.77, 0.84],
    "fog.density": 0.018,
    "post.bloom_threshold": 0.7,
    "post.bloom_intensity": 0.9,
    "post.exposure": 1.0,
    "post.ao_intensity": 1.0,
    "post.ao_radius": 3.5,
    "post.ao_fade": 0.01,
}

# 预设：AI 用名字选视觉基调，不用记参数
PRESETS: dict[str, dict[str, Any]] = {
    "mist-mountain": {
        "light": {"direction": [0.5, 0.85, 0.3], "color": [1.0, 0.93, 0.84], "intensity": 4.2, "sun_disc": 1.8},
        "fog": {"color": [0.68, 0.77, 0.84], "density": 0.018},
        "post": {"bloom_threshold": 0.7, "bloom_intensity": 0.9, "exposure": 1.0},
    },
    "sunset": {
        "light": {"direction": [-0.7, 0.35, 0.2], "color": [1.0, 0.62, 0.38], "intensity": 5.0, "sun_disc": 3.0},
        "fog": {"color": [0.92, 0.68, 0.55], "density": 0.028},
        "post": {"bloom_threshold": 0.6, "bloom_intensity": 1.4, "exposure": 1.1},
    },
    "night": {
        "light": {"direction": [0.2, 0.9, -0.4], "color": [0.45, 0.6, 0.95], "intensity": 2.0, "sun_disc": 0.3},
        "fog": {"color": [0.10, 0.14, 0.25], "density": 0.035},
        "post": {"bloom_threshold": 0.4, "bloom_intensity": 2.0, "exposure": 1.3},
    },
    "studio": {
        "light": {"direction": [0.4, 0.9, 0.5], "color": [1.0, 1.0, 1.0], "intensity": 5.5, "sun_disc": 0.0},
        "fog": {"color": [0.5, 0.5, 0.5], "density": 0.0},
        "post": {"bloom_threshold": 1.0, "bloom_intensity": 0.3, "exposure": 1.0},
    },
}

MAX_ENTITIES = 8  # uniform buffer 容量：8 实体 × 2 slot
MAX_POINT_LIGHTS = 4  # 延迟光照 shader 的点光源数组长度

# 内置 glTF 模型资产（AI 用名字选，不用记路径）
MODELS: dict[str, str] = {
    "damaged-helmet": "assets/models/DamagedHelmet/DamagedHelmet.gltf",
}

# 模型坐标补偿预设（glTF 常为 Z-up / 面朝 +Y，需要转正）
MODEL_ROTATIONS: dict[str, list[float]] = {
    "damaged-helmet": [90.0, 0.0, 0.0],
}


def blank_scene(name: str = "untitled", preset: str = "mist-mountain") -> dict[str, Any]:
    """创建一个基础场景：默认含地面。"""
    if preset not in PRESETS:
        preset = "mist-mountain"
    p = PRESETS[preset]
    return {
        "name": name,
        "description": f"AI 通过 MCP 工具搭建，氛围预设 {preset}",
        "camera": {"distance": 13.0, "height": 6.0, "target_y": 2.0, "fov": 50.0, "orbit_speed": 0.0},
        "light": dict(p["light"]),
        "fog": dict(p["fog"]),
        "post": dict(p["post"]),
        "lights": [],  # 点光源数组（延迟渲染），最多 4 个
        "entities": [{
            "id": "ground", "shape": "plane", "size": 30.0,
            "position": [0.0, -0.5, 0.0], "color": [0.22, 0.34, 0.28],
            "metallic": 0.0, "roughness": 0.92, "emissive": 0.0, "spin": 0.0,
        }],
    }


def new_entity(entity_id: str, shape: str = "cube", **kwargs: Any) -> dict[str, Any]:
    """构造一个实体，缺省值对齐 Rust scene.rs。"""
    if shape not in SHAPES:
        raise ValueError(f"未知形状 {shape}，可选 {list(SHAPES)}")
    e: dict[str, Any] = {
        "id": entity_id,
        "shape": shape,
        "position": [0.0, 0.0, 0.0],
        "scale": [1.0, 1.0, 1.0],
        "color": [0.8, 0.8, 0.8],
        "metallic": 0.0,
        "roughness": 0.5,
        "emissive": 0.0,
        "spin": 0.0,
        "rotation": [0.0, 0.0, 0.0],
    }
    if shape == "plane":
        e["size"] = 10.0
    if shape == "sphere":
        e["radius"] = 0.8
    e.update(kwargs)
    return e


def new_light(position: list[float], color: list[float] | None = None,
              radius: float = 8.0, intensity: float = 8.0) -> dict[str, Any]:
    """构造点光源（延迟渲染：加光源不增加几何 pass 成本）。"""
    if len(position) != 3:
        raise ValueError("position 必须是三元数组")
    if radius <= 0:
        raise ValueError("radius 必须 > 0")
    return {
        "position": [float(v) for v in position],
        "radius": float(radius),
        "color": [float(v) for v in (color or [1.0, 1.0, 1.0])],
        "intensity": float(intensity),
    }


def set_field(scene: dict[str, Any], key: str, value: Any) -> None:
    """按 'camera.distance' 这类路径设置场景字段。"""
    if key not in SCENE_FIELDS:
        raise ValueError(f"未知场景字段 {key}，可选 {list(SCENE_FIELDS)}")
    group, field = key.split(".", 1)
    scene.setdefault(group, {})[field] = value


def validate(scene: dict[str, Any]) -> list[str]:
    """校验场景能否被引引擎正确渲染。返回问题列表，空 = 通过。"""
    problems: list[str] = []
    entities = scene.get("entities", [])
    if not isinstance(entities, list):
        return ["entities 必须是数组"]
    if len(entities) > MAX_ENTITIES:
        problems.append(f"实体数 {len(entities)} 超过上限 {MAX_ENTITIES}（uniform buffer 容量）")
    lights = scene.get("lights", [])
    if not isinstance(lights, list):
        problems.append("lights 必须是数组")
    elif len(lights) > MAX_POINT_LIGHTS:
        problems.append(f"点光源数 {len(lights)} 超过上限 {MAX_POINT_LIGHTS}")
    ids: set[str] = set()
    for i, e in enumerate(entities):
        if not isinstance(e, dict):
            problems.append(f"实体[{i}] 不是对象")
            continue
        eid = e.get("id", f"#{i}")
        if eid in ids:
            problems.append(f"重复实体 id: {eid}")
        ids.add(eid)
        shape = e.get("shape", "cube")
        if shape not in SHAPES:
            problems.append(f"实体 {eid} 形状 {shape} 不支持，可选 {list(SHAPES)}")
        for vec_key in ("position", "scale", "color", "rotation"):
            if vec_key in e and (not isinstance(e[vec_key], list) or len(e[vec_key]) != 3):
                problems.append(f"实体 {eid} 的 {vec_key} 必须是三元数组")
        for num_key in ("metallic", "roughness", "emissive", "spin", "size", "radius"):
            if num_key in e and not isinstance(e[num_key], (int, float)):
                problems.append(f"实体 {eid} 的 {num_key} 必须是数字")
        if 0.0 <= e.get("metallic", 0.0) <= 1.0:
            pass
        else:
            problems.append(f"实体 {eid} 的 metallic 应在 [0,1]")
    cam = scene.get("camera", {})
    if cam.get("fov", 50) <= 0 or cam.get("fov", 50) >= 180:
        problems.append("camera.fov 应在 (0, 180)")
    if cam.get("distance", 13) <= 0:
        problems.append("camera.distance 必须 > 0")
    if scene.get("post", {}).get("exposure", 1.0) <= 0:
        problems.append("post.exposure 必须 > 0")
    return problems
