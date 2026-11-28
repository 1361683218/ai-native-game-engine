"""native-engine 场景数据模型（Python 侧，供 AI 工具层操作）。

场景是纯 JSON 数据，Rust 引擎是解释器。这里定义 AI 能调用的字段与校验。
字段与 src/scene.rs 严格对齐。
"""
from __future__ import annotations

import copy
from typing import Any

from camera_path import (
    build_camera_path, camera_path_preset_names, validate_path,
)

# 引擎支持的形状（与 geometry.rs / scene.rs 对齐）
SHAPES = ("plane", "cube", "sphere", "cylinder", "cone", "torus")

# 场景级可设置参数：路径 → 默认值 / 类型说明
SCENE_FIELDS: dict[str, Any] = {
    "camera.distance": 13.0,
    "camera.height": 6.0,
    "camera.target_y": 2.0,
    "camera.fov": 50.0,
    "camera.orbit_speed": 0.0,
    "camera.yaw": 0.0,
    "camera.path_duration": 3.0,
    "camera.path_loop": False,
    "light.direction": [0.5, 0.85, 0.3],
    "light.color": [1.0, 0.93, 0.84],
    "light.intensity": 4.2,
    "light.sun_disc": 1.8,
    "fog.color": [0.68, 0.77, 0.84],
    "fog.density": 0.018,
    "fog.height_falloff": 0.08,
    "fog.scatter_g": 0.4,
    "fog.inscatter": 1.0,
    "fog.start": 1.0,
    "fog.max_distance": 60.0,
    "fog.steps": 16,
    "post.bloom_threshold": 0.7,
    "post.bloom_intensity": 0.9,
    "post.exposure": 1.0,
    "post.ao_intensity": 1.0,
    "post.ao_radius": 3.5,
    "post.ao_fade": 0.01,
    "post.taa_enabled": True,
    "post.auto_exposure": True,
    "post.exposure_key": 0.4,
    "post.exposure_min": 0.01,
    "post.exposure_max": 8.0,
    "post.exposure_speed_up": 3.0,
    "post.exposure_speed_down": 1.0,
    "post.ssr_intensity": 0.0,
    "post.ssr_max_roughness": 0.5,
    "post.ssr_step": 0.35,
    "post.ssr_thickness": 0.3,
    "post.ssr_max_distance": 30.0,
    "post.ssgi_intensity": 0.0,
    "post.ssgi_distance": 14.0,
    "post.ssgi_step": 0.35,
    "post.ssgi_thickness": 0.55,
    "post.ssgi_denoise": 2,
    "post.glass_ior": 1.45,
    "post.glass_dispersion": 0.06,
    "post.glass_blur": 3.0,
    "post.glass_thickness": 0.55,
    "post.dof_enabled": False,
    "post.dof_focus_distance": 12.0,
    "post.dof_aperture": 8.0,
    "post.dof_max_coc": 12.0,
    "post.sky_horizon": [0.72, 0.80, 0.86],
    "post.sky_zenith": [0.16, 0.34, 0.60],
    "post.ambient_sky": [0.45, 0.58, 0.72],
    "post.ambient_ground": [0.18, 0.15, 0.12],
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

MAX_ENTITIES = 96  # 场景实体上限（uniform buffer 512 slot = 256 实体；96 留足大场景余量）
MAX_POINT_LIGHTS = 4  # 延迟光照 shader 的点光源数组长度

# 内置 glTF 模型资产（AI 用名字选，不用记路径）
MODELS: dict[str, str] = {
    "damaged-helmet": "assets/models/DamagedHelmet/DamagedHelmet.gltf",
    "scifi-helmet": "assets/models/SciFiHelmet/SciFiHelmet.gltf",
    "corset": "assets/models/Corset/Corset.gltf",
    "water-bottle": "assets/models/WaterBottle/WaterBottle.gltf",
    "boombox": "assets/models/BoomBox/BoomBox.gltf",
    "avocado": "assets/models/Avocado/Avocado.gltf",
    "fort-module": "assets/models/FortModule/FortModule.gltf",  # 22 个建筑模块（45 primitive）
}

# 模型坐标补偿预设（glTF 常为 Z-up / 面朝 +Y，需要转正）
MODEL_ROTATIONS: dict[str, list[float]] = {
    "damaged-helmet": [90.0, 0.0, 0.0],
    # 旧解析器误读场景首个 Camera 节点的变换当模型变换；新解析器遍历真实 mesh 节点后无需补偿
    "scifi-helmet": [0.0, 0.0, 0.0],
    "corset": [0.0, 0.0, 0.0],
    "water-bottle": [0.0, 0.0, 0.0],
    "boombox": [0.0, 0.0, 0.0],
    "avocado": [0.0, 0.0, 0.0],
    "fort-module": [0.0, 0.0, 0.0],
}

# 原始 glTF 单位差异极大（Corset 高 0.058，SciFiHelmet 高 2.9），
# AI 用名字加模型时自动套这个缩放，落到场景里约 0.8~2 个世界单位。
MODEL_SCALES: dict[str, float] = {
    "damaged-helmet": 1.2,
    "scifi-helmet": 0.7,
    "corset": 24.0,
    "water-bottle": 5.8,
    "boombox": 60.0,
    "avocado": 13.0,
    "fort-module": 1.0,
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
        "glass": 0.0,
        "rotation": [0.0, 0.0, 0.0],
    }
    if shape == "plane":
        e["size"] = 10.0
    if shape == "sphere":
        e["radius"] = 0.8
    if shape in ("cylinder", "cone"):
        e["radius"] = 1.0
        e["height"] = 2.0
    if shape == "torus":
        e["radius"] = 1.0  # 主轴半径（引擎用 unit torus × scale）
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


def apply_patch(scene: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """在场景副本上应用一个批量 patch，返回新场景（不改原场景）。

    patch 支持的键（全部可选）：
      set: {字段路径: 值}           批量设置场景字段
      add_entities: [实体 dict]     批量加实体（支持 model 字段 → glTF 模型）
      add_lights: [光源 dict]       批量加点光源
      remove_ids: [id]              按 id 删除实体
      camera_recipe: 名字           套用相机配方（在 set 之前应用，set 可覆盖）
      camera_path_preset: 名字       套用运镜预设（arc_reveal/dolly_in/crane_up/...）
      camera_path: [...]            直接给出关键帧数组（优先于预设）
      camera_path_overrides: {}     对预设整轨平移通道或改 duration/loop

    原子性：任何一步抛 ValueError 都丢弃整个副本，调用方拿不到半成品。
    """
    import copy
    out = copy.deepcopy(scene)
    errors: list[str] = []

    # 相机配方优先，随后 set 可覆盖
    recipe = patch.get("camera_recipe")
    if recipe:
        for key, value in CAMERA_RECIPES_LOCAL.get(recipe, {}).items():
            try:
                set_field(out, key, value)
            except ValueError as exc:
                errors.append(str(exc))

    # 运镜：预设 → 关键帧数组（后者显式给出时覆盖预设）
    preset_name = patch.get("camera_path_preset")
    if preset_name:
        try:
            built = build_camera_path(preset_name, patch.get("camera_path_overrides"))
            out.setdefault("camera", {}).update(built)
        except ValueError as exc:
            errors.append(str(exc))
    if patch.get("camera_path") is not None:
        path_errors = validate_path(patch["camera_path"])
        if path_errors:
            errors.extend(path_errors)
        else:
            from camera_path import normalize_path
            out.setdefault("camera", {})["path"] = normalize_path(patch["camera_path"])
    for key, value in (patch.get("set") or {}).items():
        try:
            set_field(out, key, value)
        except ValueError as exc:
            errors.append(str(exc))

    for spec in patch.get("add_entities") or []:
        if not isinstance(spec, dict) or not spec.get("id"):
            errors.append("add_entities 每项必须有 id"); continue
        model = spec.get("model")
        shape = spec.get("shape", "cube")
        kwargs = {k: v for k, v in spec.items() if k not in ("id", "shape", "model")}
        if model:
            kwargs["model"] = MODELS.get(model, model)
            kwargs.setdefault("rotation", MODEL_ROTATIONS.get(model, [0.0, 0.0, 0.0]))
            scale = MODEL_SCALES.get(model)
            if scale is not None:
                kwargs.setdefault("scale", [scale, scale, scale])
        try:
            ent = new_entity(spec["id"], shape, **kwargs)
        except ValueError as exc:
            errors.append(str(exc)); continue
        if any(e["id"] == ent["id"] for e in out["entities"]):
            errors.append(f"实体 id 重复: {ent['id']}"); continue
        out["entities"].append(ent)
        if len(out["entities"]) > MAX_ENTITIES:
            errors.append(f"实体数超过上限 {MAX_ENTITIES}")

    for spec in patch.get("add_lights") or []:
        try:
            light = new_light(
                spec.get("position", [0.0, 0.0, 0.0]), spec.get("color"),
                spec.get("radius", 8.0), spec.get("intensity", 8.0),
            )
        except ValueError as exc:
            errors.append(str(exc)); continue
        out.setdefault("lights", []).append(light)
        if len(out["lights"]) > MAX_POINT_LIGHTS:
            errors.append(f"点光源数超过上限 {MAX_POINT_LIGHTS}")

    for eid in patch.get("remove_ids") or []:
        out["entities"] = [e for e in out["entities"] if e["id"] != eid]

    if errors:
        raise ValueError("; ".join(errors))
    return out


# 与 mcp_server.CAMERA_RECIPES 保持同步（scene_model 不依赖 server 模块）
CAMERA_RECIPES_LOCAL: dict[str, dict[str, float]] = {
    "model_closeup": {"camera.distance": 4.5, "camera.height": 1.2, "camera.target_y": 1.0},
    "wide_scene": {"camera.distance": 13.0, "camera.height": 6.0, "camera.target_y": 2.0},
    "low_angle": {"camera.distance": 8.0, "camera.height": 0.8, "camera.target_y": 1.5},
}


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
        for num_key in ("metallic", "roughness", "emissive", "spin", "glass", "size", "radius", "height"):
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
    if cam.get("path"):
        problems.extend(validate_path(cam["path"]))
    if scene.get("post", {}).get("exposure", 1.0) <= 0:
        problems.append("post.exposure 必须 > 0")
    return problems


# ---------- 完整场景模板 ----------
# 与 preset（只有光/雾/post）不同：模板包含完整实体、相机、光源，AI 一键得到可渲染的成品场景

def template_names() -> list[str]:
    return list(SCENE_TEMPLATES)


def build_template(name: str) -> dict[str, Any]:
    """构造一个完整场景模板（每次返回新对象，避免共享可变状态）。"""
    if name not in SCENE_TEMPLATES:
        raise ValueError(f"未知模板 {name}，可选 {list(SCENE_TEMPLATES)}")
    return copy.deepcopy(SCENE_TEMPLATES[name]())


def _template_shrine() -> dict[str, Any]:
    s = blank_scene("shrine", "mist-mountain")
    s["description"] = "水晶神殿：双柱+祭坛+双发光水晶+点光源，延迟渲染展示场景"
    s["camera"] = {"distance": 13.0, "height": 5.0, "target_y": 1.5, "fov": 50.0, "orbit_speed": 0.0}
    s["entities"].extend([
        new_entity("altar", "cube", position=[0, 0.0, 0], scale=[3.0, 0.5, 1.8],
                   color=[0.55, 0.57, 0.60], roughness=0.7),
        new_entity("pillar_l", "cube", position=[-3, 1.5, -1], scale=[0.8, 4, 0.8],
                   color=[0.68, 0.70, 0.73], roughness=0.7),
        new_entity("pillar_r", "cube", position=[3, 1.5, -1], scale=[0.8, 4, 0.8],
                   color=[0.68, 0.70, 0.73], roughness=0.7),
        new_entity("crystal_cyan", "sphere", position=[-1.2, 1.4, 0], radius=0.55,
                   color=[0.3, 0.9, 1.0], emissive=12.0, roughness=0.15),
        new_entity("crystal_amber", "sphere", position=[1.2, 1.4, 0], radius=0.55,
                   color=[1.0, 0.6, 0.2], emissive=12.0, roughness=0.15),
    ])
    s["lights"] = [
        new_light([-1.2, 1.8, 0], [0.3, 0.9, 1.0], 7.0, 10.0),
        new_light([1.2, 1.8, 0], [1.0, 0.6, 0.2], 7.0, 10.0),
    ]
    return s


def _template_showcase() -> dict[str, Any]:
    s = blank_scene("showcase", "studio")
    s["description"] = "模型展台：DamagedHelmet 正面特写 + 柔和补光"
    s["camera"] = {"distance": 4.5, "height": 1.2, "target_y": 1.0, "fov": 50.0, "orbit_speed": 0.0}
    s["entities"].append(
        new_entity("helmet", "cube", model=MODELS["damaged-helmet"],
                   position=[0, 1, 0], scale=[1.2, 1.2, 1.2],
                   rotation=MODEL_ROTATIONS["damaged-helmet"])
    )
    s["lights"] = [new_light([-2, 3, 2], [0.8, 0.9, 1.0], 8.0, 4.0)]
    return s


def _template_void_garden() -> dict[str, Any]:
    s = blank_scene("void-garden", "night")
    s["description"] = "虚空花园：悬浮发光球 + 冷暖对比点光源"
    s["camera"] = {"distance": 10.0, "height": 3.0, "target_y": 2.0, "fov": 55.0, "orbit_speed": 0.15}
    for i, (x, y, col) in enumerate([
        (-2.5, 1.8, [0.3, 0.9, 1.0]), (0, 2.6, [0.9, 0.4, 0.8]), (2.5, 1.6, [1.0, 0.75, 0.3]),
    ]):
        s["entities"].append(new_entity(f"orb{i}", "sphere", position=[x, y, 0], radius=0.7,
                                        color=col, emissive=10.0, roughness=0.2))
        s["lights"].append(new_light([x, y + 0.5, 0], col, 6.0, 8.0))
    return s


def _template_asset_gallery() -> dict[str, Any]:
    s = blank_scene("asset-gallery", "studio")
    s["description"] = "资产陈列馆：5 个 CC0 glTF PBR 模型一字排开，逐个展台 + 冷暖补光"
    s["camera"] = {"distance": 11.5, "height": 2.4, "target_y": 1.25, "fov": 45.0,
                   "yaw": 0.0, "orbit_speed": 0.0}
    s["post"].update({
        "dof_enabled": False, "auto_exposure": True, "bloom_intensity": 0.5,
        "sky_horizon": [0.24, 0.27, 0.34], "sky_zenith": [0.06, 0.08, 0.14],
        "ambient_sky": [0.34, 0.38, 0.46], "ambient_ground": [0.10, 0.10, 0.12],
    })
    s["entities"] = [e for e in s["entities"] if e["id"] == "ground"]
    s["entities"][0]["color"] = [0.14, 0.15, 0.18]
    lineup = ["damaged-helmet", "scifi-helmet", "corset", "water-bottle", "boombox"]
    for i, key in enumerate(lineup):
        x = (i - 2) * 3.0
        s["entities"].append(new_entity(
            f"pedestal_{i}", "cylinder", position=[x, 0.25, 0], scale=[0.9, 0.45, 0.9],
            color=[0.20, 0.22, 0.26], metallic=0.25, roughness=0.45,
        ))
        sc = MODEL_SCALES[key]
        s["entities"].append(new_entity(
            key, "cube", model=MODELS[key], position=[x, 1.05, 0],
            scale=[sc, sc, sc], rotation=MODEL_ROTATIONS[key], spin=0.0,
        ))
    s["lights"] = [
        new_light([-4, 3.2, 3], [0.65, 0.82, 1.0], 10.0, 5.0),
        new_light([4, 3.2, 3], [1.0, 0.72, 0.42], 10.0, 5.0),
    ]
    return s


SCENE_TEMPLATES = {
    "shrine": _template_shrine,
    "showcase": _template_showcase,
    "void-garden": _template_void_garden,
    "asset-gallery": _template_asset_gallery,
}


# ---------- 体积雾语义预设（AI 操控性核心）----------
# AI 不用推 density/falloff/g 这些裸参数，一句 apply_fog_preset("god_rays") 得成品效果
FOG_PRESETS: dict[str, dict[str, Any]] = {
    "none": {
        "fog.density": 0.0, "fog.height_falloff": 0.08, "fog.color": [0.68, 0.77, 0.84],
        "fog.scatter_g": 0.0, "fog.inscatter": 0.0, "fog.start": 0.0,
        "fog.max_distance": 60.0, "fog.steps": 16,
    },
    "morning_mist": {
        "fog.density": 0.035, "fog.height_falloff": 0.18, "fog.color": [0.72, 0.80, 0.88],
        "fog.scatter_g": 0.35, "fog.inscatter": 1.2, "fog.start": 2.0,
        "fog.max_distance": 50.0, "fog.steps": 16,
    },
    "god_rays": {
        "fog.density": 0.022, "fog.height_falloff": 0.12, "fog.color": [0.85, 0.82, 0.70],
        "fog.scatter_g": 0.75, "fog.inscatter": 1.5, "fog.start": 3.0,
        "fog.max_distance": 70.0, "fog.steps": 24,
    },
    "night_fog": {
        "fog.density": 0.055, "fog.height_falloff": 0.30, "fog.color": [0.16, 0.20, 0.30],
        "fog.scatter_g": 0.2, "fog.inscatter": 0.4, "fog.start": 0.0,
        "fog.max_distance": 40.0, "fog.steps": 16,
    },
    "deep_forest": {
        "fog.density": 0.035, "fog.height_falloff": 0.08, "fog.color": [0.32, 0.42, 0.36],
        "fog.scatter_g": 0.55, "fog.inscatter": 1.2, "fog.start": 2.0,
        "fog.max_distance": 45.0, "fog.steps": 20,
    },
}


def fog_preset_names() -> list[str]:
    return list(FOG_PRESETS)


def fog_preset_fields(name: str) -> dict[str, Any]:
    """返回预设的字段 patch（可直接喂给 apply_patch / patch_scene）。"""
    if name not in FOG_PRESETS:
        raise ValueError(f"未知雾预设 {name}，可选 {list(FOG_PRESETS)}")
    return copy.deepcopy(FOG_PRESETS[name])
