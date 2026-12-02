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
    "camera.motion_blur_dt": 0.0417,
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
    "post.fxaa_enabled": False,
    "post.tone_mapper": "aces",
    "post.agx_look": "default",
    "post.contact_shadow_enabled": False,
    "post.contact_shadow_length": 0.5,
    "post.contact_shadow_steps": 12,
    "post.contact_shadow_strength": 0.8,
    "post.lut_file": None,
    "post.lut_intensity": 1.0,
    "post.hzb_debug": False,
    "post.rt_shadow_debug": False,      # v4.0 硬件 RT 阴影（需 GPU 支持 ray query；默认关，零开销）
    "post.frustum_culling": True,
    "post.gpu_driven": True,
    "post.gpu_skinning": True,
    "post.merge_submeshes": True,
    "post.occlusion_culling": True,
    "post.soft_shadow": False,
    "post.csm_enabled": False,
    "post.color_slope": [1.0, 1.0, 1.0],
    "post.color_offset": [0.0, 0.0, 0.0],
    "post.color_power": [1.0, 1.0, 1.0],
    "post.color_saturation": 1.0,
    "post.color_contrast": 1.0,
    "post.color_temperature": 0.0,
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
    "post.particle_intensity": 1.0,
    "post.pass_order": [],
    "entity.pattern": "none",
    "entity.pattern_scale": 1.0,
    "entity.material": "none",
    "entity.animation": "",
    "entity.animation_blend_to": "",
    "entity.animation_blend": 0.0,
    "entity.recipe": "none",
    "entity.recipe_hue1": 0.0,
    "entity.recipe_hue2": 180.0,
    "post.motion_blur_enabled": False,
    "post.motion_blur_intensity": 0.55,
    "post.motion_blur_samples": 12,
    "sky.procedural": False,
    "sky.time_of_day": 12.0,
    "sky.cycle_speed": 0.0,
    "sky.cloud_cover": 0.35,
    "sky.cloud_speed": 0.4,
    "sky.star_intensity": 1.0,
    "sky.turbidity": 1.0,
}

# 字段元数据：只有"合法值/范围"这类约束才需要显式登记——
# SCENE_FIELDS 只存当前默认值，AI 看不到 tone_mapper 还能填 agx。
# 求解逻辑在 src/scene.rs 的 match/f32_val，这里保持同步（test_scene_model 校验）。
FIELD_META: dict[str, dict[str, Any]] = {
    "post.tone_mapper": {
        "type": "enum", "allowed": ["aces", "agx", "AgX", "agx2"],
        "note": "aces=电影色调映射（默认）；agx=UE5 AgX 宽动态；AgX/agx2 是 agx 别名",
        "source": "src/scene.rs: tone_mapper match",
    },
    "post.agx_look": {
        "type": "enum", "allowed": ["default", "golden", "punchy"],
        "note": "仅 tone_mapper=agx 时生效；punchy 是高对比电影感",
        "source": "src/scene.rs: agx_look match",
    },
    "post.ssgi_denoise": {
        "type": "int", "min": 0, "max": 4,
        "note": "À-Trous 降噪迭代次数；0=不降噪（有噪点）、2=默认、4=更平滑但更糊",
    },
    "fog.steps": {
        "type": "int", "min": 4, "max": 64,
        "note": "体积雾步进数，越高越平滑越慢",
    },
    "sky.time_of_day": {
        "type": "float", "min": 0.0, "max": 24.0,
        "note": "仅 sky.procedural=true 时生效；12=正午、18=日落、22=夜晚",
    },
    "camera.fov": {
        "type": "float", "min": 10.0, "max": 120.0,
        "note": "垂直视角（度）；越小越长焦",
    },
    "post.csm_enabled": {
        "type": "bool",
        "note": "两级 CSM 阴影（texture_2d_array）；开启后近景阴影更锐利，默认关闭保基线",
    },
    "post.soft_shadow": {
        "type": "bool",
        "note": "PCSS 软阴影（自适应半影）；与 csm_enabled 可独立开启",
    },
    "post.lut_file": {
        "type": "path",
        "note": "3D LUT 路径（.cube）；先用 generate_lut 生成，再填这里",
    },
    "entity.pattern": {
        "type": "enum", "allowed": ["none", "checker", "stripe", "noise"],
        "note": "程序化材质图案（不用外部贴图）。checker=棋盘、stripe=条纹、noise=噪点；"
                "用 add_entity(..., pattern=\"checker\", pattern_scale=2) 设置。图案按世界坐标生成，"
                "pattern_scale 是世界坐标下的重复密度（越大格子越密）。",
    },
    "entity.pattern_scale": {
        "type": "float", "min": 0.01,
        "note": "程序化图案的世界坐标重复密度；配合 entity.pattern 使用",
    },
    "entity.animation_blend": {
        "type": "float", "min": 0.0, "max": 1.0,
        "note": "动画混合树权重（v6.2）：0=完全用 animation，1=完全用 animation_blend_to。"
                '配合 add_entity(..., animation="Walk", animation_blend_to="Run") 使用；'
                "可在 _update 里逐帧写 hero.animation_blend = speed/10 实现速度驱动混合。",
    },
    "entity.animation_blend_to": {
        "type": "string",
        "note": '第二动画名（v6.2），如 "Run"。需与 animation 配合；两段各自按自身时长循环。',
    },
    "entity.animation": {
        "type": "string", "note": 'glTF 模型里的动画名，如 "Walk" / "Run" / "Survey"（Fox 模型有三段）',
    },
    "entity.recipe": {
        "type": "enum", "allowed": ["none", "noise", "stripe", "gradient", "cells"],
        "note": '参数化材质配方（v6.3）：AI 用图案+双色相描述材质，不必用预设。'
                'recipe_hue1/hue2 是色相角度(0-330, 每30度一档)，pattern_scale 是频率。'
                '与 material/pattern 互斥，recipe 优先。默认 gpu_driven 路径生效。',
    },
    "entity.recipe_hue1": {
        "type": "float", "min": 0.0, "max": 360.0,
        "note": "配方主色相角度（度），如 200=蓝、120=绿、0=红；每30度量化一档",
    },
    "entity.recipe_hue2": {
        "type": "float", "min": 0.0, "max": 360.0,
        "note": "配方次色相角度（度），图案的另一极；默认 180=青",
    },
    "entity.material": {
        "type": "enum", "allowed": ["none", "marble", "brick", "wood", "terrazzo"],
        "note": "语义材质预设（v5.6）：一个名字出完整材质——颜色+纹理+粗糙度都配好，"
                "AI 不用猜 pattern/颜色参数。用 add_entity(..., material=\"marble\") 设置。"
                "marble=白底灰纹大理石、brick=错缝红砖、wood=木纹、terrazzo=水磨石。"
                "与 pattern 互斥，material 优先。",
    },
    "post.pass_order": {
        "type": "array",
        "allowed": ["ssr", "ssgi", "glass", "fog", "motion_blur", "dof"],
        "note": ("后处理链顺序（SRP 缩小版）。空=默认 ssr→ssgi→glass→fog→motion_blur→dof；"
                 "填数组则按此顺序执行，没列出的 pass 不跑。重排/删项都真生效，"
                 "前置条件不满足的 pass（如 ssr_intensity=0）自动跳过。"
                 "TAA 是链尾历史累积阶段，不在此列表——用 post.taa_enabled 控制。"
                 "例：['fog','ssr'] 让雾在反射之前。"),
    },
}


def field_info(key: str) -> dict[str, Any]:
    """查单个字段的元数据：类型、合法值/范围、默认值、说明。未知字段返回建议。"""
    if key not in SCENE_FIELDS:
        import difflib
        near = difflib.get_close_matches(key, list(SCENE_FIELDS), n=3, cutoff=0.4)
        return {"ok": False, "error": f"未知字段 {key}",
                "suggest": near, "next": "调 list_capabilities() 看 scene_fields 全部字段" if not near
                else f"是不是想用 {near[0]}？"}
    default = SCENE_FIELDS[key]
    meta = FIELD_META.get(key, {})
    kind = meta.get("type")
    if not kind:
        kind = ("bool" if isinstance(default, bool) else "int" if isinstance(default, int)
                else "float" if isinstance(default, float) else "string" if isinstance(default, str)
                else "null" if default is None else "array" if isinstance(default, list) else "object")
    out = {"ok": True, "field": key, "type": kind, "default": default}
    if "allowed" in meta:
        out["allowed"] = meta["allowed"]
    if "min" in meta:
        out["min"] = meta["min"]
    if "max" in meta:
        out["max"] = meta["max"]
    if "note" in meta:
        out["note"] = meta["note"]
    if "source" in meta:
        out["source"] = meta["source"]
    out["next"] = "用 patch_scene({set: { FIELD: value }}) 或 set_scene(key, value) 改"
    return out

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
MAX_PARTICLES_PER_EMITTER = 1024  # 单发射器上限（引擎全局上限 4096）

# 程序化天空预设：cycle_speed 单位=小时/秒；0=静止，"full-day-cycle" 用于演示日夜流逝。
# Rust 侧会按 time_of_day 同步方向光/太阳盘/雾色，天空与光照不会打架。
SKY_PRESETS: dict[str, dict[str, Any]] = {
    "clear-noon": {
        "procedural": True, "time_of_day": 12.0, "cycle_speed": 0.0,
        "cloud_cover": 0.18, "cloud_speed": 0.25, "star_intensity": 0.0, "turbidity": 0.8,
    },
    "golden-hour": {
        "procedural": True, "time_of_day": 18.2, "cycle_speed": 0.0,
        "cloud_cover": 0.38, "cloud_speed": 0.3, "star_intensity": 0.3, "turbidity": 1.5,
    },
    "blue-hour": {
        "procedural": True, "time_of_day": 19.3, "cycle_speed": 0.0,
        "cloud_cover": 0.28, "cloud_speed": 0.25, "star_intensity": 1.0, "turbidity": 1.1,
    },
    "starry-night": {
        "procedural": True, "time_of_day": 1.0, "cycle_speed": 0.0,
        "cloud_cover": 0.12, "cloud_speed": 0.2, "star_intensity": 2.2, "turbidity": 0.9,
    },
    "full-day-cycle": {
        "procedural": True, "time_of_day": 5.5, "cycle_speed": 4.8,
        "cloud_cover": 0.42, "cloud_speed": 0.45, "star_intensity": 1.6, "turbidity": 1.2,
    },
}

# 粒子预设：kind 0=soft 1=ember 2=smoke 3=star。
# 粒子按 time 确定性求值，视频逐帧独立渲染也能得到连续动画。
PARTICLE_PRESETS: dict[str, dict[str, Any]] = {
    "fireflies": {
        "count": 220, "lifetime": 4.0, "speed": 0.35, "speed_var": 0.7,
        "direction": [0.0, 1.0, 0.0], "spread": 70.0, "gravity": 0.0,
        "wind": [0.12, 0.0, 0.08], "size": 0.13, "size_end": 0.09,
        "color": [1.8, 1.5, 0.45], "color_end": [0.5, 0.9, 0.2],
        "intensity": 1.4, "kind": 0, "turbulence": 0.55,
    },
    "embers": {
        "count": 380, "lifetime": 2.8, "speed": 1.5, "speed_var": 0.6,
        "direction": [0.0, 1.0, 0.0], "spread": 28.0, "gravity": -0.5,
        "wind": [0.25, 0.0, 0.0], "size": 0.18, "size_end": 0.035,
        "color": [2.6, 1.1, 0.25], "color_end": [0.35, 0.04, 0.01],
        "intensity": 2.2, "kind": 1, "turbulence": 0.3,
    },
    "snowfall": {
        "count": 600, "lifetime": 7.0, "speed": 0.75, "speed_var": 0.5,
        "direction": [0.0, -1.0, 0.0], "spread": 12.0, "gravity": -0.15,
        "wind": [0.35, 0.0, 0.12], "size": 0.10, "size_end": 0.07,
        "color": [0.85, 0.92, 1.0], "color_end": [0.5, 0.65, 0.85],
        "intensity": 0.8, "kind": 0, "turbulence": 0.4,
    },
    "dust-motes": {
        "count": 420, "lifetime": 6.0, "speed": 0.22, "speed_var": 0.8,
        "direction": [0.0, 0.4, 0.0], "spread": 80.0, "gravity": 0.0,
        "wind": [0.08, 0.0, 0.05], "size": 0.075, "size_end": 0.05,
        "color": [0.7, 0.78, 0.95], "color_end": [0.3, 0.4, 0.6],
        "intensity": 0.55, "kind": 0, "turbulence": 0.5,
    },
    "energy-rain": {
        "count": 320, "lifetime": 2.2, "speed": 3.2, "speed_var": 0.25,
        "direction": [0.0, -1.0, 0.0], "spread": 5.0, "gravity": -1.0,
        "wind": [0.0, 0.0, 0.0], "size": 0.12, "size_end": 0.03,
        "color": [0.3, 2.2, 2.6], "color_end": [0.05, 0.4, 1.0],
        "intensity": 1.6, "kind": 3, "turbulence": 0.0,
    },
}


def new_emitter(emitter_id: str, **kwargs: Any) -> dict[str, Any]:
    """构造粒子发射器，缺省值对齐 Rust scene::ParticleEmitter。"""
    e: dict[str, Any] = {
        "id": emitter_id,
        "position": [0.0, 0.0, 0.0],
        "count": 128,
        "lifetime": 2.0,
        "speed": 1.0,
        "speed_var": 0.3,
        "direction": [0.0, 1.0, 0.0],
        "spread": 25.0,
        "gravity": 0.0,
        "wind": [0.0, 0.0, 0.0],
        "size": 0.12,
        "size_end": 0.04,
        "color": [1.0, 0.8, 0.4],
        "color_end": [0.4, 0.1, 0.02],
        "intensity": 1.0,
        "kind": 0,
        "turbulence": 0.0,
    }
    e.update(kwargs)
    return e


def build_emitter(name: str, emitter_id: str | None = None,
                  overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """按预设名构造发射器，可整轨覆盖 position/count/color 等字段。"""
    if name not in PARTICLE_PRESETS:
        raise ValueError(f"未知粒子预设 {name}，可选 {list(PARTICLE_PRESETS)}")
    e = new_emitter(emitter_id or name, **copy.deepcopy(PARTICLE_PRESETS[name]))
    if overrides:
        unknown = set(overrides) - set(e)
        if unknown:
            raise ValueError(f"粒子预设未知覆盖字段: {sorted(unknown)}")
        e.update(overrides)
    return e

# 内置 glTF 模型资产（AI 用名字选，不用记路径）
MODELS: dict[str, str] = {
    "damaged-helmet": "assets/models/DamagedHelmet/DamagedHelmet.gltf",
    "scifi-helmet": "assets/models/SciFiHelmet/SciFiHelmet.gltf",
    "corset": "assets/models/Corset/Corset.gltf",
    "water-bottle": "assets/models/WaterBottle/WaterBottle.gltf",
    "boombox": "assets/models/BoomBox/BoomBox.gltf",
    "avocado": "assets/models/Avocado/Avocado.gltf",
    "fort-module": "assets/models/FortModule/FortModule.gltf",  # 22 个建筑模块（45 primitive）
    "eiffel-tower": "assets/models/EiffelTower/eiffel-light.glb",  # CC0 原始 GLB，19k 三角形（引擎原生支持）
    # Poly Haven CC0 雕塑（2026-11-29 导入，2K PBR 贴图）
    "gothic-statue": "assets/models/gothic_statue/gothic_statue_2k.gltf",
    "porcelain-horse": "assets/models/horse_statue_01/horse_statue_01_2k.gltf",
    "bronze-ray": "assets/models/bronze_ray_statue/bronze_ray_statue_2k.gltf",
    "chandelier": "assets/models/Chandelier_01/Chandelier_01_1k.gltf",
    # 程序化石拱：矩形截面沿半圆扫掠，避免方块拼拱的台阶感（tools/make_stone_arch.py）
    "stone-arch": "assets/models/stone_arch/stone_arch.gltf",
    # Khronos 官方 Draco 压缩城市：135 mesh / 167 submesh，含建筑、道路、天际线（CC0）
    "virtual-city": "assets/models/virtual-city/VirtualCity.gltf",
    # Khronos Sponza：经典石构柱廊庭院，103 primitive / 25 材质 / 69 张 PBR 贴图（CC-BY 3.0）
    "sponza": "assets/models/sponza/Sponza.gltf",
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
    "virtual-city": [0.0, 0.0, 0.0],
    "sponza": [0.0, 0.0, 0.0],
    "eiffel-tower": [0.0, 0.0, 0.0],
    "gothic-statue": [0.0, 0.0, 0.0],
    "porcelain-horse": [0.0, 0.0, 0.0],
    "bronze-ray": [0.0, 0.0, 0.0],
    "chandelier": [0.0, 0.0, 0.0],
    "stone-arch": [0.0, 0.0, 0.0],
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
    "virtual-city": 1.0,  # 根节点已含 0.0254 英寸换算，场景内约 40 单位
    "sponza": 1.0,  # 根节点 scale=0.008，场景内约 30×11×18 单位
    "eiffel-tower": 0.1,  # 模型真实高 330m，1:10 落到场景 33 单位
    "gothic-statue": 1.5,    # 原始高 1.74m
    "porcelain-horse": 7.0,  # 原始高仅 0.22m，放大到 1.5m
    "bronze-ray": 3.0,       # 原始高 0.59m，放大到 1.8m
    "chandelier": 1.0,
    "stone-arch": 1.0,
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
    # 天空预设：一键得到成品天空（含程序化开关）；随后的 set 可覆盖单项
    sky_preset = patch.get("sky_preset")
    if sky_preset:
        if sky_preset not in SKY_PRESETS:
            errors.append(f"未知天空预设 {sky_preset}，可选 {list(SKY_PRESETS)}")
        else:
            out["sky"] = copy.deepcopy(SKY_PRESETS[sky_preset])

    # 粒子预设：按名字构造一个发射器追加，可整轨覆盖 position/count 等
    particle_preset = patch.get("particle_preset")
    if particle_preset:
        try:
            built = build_emitter(particle_preset, patch.get("particle_id"),
                                  patch.get("particle_overrides"))
        except ValueError as exc:
            errors.append(str(exc))
        else:
            out.setdefault("particles", []).append(built)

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

    for spec in patch.get("add_particles") or []:
        if not isinstance(spec, dict) or not spec.get("id"):
            errors.append("add_particles 每项必须有 id"); continue
        try:
            emitter = new_emitter(
                spec["id"],
                **{k: v for k, v in spec.items() if k != "id"},
            )
        except (ValueError, TypeError) as exc:
            errors.append(str(exc)); continue
        out.setdefault("particles", []).append(emitter)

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
    particles = scene.get("particles", [])
    if not isinstance(particles, list):
        problems.append("particles 必须是数组")
    else:
        pids: set[str] = set()
        total = 0
        for i, p in enumerate(particles):
            if not isinstance(p, dict):
                problems.append(f"particles[{i}] 不是对象"); continue
            pid = p.get("id", f"#{i}")
            if pid in pids:
                problems.append(f"重复粒子发射器 id: {pid}")
            pids.add(pid)
            count = p.get("count", 128)
            if not isinstance(count, int) or count <= 0:
                problems.append(f"粒子发射器 {pid} 的 count 必须为正整数")
            elif count > MAX_PARTICLES_PER_EMITTER:
                problems.append(f"粒子发射器 {pid} 的 count 超过 {MAX_PARTICLES_PER_EMITTER}")
            else:
                total += count
            for vec_key in ("position", "direction", "wind", "color", "color_end"):
                if vec_key in p and (not isinstance(p[vec_key], list) or len(p[vec_key]) != 3):
                    problems.append(f"粒子发射器 {pid} 的 {vec_key} 必须是三元数组")
            for num_key in ("lifetime", "speed", "speed_var", "spread", "gravity",
                            "size", "size_end", "intensity", "turbulence"):
                if num_key in p and not isinstance(p[num_key], (int, float)):
                    problems.append(f"粒子发射器 {pid} 的 {num_key} 必须是数字")
            if p.get("lifetime", 2.0) <= 0:
                problems.append(f"粒子发射器 {pid} 的 lifetime 必须 > 0")
            if p.get("kind", 0) not in (0, 1, 2, 3):
                problems.append(f"粒子发射器 {pid} 的 kind 必须是 0~3")
        if total > 4096:
            problems.append(f"粒子总数 {total} 超过引擎上限 4096")

    sky = scene.get("sky", {})
    if not isinstance(sky, dict):
        problems.append("sky 必须是对象")
    else:
        tod = sky.get("time_of_day", 12.0)
        if not isinstance(tod, (int, float)) or tod < 0 or tod > 24:
            problems.append("sky.time_of_day 应在 [0,24]")
        for key in ("cloud_cover", "cloud_speed", "star_intensity", "turbidity", "cycle_speed"):
            if key in sky and not isinstance(sky[key], (int, float)):
                problems.append(f"sky.{key} 必须是数字")
    post = scene.get("post", {})
    if post.get("exposure", 1.0) <= 0:
        problems.append("post.exposure 必须 > 0")
    if post.get("motion_blur_enabled"):
        mi = post.get("motion_blur_intensity", 0.55)
        if not isinstance(mi, (int, float)) or mi <= 0 or mi > 3.0:
            problems.append("post.motion_blur_intensity 应在 (0,3]")
        ms = post.get("motion_blur_samples", 12)
        if not isinstance(ms, int) or ms < 2 or ms > 32:
            problems.append("post.motion_blur_samples 应在 [2,32]")
    dt = cam.get("motion_blur_dt", 0.0417)
    if not isinstance(dt, (int, float)) or dt <= 0 or dt > 1.0:
        problems.append("camera.motion_blur_dt 应在 (0,1] 秒")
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
