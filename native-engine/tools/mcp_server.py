"""Native Engine 的 AI 工具层（MCP server, stdio JSON-RPC 2.0）。

AI 通过这套工具"做完整个游戏"，全程不写一行 Rust：
  查能力 → 建场景 → 加实体/调光调雾 → 渲染截图自测 → 迭代 → 开窗口/打包 dmg

闭环关键：render 工具调 Rust 离屏渲染，同时返回
  1) 画面本身（MCP image content，支持视觉的 AI 直接看）
  2) 构图级诊断（3×3 区域亮度 / 色调分布 / 主色占比 + 可执行建议）
让 AI 看到画面、判断问题、调参重渲染，而不是只靠三个数字盲猜。

设计原则：AI 不写引擎代码，只调结构化工具。场景是数据，引擎是解释器。
"""
from __future__ import annotations

import base64
import copy
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from scene_model import (  # noqa: E402
    MAX_ENTITIES, MAX_PARTICLES_PER_EMITTER, MAX_POINT_LIGHTS, MODELS, MODEL_ROTATIONS,
    MODEL_SCALES, PARTICLE_PRESETS, PRESETS, SCENE_FIELDS, SHAPES, SKY_PRESETS,
    apply_patch, blank_scene, build_emitter, build_template, fog_preset_fields,
    field_info, fog_preset_names, new_emitter, new_entity, new_light, set_field, template_names, validate,
)
from camera_path import (  # noqa: E402
    CAMERA_PATH_PRESETS, CHANNELS, EASINGS, build_camera_path,
    camera_at_time, camera_path_preset_names, describe_path,
)
from reflect import reflect_entity, reflect_scene, schema as reflect_schema  # noqa: E402
from asset_info import describe as describe_asset  # noqa: E402
from model_doctor import examine as examine_model  # noqa: E402
from scene_doctor import examine as examine_scene  # noqa: E402
from engine_catalog import search as search_engine  # noqa: E402
from scene_spec import compile_auto, load_vocab  # noqa: E402
from agix_store import save_agix, load_agix, list_agix, validate_agix  # noqa: E402
import agx as agx_bridge  # noqa: E402  AGX 代码格式：Rust 编译 + Python 互操作
from camera_framing import project_bbox as project_bbox_ndc  # noqa: E402
from camera_framing import suggest_fix as framing_fix  # noqa: E402

PROTOCOL = "2024-11-05"
SERVER_NAME = "native-game-engine"
SERVER_VERSION = "0.2.0"
PROJECTS = ROOT / "projects"
RENDER_BIN = ROOT / "target" / "release" / "native-engine"
PLAYER_BIN = ROOT / "target" / "release" / "player-runtime"

# 当前活跃场景与渲染历史（server 生命周期内保持）
_current: dict[str, Any] | None = None
_history: list[dict[str, Any]] = []
_gpu_caps_cache: dict[str, Any] | None = None
_last_diagnosis: dict[str, Any] | None = None
_undo_stack: list[dict[str, Any]] = []  # 每次变更前的快照，undo 用
_guide_session: Any = None  # 引导式对话状态（AI 主动问第一个问题）


def _snapshot() -> None:
    """在任何会改变场景的操作前调用：把当前状态压入撤销栈。"""
    global _undo_stack
    if _current is not None:
        _undo_stack.append(copy.deepcopy(_current))
        if len(_undo_stack) > 32:  # 防止无限增长
            _undo_stack.pop(0)

# 给 AI 的引导：按场景类型直接抄相机参数，避免「建完发现只看得到头盔顶」这类返工
CAMERA_RECIPES: dict[str, dict[str, float]] = {
    "model_closeup": {"camera.distance": 4.5, "camera.height": 1.2, "camera.target_y": 1.0},
    "wide_scene": {"camera.distance": 13.0, "camera.height": 6.0, "camera.target_y": 2.0},
    "low_angle": {"camera.distance": 8.0, "camera.height": 0.8, "camera.target_y": 1.5},
}
WORKFLOW = [
    "0) 遇到不确定先 search(query)：查引擎内资产/场景/已知坑（如 search('夜景 地标')、search('裁切')）；"
    "搜不到会明确说没有，别编模型名或参数。资产按需发现，不要把清单一次塞进上下文。",
    "★ 批量场景（首选其一）：composer_presets() 看编排器摘要 → search(kind='asset') 按需确认资产 → "
    "compose_scene(composer='town'|'gallery', ...) 一条命令生成整场景（含灯光/运镜）；"
    "再 verify_video → render_video 出片。适合'做个小镇/做个展厅'这类整体需求",
    "★ 表达层（首选）：compile_scene(spec) 用声明式意图建场景——"
    "spec={agix:'1',name,subject,intent:{mood:'夜景',shot:'特写',height:33},constraints:{quality:'draft'}}；"
    "agix 是格式声明（'1'=单意图，'2'=多维变体/分镜/场景图），不写会自动补但落盘文件必带。"
    "编译器展开 67 个裸参数并做体检。先不 execute 看计划，确认后 execute=true 渲染/出片。"
    "常用意图用 save_agix(name,spec) 存成 .agix 复用；list_agix 查看，compile_scene(agix_file=name) 直接编译",
    "★ 一句话出片（首选）：produce(name, subject, camera_path?) 自动跑完 "
    "建场景→查尺寸→加载→取景→装运镜→裁切验收并自动修→校验→渲染→存档；返回 trace 逐步可追溯，失败停在具体步骤",
    "只有需要精细控制时才手动走下面流程：",
    "1) new_scene / load_template 定基调；跨会话续工作用 load_scene(name)",
    "2) 外部模型（Tripo/Meshy）：inspect_model 体检 → match_model 判场景适配；incompatible 别硬塞",
    "3) 现成资产优先：asset_info(path, target_height) 查尺寸与建议 scale → add_model(.glb, scale=[s,s,s])",
    "4) frame_subject(entity_id, apply=true) 按包围盒取景——'加载成功但看不见'几乎都是漏了这步",
    "5) 有运镜必做：apply_camera_path → verify_video(samples=9) 验裁切；cropped 就 apply_fix=true 一键修后复验",
    "6) validate 查结构 → scene_doctor 查语义（穿模/埋地/灯失效/出画）→ render 看画面；"
    "★ 别只靠肉眼：verify_visuals(png, scene=场景) 全场景材质体检——引擎内置每种 material 的"
    "视觉指纹，自动定位+采样+比对，不用 AI 写 expect 就能抓「材质退化成纯灰」（v5.9）；"
    "要查单个区域用 visual_probe(png, entity_id='hero', scene=场景, expect={min_chroma:10}) "
    "自动定位（不用猜 region 坐标；也可传 region=[x,y,w,h]）——"
    "全图 STATS_JSON 抓不到「某个面纯灰/材质退化」（v5.6 brick 正面 bug 就是这么抓的）；"
    "suggested_patch 可直接喂 patch_scene",
    "7) 交付：produce(deliver='video') 或 render_video(name) 出 MP4（出片自带裁切门禁+黑帧抽查）；"
    "save_scene 留档 → package 交付",
    "出错先 engine_health 自查（最常见：改了 Rust 没 cargo build --release）；undo 回退上一步",
]

# 35 个工具一次性列给 AI 会造成选择瘫痪；按任务分组，按需取用。
TOOL_GROUPS = {
    "quickstart": ["workstation", "search", "compile_scene", "produce", "list_capabilities", "engine_health", "reflect", "impact_query"],
    "guide": ["guide_start", "guide_answer"],
    "workflow": ["workstation", "pipeline", "longtask"],
    "agen": ["save_agix", "load_agix", "list_agix", "validate_agix", "compile_scene"],
    "agx": ["compile_agx", "load_agx", "validate_agx", "run_agx_scripts", "agx_capabilities", "run_agx_vm"],
    "discover": ["search", "composer_presets", "list_capabilities", "gpu_capabilities", "scene_templates", "camera_path_presets",
                 "sky_presets", "fog_presets", "particle_presets", "field_info"],
    "ai_fitness": ["playability_check", "learning_curve", "long_run_check", "adversarial_check",
                   "contract_checklist", "evolution_archive"],
    "genes": ["gene_list", "gene_publish", "gene_compose", "capsule_seal", "capsule_verify",
              "capsule_affected", "player_runtime", "publish_game", "community"],
    "audio": ["audio_library", "audio_mix", "audio_status"],
    "scene": ["new_scene", "compose_scene", "load_template", "scene_templates", "patch_scene", "set_entity", "set_scene",
              "add_entity", "add_component", "add_model", "add_light", "remove_entity", "undo"],
    "asset": ["asset_info", "inspect_model", "match_model", "frame_subject"],
    "look": ["sky_presets", "apply_sky_preset", "fog_presets", "apply_fog_preset",
             "particle_presets", "apply_particle_preset", "add_particles", "generate_lut"],
    "camera": ["camera_path_presets", "apply_camera_path", "describe_camera_path", "verify_video"],
    "delivery": ["validate", "scene_doctor", "render", "visual_probe", "verify_visuals", "render_video", "save_scene",
                 "load_scene", "list_scenes", "scene_state", "launch_window", "package"],
}


def diagnose(stats: dict[str, Any], scene: dict[str, Any] | None = None) -> dict[str, Any]:
    """把构图级像素统计翻译成 AI 能直接执行的建议。

    suggested_patch 是可直接喂给 patch_scene 的 JSON —— AI 看到问题后
    不必自己翻译文字建议，一键应用即可。多条建议会合并到同一个 patch。
    """
    problems: list[str] = []
    suggestions: list[str] = []
    patch: dict[str, Any] = {}
    sets: dict[str, Any] = {}
    luma = float(stats.get("avg_luma", 0.0))
    grid = stats.get("grid_luma", [])
    tone = stats.get("tone", [0.0, 0.0, 0.0])
    dominant = stats.get("dominant", [])

    if luma < 15:
        problems.append(f"画面几乎全黑（平均亮度 {luma:.1f}）")
        suggestions.append("post.exposure 提到 2.5（已写入 suggested_patch）")
        sets["post.exposure"] = 2.5
    elif luma > 235:
        problems.append(f"画面过曝（平均亮度 {luma:.1f}）")
        suggestions.append("post.exposure 降到 0.6（已写入 suggested_patch）")
        sets["post.exposure"] = 0.6
    if stats.get("color_bins", 99) < 4:
        problems.append("色彩过于单一，可能是纯色画面")
    if len(tone) == 3:
        if tone[2] > 0.35:
            problems.append(f"高光占比 {tone[2]:.0%} 偏高，可能过曝")
            sets["post.bloom_intensity"] = 0.4
            sets["post.exposure"] = sets.get("post.exposure", 0.8)
            suggestions.append("降低 bloom 与 exposure（已写入 suggested_patch）")
        if tone[0] > 0.60:
            problems.append(f"暗部占比 {tone[0]:.0%} 偏高")
            sets["light.intensity"] = 6.0
            suggestions.append("提高 light.intensity（已写入 suggested_patch）")
    if len(grid) == 9:
        center = float(grid[4])
        contrast = (luma - center) / max(luma, 1.0)
        if contrast < 0.12:
            problems.append(f"主体不显著：中心区域亮度 {center:.0f} 与全图 {luma:.0f} 接近")
            # 已有运镜轨道时不能无脑套固定 recipe：model_closeup 的硬编码 distance
            # 会覆盖 compile_scene 精心算好的 closeup+dolly_in 取景，实测让对比从 2% 降到 0%。
            has_path = bool(scene and scene.get("camera", {}).get("path"))
            if has_path:
                suggestions.append("场景已有运镜轨道，别套固定 recipe 覆盖取景；"
                                   "用 frame_subject(entity_id, apply=true) 按包围盒重新取景，"
                                   "或 patch_scene(camera_path_overrides) 调整轨道")
            else:
                patch["camera_recipe"] = "model_closeup"
                suggestions.append("套用 camera_recipes.model_closeup（已写入 suggested_patch）")
        elif contrast > 0.45:
            problems.append(f"中心主体突出（亮度对比 {contrast:.0%}），构图良好")
    if dominant:
        top = dominant[0]
        ratio = float(top.get("ratio", 0.0))
        if ratio > 0.90:
            problems.append(f"单一颜色占画面 {ratio:.0%}，画面偏空")
            has_path = bool(scene and scene.get("camera", {}).get("path"))
            if "camera_recipe" not in patch and not has_path:
                patch["camera_recipe"] = "model_closeup"
                suggestions.append("拉近相机（已写入 suggested_patch）")
            elif has_path:
                suggestions.append("已有运镜轨道，别套固定 recipe；用 frame_subject 按包围盒取景")

    if sets:
        patch["set"] = sets
    # 体积雾诊断：雾太浓会盖住主体（中心对比度下降 + 色彩层次丢失）
    if scene is not None:
        fog = scene.get("fog", {})
        density = float(fog.get("density", 0.0))
        if density > 0:
            bins = stats.get("color_bins", 99)
            center = float(grid[4]) if len(grid) == 9 else luma
            contrast = abs(luma - center) / max(luma, 1.0)
            # 雾浓的特征：色彩箱骤减（<20）且主体对比度低（<0.1）
            if bins < 20 and contrast < 0.1:
                problems.append(f"雾可能过浓：色彩层次 {bins} 箱、主体对比 {contrast:.0%}")
                reduced = round(density * 0.5, 4)
                sets["fog.density"] = reduced
                sets["fog.start"] = float(fog.get("start", 0.0)) + 2.0
                suggestions.append(f"降低雾密度 {density}→{reduced} 并推远起雾距离（已写入 suggested_patch）")
            elif bins > 40 and density < 0.01:
                suggestions.append("雾效很淡；想要氛围感可套 apply_fog_preset('morning_mist')")

        # 新特性诊断：只给建议不自动改 patch——夜景是刻意创作选择，不该被 AI 强行改成白天
        sky = scene.get("sky", {})
        if isinstance(sky, dict) and sky.get("procedural"):
            tod = float(sky.get("time_of_day", 12.0))
            if len(tone) == 3 and tone[0] > 0.7 and (tod < 6 or tod > 19):
                suggestions.append(
                    f"当前是夜景（{tod:.1f}时，暗部 {tone[0]:.0%}）；"
                    "若主体不够清晰可 set sky.time_of_day=10 或加点光源"
                )
            if sky.get("cycle_speed", 0) and scene.get("post", {}).get("auto_exposure"):
                suggestions.append("日夜循环演示建议关掉 post.auto_exposure，否则昼夜对比会被自动曝光抹平")
        particles = scene.get("particles", [])
        if particles and luma > 200:
            suggestions.append("画面偏亮且含粒子；可降 post.particle_intensity 或减小发射器 count")

    hard = [p for p in problems if "构图良好" not in p]
    # 合并 sets 到 patch（历史 bug：之前 sets[...] 的建议没进 suggested_patch，AI 拿到的是空 patch）
    if sets:
        patch["set"] = sets
    return {
        "problems": problems or ["画面亮度与色彩分布正常"],
        "suggestions": suggestions,
        "suggested_patch": patch,  # 可直接 patch_scene(**patch)
        "good": not hard,
    }


# ---------- 工具 schema ----------
TOOLS = [
    {
        "name": "generate_lut",
        "description": ("生成 Adobe .cube 3D LUT 并保存，供场景 post.lut_file 使用。" 
                        "内置 warm_gold / cool_teal / faded_film 三种电影调色预设，" 
                        "也可给定自定义 3D 数据数组。生成后用 patch_scene 设置 post.lut_file 和 post.lut_intensity。"),
        "parameters": {
            "type": "object",
            "properties": {
                "preset": {"type": "string", "enum": ["warm_gold", "cool_teal", "faded_film"],
                           "description": "内置电影调色预设"},
                "name": {"type": "string", "description": "输出文件名（不含 .cube），默认同 preset"},
                "size": {"type": "integer", "description": "LUT 尺寸，默认 33（33³）"},
            },
            "required": ["preset"],
        },
    },
    {
        "name": "long_run_check",
        "description": ("长周期体检：抓'短评估看不见、长跑才暴露'的死代码/崩溃。"
                        "端到端验收发现：LLM 写的10秒计时器在90帧(3秒)内不触发，"
                        "350帧时触发 _update 里 add_entity 的 '__kw' 运行时错误。"
                        "AI 写完游戏必须做这个检查，否则 fitness 是假象。"),
        "parameters": {"type": "object", "properties": {
            "source": {"type": "string"}, "path": {"type": "string"},
            "frames": {"type": "integer", "description": "长跑帧数，默认350(约11秒)"},
        }},
    },
    {
        "name": "adversarial_check",
        "description": ("对抗红队：用 bot 池找游戏漏洞(无输入刷分/只有组合键能赢/无解)，"
                        "算 PAIRED 式 regret(强bot最好分−弱bot均分)。返回 verdict + 漏洞诊断 + 修复建议。"
                        "与 playability_check 一起用——前者测能不能玩，这个测有没有漏洞。"),
        "parameters": {"type": "object", "properties": {
            "source": {"type": "string"}, "path": {"type": "string"},
            "frames": {"type": "integer", "description": "每bot跑多少帧，默认 120"},
        }},
    },
    {
        "name": "contract_checklist",
        "description": ("持久契约：历轮发现的漏洞/bug 积累成强制规则，generator 每轮必读，"
                        "防止同样的错误重复犯(DGM 刷分教训)。action=show 看契约，"
                        "action=add 手动加规则，action=from_source 从源码做对抗体检并回写。"),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["show", "add", "from_source"]},
            "rule": {"type": "string", "description": "add 时的规则文本"},
            "source": {"type": "string", "description": "from_source 时的 AGX 源码"},
        }},
    },
    {
        "name": "evolution_archive",
        "description": ("MAP-Elites 游戏档案：把'生成一个游戏'变成'培育一群游戏'。"
                        "action=status 看覆盖率/热力图/精英榜；action=evolve 跑 N 代参数变异进化；"
                        "action=elite 取当前最佳精英源码。这是 GAVEL 论文的核心机制。"),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["status", "evolve", "elite"], "description": "操作"},
            "source": {"type": "string", "description": "种子 AGX 源码（evolve 时用）"},
            "generations": {"type": "integer", "description": "进化代数，默认 20"},
            "bins": {"type": "integer", "description": "档案网格大小，默认 8"},
        }},
    },
    {
        "name": "playability_check",
        "description": ("【AI 写完游戏必查】给 AGX 游戏打客观可玩性分(0-100)："
                        "8种输入探针跑VM，测响应性/进展性/多样性/稳定性/事件反馈，"
                        "并识破 score 无条件增长的刷分作弊。返回可执行改进建议。"
                        "这是把'生成问题'变'搜索问题'的适应度函数——别再靠自己看图自评。"),
        "parameters": {"type": "object", "properties": {
            "source": {"type": "string", "description": "AGX 源码（与 path 二选一）"},
            "path": {"type": "string", "description": ".agx 文件路径"},
            "frames": {"type": "integer", "description": "每种探针跑多少帧，默认 180"},
        }},
    },
    {
        "name": "learning_curve",
        "description": ("【测游戏有没有'精通空间'】虚拟玩家跨局带记忆地玩10局，"
                        "返回 learning_gain(后3局-前3局)和slope。gain≈0=无技能梯度(如收集方块)；"
                        "gain>0=玩家能进步。PlayCraft论文的核心fitness。确定性可复现。"),
        "parameters": {"type": "object", "properties": {
            "source": {"type": "string"}, "path": {"type": "string"},
            "episodes": {"type": "integer", "description": "玩几局，默认 10"},
            "seed": {"type": "integer", "description": "随机种子，默认 42（可复现）"},
        }},
    },
    {
        "name": "gene_list",
        "description": ("【社区基因库】列出可复用的玩法基因（模板）。每个基因 = AGX 片段 + 契约 + "
                        "引擎证书(fitness/长跑/对抗)。用 gene_compose 把多个基因拼成完整游戏。"
                        "可按 tag 或提供的符号检索——这是 AI 的'积木目录'，比自己手搓玩法快。"),
        "parameters": {"type": "object", "properties": {
            "tag": {"type": "string", "description": "按标签筛选，如 player/collect/hud/enemy"},
            "provides": {"type": "string", "description": "按提供的符号筛选，如 vars:score / entities:player"},
        }},
    },
    {
        "name": "gene_publish",
        "description": ("【社区贡献】把一段 AGX 玩法片段发布为基因。必须声明契约(provides/requires/forbids)"
                        "和 source(scene/ready/update 三段)。发布前引擎自动体检：编译+长跑+fitness+对抗，"
                        "不过关的基因进不了库——证书由引擎生成，作者伪造不了。"
                        "鼓励小巧思：不强制套任何框架，能跑通就是好基因。"),
        "parameters": {"type": "object", "properties": {
            "gene": {"type": "object", "description": ("基因对象：{schema:'agx-gene/1', id, name, description, "
                       "author, tags, license, contract:{provides,requires,forbids}, "
                       "source:{scene,ready,update}}。contract 三段都是 {entities:[],vars:[],events:[],inputs:[]}")},
            "overwrite": {"type": "boolean", "description": "同名基因是否覆盖，默认 false"},
        }, "required": ["gene"]},
    },
    {
        "name": "guide_start",
        "description": ("【引导式对话的起点】AI 主动问第一个问题，而不是给用户空白输入框。"
                        "大部分人想不了那么远，所以第一问是带选项的封闭题（'想哪种玩的感觉'），"
                        "用户答完自动给下一问，几轮收敛成 brief。"
                        "返回 question + options；把 option.id 喂回 guide_answer。"
                        "用户说'直接做/随便'可跳过。不强制——有想法的用户直接 make_game 即可。"),
        "parameters": {"type": "object", "properties": {
            "initial_brief": {"type": "string", "description": "用户已说的想法（可选，有就跳过引导）"},
        }},
    },
    {
        "name": "guide_answer",
        "description": ("引导对话：提交用户对当前问题的回答（option id 或自然语言），"
                        "返回 status + 下一问 + 收敛后的 brief。答完自动推进，不用手动翻页。"
                        "status=done 时把 brief 交给生成器。"),
        "parameters": {"type": "object", "properties": {
            "answer": {"type": "string", "description": "选项 id 或自然语言；'直接做/随便'跳过引导"},
        }, "required": ["answer"]},
    },
    {
        "name": "impact_query",
        "description": ("【改代码前先问影响面】把 dev_loop 的 grep 机制推广成依赖图查询："
                        "给一个或多个文件路径，返回谁依赖它们（测试/工具/crate）的传递闭包。"
                        "枢纽节点(mcp_server 这类被几十处 import 的聚合器)自动剪枝，不会退化成全量。"
                        "和 dev_loop 共用同一张图——改前问、改后验，判断一致。"
                        "用来决定必须先跑哪些自检、必须同步更新哪些文档/契约。"),
        "parameters": {"type": "object", "properties": {
            "changed": {"type": "array", "items": {"type": "string"},
                        "description": "改动的文件路径，如 ['tools/gene.py']"},
            "direct_only": {"type": "boolean", "description": "只看直接依赖（等价旧 grep），默认 false 走传递闭包"},
        }, "required": ["changed"]},
    },
    {
        "name": "capsule_seal",
        "description": ("【P0b 发布】把基因组合封印成游戏胶囊：源码完整 sha256 寻址 + 行为证书 "
                        "+ 引擎版本锁 + 基因血缘 DAG。封印前引擎体检，不合格拒封。"
                        "返回 digest（64 位内容地址）、fitness、血缘基因 hash。"
                        "visibility=private 用于'小巧思不想公开'，血缘仍记作者哈希可分账。"),
        "parameters": {"type": "object", "properties": {
            "genes": {"type": "array", "items": {"type": "string"}, "description": "基因 id 列表"},
            "name": {"type": "string", "description": "胶囊名"},
            "visibility": {"type": "string", "enum": ["public", "private"], "description": "公开/私密"},
            "frames": {"type": "integer", "description": "长跑验证帧数，默认 350"},
        }, "required": ["genes", "name"]},
    },
    {
        "name": "capsule_verify",
        "description": ("复核胶囊：重算四层哈希，任一字节篡改拒收；可核引擎版本/能力清单。"
                        "边界：只证明字节未篡改且引擎曾验证该行为，不证明游戏价值或安全。"),
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "胶囊 json 路径"},
            "check_capabilities": {"type": "boolean", "description": "是否核引擎版本能力（兼容=验证）"},
            "player": {"type": "object", "description": ("玩家端能力画像：supported_dialects / supported_tiers；"
                                                       "不填默认全支持。瘦运行时只声明自己支持的范围，不满足拒收")},
        }, "required": ["path"]},
    },
    {
        "name": "capsule_affected",
        "description": ("血缘反查：某基因 hash 变了，哪些已封印胶囊需要重新体检。"
                        "借鉴 execution lineage 的 identity-based replay——只重算受影响下游，"
                        "无关胶囊不动。分账也用它查作者用了哪些基因。"),
        "parameters": {"type": "object", "properties": {
            "gene_hash": {"type": "string", "description": "基因的完整 sha256（capsule_seal 返回）"},
        }, "required": ["gene_hash"]},
    },
    {
        "name": "player_runtime",
        "description": ("【P1 游玩峰】玩家端瘦运行时：加载游戏胶囊 → 复核字节/证书/方言协商 → "
                        "编译 AGX → 跑 VM 指定帧数。不链接 Studio/LLM/网络/渲染；每帧回收日志，"
                        "返回首/尾资源签名验证长驻不增长。不兼容胶囊直接拒收。"),
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "胶囊 json 路径"},
            "frames": {"type": "integer", "description": "模拟帧数，默认 60"},
            "dt": {"type": "number", "description": "每帧时间步，默认 0.016"},
            "player": {"type": "object", "description": "玩家端能力画像：supported_dialects / supported_tiers"},
            "check_capabilities": {"type": "boolean", "description": "是否核引擎能力清单指纹"},
            "trace": {"type": "boolean", "description": "是否返回逐帧轨迹（默认只返回摘要）"},
        }, "required": ["path"]},
    },
    {
        "name": "publish_game",
        "description": ("【P2 发布工位】一键发布：基因组合 → 封印胶囊 → 复核证书/方言协商 → "
                        "玩家端冒烟 → 发布证书 + 公开索引。visibility=public 进索引可被做同款；"
                        "private 不进公开索引但血缘仍记作者 hash 可分账。"),
        "parameters": {"type": "object", "properties": {
            "genes": {"type": "array", "items": {"type": "string"}, "description": "基因 id 列表"},
            "name": {"type": "string", "description": "游戏/胶囊名"},
            "visibility": {"type": "string", "enum": ["public", "private"], "description": "公开/私密"},
            "frames": {"type": "integer", "description": "封印时长跑帧数，默认 350"},
            "smoke_frames": {"type": "integer", "description": "玩家端冒烟帧数，默认 30"},
            "player": {"type": "object", "description": "玩家端能力画像"},
            "require_runtime": {"type": "boolean", "description": "冒烟失败即拒发，默认只记录"},
        }, "required": ["genes", "name"]},
    },
    {
        "name": "workstation",
        "description": ("【P3 工位状态机】按状态注入工具集，不让 AI 一次看到全部工具。"
                        "start 进需求工位，tools 查当前工位可用工具，advance 用上一工位证书推进；"
                        "证书缺字段或跳工位直接拒绝。每工位 ≤8 个工具。"),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["start", "tools", "advance"],
                       "description": "start=开工，tools=查当前工位工具，advance=交证书推进"},
            "goal": {"type": "string", "description": "start 用：目标描述"},
            "state": {"type": "string", "description": "tools/advance 用：requirement/creation/validation/publishing/done"},
            "certificate": {"type": "object", "description": "advance 用：上一工位输出的证书 JSON"},
        }, "required": ["action"]},
    },
    {
        "name": "pipeline",
        "description": ("【P5 工位流水线】把 P3 的无状态单步机变成可断点续跑的整链执行。"
                        "start 建 run（落盘记住进度），advance 交证书推进（真血缘绑定：spec_digest/"
                        "source_sha12 必须与上游证书真实 digest 相符，伪造即拒），status 查断点，"
                        "verify 整链复核（顺序/证书 digest/上下游血缘）。失败只标记当前工位，"
                        "已通过证书不动，同 run_id 可从断点重跑，不必从头。失败返回带 diagnosis："
                        "上游 digest 真值/必填字段/可用工具/修复动作，AI 一跳自愈不必再查。"
                        "recover 扫出上进程遗留的孤儿 run（非 done 且超时），报告断点与下一张证书要求，"
                        "不自动改状态。每步返回带 turn_reminder（当前工位短提醒）。"),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["start", "advance", "status", "verify", "recover"],
                       "description": "start=建 run；advance=交证书推进；status=查断点；verify=整链复核；recover=扫孤儿 run"},
            "goal": {"type": "string", "description": "start 用：目标描述"},
            "run": {"type": "string", "description": "run_id；start 可省略（按 goal 内容哈希生成）"},
            "certificate": {"type": "object", "description": "advance 用：当前工位证书 JSON"},
            "idle_seconds": {"type": "integer", "description": "recover 用：孤儿判定空闲秒数，默认 3600"},
        }, "required": ["action"]},
    },
    {
        "name": "longtask",
        "description": ("【MEA 长任务】管理-执行-审计三段分离，适合跨多轮/多会话的长期任务。"
                        "start 建任务（plan 写死每轮子任务的只读验收条件），brief 给执行器一份自包含短简报"
                        "（只有目标+已验证事实+当前子任务，不带历史轨迹，可在全新上下文开工），"
                        "audit 只读重算验收条件——执行器自报只存 digest 绝不写进状态，全过才推进轮次，"
                        "同一子任务连续 3 次失败且环境事实完全相同会暂停（防原地打转烧 token），"
                        "resume 需人工写理由才解除；"
                        "wait 是 watcher——只读判定前置条件、不调模型 0 token，条件没到就不发简报"
                        "（避免唤醒执行器对着没准备好的环境空烧）；"
                        "verify 重算历史条件做漂移检测。边界：只证明环境符合 plan 写死的条件，"
                        "不证明游戏好玩/代码正确/产物安全。"),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string",
                       "enum": ["start", "brief", "audit", "status", "verify", "resume", "wait"],
                       "description": "start=建任务；wait=盯前置条件（0 token，可反复轮询）；"
                                      "brief=取执行简报（条件未到会被拒）；audit=审计当前轮；"
                                      "status=查进度；verify=漂移检测；resume=解除卡住暂停（必须写 reason）"},
            "goal": {"type": "string", "description": "start 用：长任务目标"},
            "plan": {"type": "array", "description": "start 用：子任务数组，每项含 id/title/contract/checks；"
                                                   "checks 的 kind 为 file_sha12/json_field/text_contains/nonempty_file，"
                                                   "path 为仓库内相对路径；可选 wait 数组，kind 为 "
                                                   "file_exists/file_missing/file_stable/text_appears/process_gone"},
            "run": {"type": "string", "description": "run_id；start 可省略（按 goal 哈希生成）"},
            "report": {"type": "string", "description": "audit 用：执行器自报，只留 digest 不当事实"},
            "reason": {"type": "string", "description": "resume 用：为什么现在能继续（必填，会留痕）"},
        }, "required": ["action"]},
    },
    {
        "name": "community",
        "description": ("【P4 社区分发】把 public 胶囊 + 公共基因聚成内容寻址目录，git clone 即可分发。"
                        "build 扫库生成清单（private 不进）；verify 重算目录哈希+逐条内容哈希，篡改拒收；"
                        "search 按 tag/provides/fitness/方言/能力层检索（只返回摘要不返回源码）；"
                        "resolve 按 name/digest 定位胶囊给 player_runtime；export 出 community/dist 分发包。"
                        "边界：只证明哈希一致+胶囊 digest 自洽，不重新跑体检、不证明好玩或安全。"),
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["build", "verify", "search", "resolve", "export"],
                       "description": "build=生成目录；verify=复核；search=检索；resolve=定位；export=导出分发包"},
            "tag": {"type": "string", "description": "search 用：基因标签"},
            "provides": {"type": "string", "description": "search 用：基因提供的符号"},
            "dialect": {"type": "string", "description": "search 用：方言 compatible/agx-native"},
            "tier": {"type": "string", "description": "search 用：能力层 core/extended"},
            "min_fitness": {"type": "number", "description": "search 用：最低 fitness"},
            "key": {"type": "string", "description": "resolve 用：胶囊 name 或 digest"},
        }, "required": ["action"]},
    },
    {
        "name": "gene_compose",
        "description": ("【AI 尝试更多组合】按契约把多个基因拼成完整可玩 AGX："
                        "静态检查(重复占用/依赖缺失/禁止冲突) → 拓扑排序(自动定 _update 顺序) → "
                        "拼装 → 引擎体检出证书。三个单独 unsolvable 的基因能组合出 good_challenge 的游戏。"
                        "返回 source、order、contract、certificate；写盘用 write_file。"),
        "parameters": {"type": "object", "properties": {
            "ids": {"type": "array", "items": {"type": "string"},
                    "description": "基因 id 列表，如 ['core.player','core.collect','core.hud']"},
            "name": {"type": "string", "description": "生成场景名，默认 composed"},
            "verify": {"type": "boolean", "description": "是否跑引擎体检，默认 true"},
            "frames": {"type": "integer", "description": "长跑帧数，默认 350"},
        }, "required": ["ids"]},
    },
    {
        "name": "audio_library",
        "description": ("列出可用音效（游戏事件音：coin/jump/hit/laser/explosion/level_up/select/powerup）。"
                        "AI 写游戏时先查这个，再用 AGX 的 audio_play(\"coin\") 触发；"
                        "运行时由 engine-audio 混音播放。"),
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "audio_mix",
        "description": ("把一组音效事件混成 WAV（空间距离衰减+限幅），AI 自检听效果用。"
                        "events: [{sound:'coin', distance:0, volume:1}, ...]"),
        "parameters": {"type": "object", "properties": {
            "events": {"type": "array", "items": {"type": "object"}, "description": "音效事件列表"},
            "duration": {"type": "number", "description": "输出时长秒，默认 2"},
            "out": {"type": "string", "description": "输出 wav 路径，默认 projects/.audio/mix.wav"},
        }},
    },
    {
        "name": "audio_status",
        "description": ("查最近游戏试玩时音效到底响没响（读 window 写的播放日志）。"
                        "AI 写完 audio_play 后用这个自检——日志里有音效名和路径说明真触发了。"),
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "gpu_capabilities",
        "description": ("探测当前平台的 GPU 能力（backend / 设备名 / 档位 / features / limits），"
                        "用于判断这台机器能跑什么档位、是否支持 GPU-driven / timestamp 等。"
                        "返回引擎实际使用的适配策略。"),
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "render_video",
        "description": ("把当前场景的 camera.path 渲染成 MP4 演示视频。出片前自动验运镜裁切（可一键修），"
                        "出片后抽首/中/尾帧查黑帧与亮度，返回质量结论和文件路径。"
                        "这是 AI 出片的唯一入口——不用再让用户去敲命令行。"),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "输出名，MP4 写到 output/<name>.mp4"},
                "frames": {"type": "integer", "description": "帧数，默认 96（约 1 分钟）"},
                "fps": {"type": "integer", "description": "帧率，默认 24"},
                "width": {"type": "integer", "description": "输出宽，默认 960"},
                "height": {"type": "integer", "description": "输出高，默认 540"},
                "verify": {"type": "boolean", "description": "出片前验运镜裁切，默认 true"},
                "auto_fix": {"type": "boolean", "description": "检出裁切时自动修，默认 true"},
                "quality_check": {"type": "boolean", "description": "出片后抽帧查黑帧，默认 true"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "produce",
        "description": ("一句话出片：给定主体模型，自动编排 建场景→查资产尺寸→加载→按包围盒取景→装运镜→"
                        "裁切验收并自动修→校验→渲染→存档；deliver=video 可接着出 MP4。"
                        "不用自己记 9 个工具的调用顺序；返回逐步执行轨迹，失败定位到具体步骤。"),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "场景名 / 存档名"},
                "subject": {"type": "string", "description": "主体模型：内置名（如 eiffel-tower）或 .glb/.gltf 路径"},
                "preset": {"type": "string", "description": "视觉基调预设，默认 mist-mountain"},
                "target_height": {"type": "number", "description": "主体目标高度；不传则用注册表默认缩放或 2 单位摆件高"},
                "camera_path": {"type": "string", "description": "运镜预设名（arc_reveal/dolly_in/crane_up/orbit_hero/hold_push）；不传则静态相机"},
                "verify": {"type": "boolean", "description": "是否验收运镜裁切并自动修，默认 true"},
                "save": {"type": "boolean", "description": "是否存档，默认 true"},
                "overwrite": {"type": "boolean", "description": "同名存档是否覆盖，默认 true（便于重跑）"},
                "include_image": {"type": "boolean", "description": "render 是否返回图片，默认 false 以省上下文"},
                "time": {"type": "number", "description": "渲染采样时刻，默认 1.0"},
                "deliver": {"type": "string", "description": "交付形式：image（默认，只出图）或 video（接着出 MP4）"},
                "frames": {"type": "integer", "description": "deliver=video 时的帧数，默认 96"},
                "fps": {"type": "integer", "description": "deliver=video 时的帧率，默认 24"},
            },
            "required": ["name", "subject"],
        },
    },
    {
        "name": "verify_video",
        "description": (
            "交付前验收运镜：沿 camera.path 采样 N 帧，用 bbox 几何投影检测主体裁切/出画，"
            "可选真实渲染抽帧查黑帧。输出 verdict、出问题的时间点、以及一键修复 patch。"
            "解决'视频中段主体被裁才发现'。有 camera.path 的场景做视频前先跑这个。"
        ),
        "parameters": {"type": "object", "properties": {
            "samples": {"type": "number", "description": "采样帧数，默认 9"},
            "entity_id": {"type": "string", "description": "要验的主体实体 id，默认取第一个模型实体"},
            "render_check": {"type": "boolean", "description": "true 则首/中/尾真实渲染查黑帧，默认 false"},
            "apply_fix": {"type": "boolean", "description": "true 则把修复 patch 写进当前场景（可 undo）"},
        }},
    },
    {
        "name": "engine_health",
        "description": "AI 自检引擎状态：release 二进制是否编译、知识库资产是否齐全、工具是否可调用。渲染失败/模型加载异常时先跑这个，别瞎猜。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "save_agix",
        "description": ("把声明式意图存成 .agix 文件（agix/ 目录）。落盘文件自动带格式声明"
                        "（顶层 agix:'1' 或 '2'），不是裸 JSON 换后缀。保存前干跑编译校验，"
                        "坏 spec 拒绝落盘——保证 agix/ 里每个文件都能编译成场景。"
                        "这是 AI 的'意图存档'，和 save_scene 的'场景存档'分开。"),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "spec 名（自动加 .agix 后缀）"},
                "spec": {"type": "object", "description": "声明式意图对象；agix 字段可省，保存时自动注入"},
                "overwrite": {"type": "boolean", "description": "同名是否覆盖，默认 true"},
            },
            "required": ["name", "spec"],
        },
    },
    {
        "name": "load_agix",
        "description": "读取 .agix 文件并校验格式声明（缺声明/版本不认识/声明与内容冲突会明确报错）。",
        "parameters": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "spec 名（带不带 .agix 都行）"}},
            "required": ["name"],
        },
    },
    {
        "name": "list_agix",
        "description": "列出 agix/ 下所有 .agix 意图存档，含 subject/mood/shot。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "validate_agix",
        "description": "只校验 spec 不落盘：返回语义解析结果、编译期体检、成本预估或明确错误。",
        "parameters": {
            "type": "object",
            "properties": {"spec": {"type": "object", "description": "声明式意图对象"}},
            "required": ["spec"],
        },
    },
    {
        "name": "compile_agx",
        "description": ("编译 .agx 代码（GDScript 子集）成引擎 scene JSON。AI 写熟悉语法"
                        "（scene/func/var/Vector3/属性赋值），Rust 编译器做封闭词汇校验："
                        "写错属性/方法/模型名当场报错并给建议——比 Python 少幻觉。"
                        "source 传源码字符串；path 传 .agx 文件（二选一）。"),
        "parameters": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": ".agx 源码字符串"},
                "path": {"type": "string", "description": ".agx 文件路径（与 source 二选一）"},
            },
        },
    },
    {
        "name": "load_agx",
        "description": "加载并编译一个 .agx 文件（Python 侧 load），返回 scene JSON + 脚本绑定。",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": ".agx 文件路径，如 agx/examples/night-tower.agx"}},
            "required": ["path"],
        },
    },
    {
        "name": "validate_agx",
        "description": "只校验 .agx 源码不生成场景：返回错误行号/拼写建议或通过。",
        "parameters": {
            "type": "object",
            "properties": {"source": {"type": "string", "description": ".agx 源码字符串"}},
            "required": ["source"],
        },
    },
    {
        "name": "run_agx_vm",
        "description": ("运行时模式：跑 .agx 的 func _update(dt) N 帧，返回跨帧状态轨迹。"
                        "支持 while、可变变量、实体位置读写——编译期做不到的动态逻辑在这里跑。"
                        "适合验证后坐累积、仇恨、回合制、弹丸飞行等逐帧逻辑。"),
        "parameters": {
            "type": "object",
            "properties": {
                "source": {"type": "string", "description": ".agx 源码（与 path 二选一）"},
                "path": {"type": "string", "description": ".agx 文件路径（与 source 二选一）"},
                "frames": {"type": "integer", "description": "跑多少帧，默认 10"},
                "dt": {"type": "number", "description": "每帧时间步，默认 1/60"},
            },
        },
    },
    {
        "name": "agx_capabilities",
        "description": ("查询 .agx 引擎真实能力清单：支持的方法/对象属性/数学函数/语法/运算符/预算上限。"
                        "数据直接来自 Rust 编译器（单一数据源），不用猜或读文档。"
                        "AI 写 .agx 前先调这个，避免写出编译器不支持的写法。"),
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "run_agx_scripts",
        "description": ("执行 .agx 里 call \"x.py\"::func 绑定的 Python 脚本（互操作出口）——"
                        "复杂逻辑用 Python 兜底。传编译结果的 scripts 数组。"),
        "parameters": {
            "type": "object",
            "properties": {
                "scripts": {"type": "array", "description": "compile_agx 返回的 scripts 数组"},
                "at_time": {"type": "number", "description": "只执行 t<=该时刻的脚本；省略执行全部"},
            },
            "required": ["scripts"],
        },
    },
    {
        "name": "compile_scene",
        "description": ("声明式场景编译：AI 只写意图（subject/mood/shot/height/quality），"
                        "编译器展开成完整引擎场景 + 执行计划 + 成本预估，并在编译期做体检——"
                        "错误在渲染前拦下，不让 AI 摆弄 67 个裸参数。"
                        "mood/shot 支持中英文（'夜景'/'closeup'）；不确定 subject 就先 search。"
                        "execute=true 会真正渲染/出片；默认只返回计划供确认。"),
        "parameters": {
            "type": "object",
            "properties": {
                "spec": {
                    "type": "object",
                    "description": "声明式意图：{agix:'1'|'2', name, subject, intent:{mood,shot,height,fill}, constraints:{quality,frames}}。agix 是格式版本声明，省略时按结构自动补",
                },
                "agix_file": {"type": "string", "description": "从 agix/<name>.agix 读取意图（传了就优先于 spec 参数）"},
                "variant": {"type": "string", "description": "v2 多变体时指定渲染哪个；默认第一个"},
                "execute": {"type": "boolean", "description": "true 则把编译结果装进当前场景并渲染/出片；默认 false 只给计划"},
                "deliver": {"type": "string", "description": "execute 时交付形式：image（默认）或 video"},
                "include_image": {"type": "boolean", "description": "execute 时是否返回图片，默认 false 省上下文"},
            },
            "required": ["spec"],
        },
    },
    {
        "name": "search",
        "description": ("检索引擎内信息：资产、场景、已知坑。不确定该用什么模型/场景、"
                        "或遇到莫名问题时先搜。结果只给摘要 + 为什么匹配 + next 精确工具；"
                        "搜不到会明确返回 found=false 并给降级路径，不会让 AI 猜。"
                        "新增资产/场景/坑数据后自动生效，无需改代码。"),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "自然语言关键词，如 '夜景 地标'、'裁切'、'release'"},
                "kind": {"type": "string", "description": "可选过滤：asset / scene / pitfall"},
                "limit": {"type": "integer", "description": "最多返回条数，默认 8"},
                "force_refresh": {"type": "boolean", "description": "true 强制重建索引（新增文件通常自动失效缓存，不需这个）"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "list_capabilities",
        "description": "列出引擎能力：形状、场景参数、视觉预设、模型、实体上限，以及推荐工作流和相机配方。建场景前先看。brief=true 只给最小可用集省上下文。",
        "parameters": {"type": "object", "properties": {
            "brief": {"type": "boolean", "description": "true 只返回高频字段与预设名，省略 1840 字符的完整 scene_fields（默认 false）"},
            "field": {"type": "string", "description": "只查一个场景字段的元数据（类型/合法值/范围/默认值/说明），如 post.tone_mapper。设值前查这个，不用吞全量 field 表"},
        }},
    },
    {
        "name": "new_scene",
        "description": "创建新场景（默认含地面）。preset 选视觉基调：mist-mountain/sunset/night/studio。",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "场景名"},
                "preset": {"type": "string", "enum": list(PRESETS), "description": "视觉预设"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "set_scene",
        "description": "设置场景级参数（点分路径），如 camera.distance / fog.density / post.bloom_intensity。",
        "parameters": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "enum": list(SCENE_FIELDS)},
                "value": {},
            },
            "required": ["key", "value"],
        },
    },
    {
        "name": "add_entity",
        "description": "添加实体。shape: plane/cube/sphere/cylinder/cone/torus；radius/height 控柱锥尺寸；emissive>0 触发 bloom；glass>0 启用屏幕空间折射玻璃（参数在 post.glass_*）。",
        "parameters": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "唯一 id"},
                "shape": {"type": "string", "enum": list(SHAPES)},
                "position": {"type": "array", "items": {"type": "number"}, "description": "[x,y,z]"},
                "scale": {"type": "array", "items": {"type": "number"}},
                "color": {"type": "array", "items": {"type": "number"}, "description": "[r,g,b] 0~1"},
                "metallic": {"type": "number"},
                "roughness": {"type": "number"},
                "emissive": {"type": "number"},
                "spin": {"type": "number"},
                "glass": {"type": "number", "description": "玻璃折射厚度权重，0=普通材质"},
                "size": {"type": "number", "description": "plane 半边长"},
                "radius": {"type": "number", "description": "sphere/cylinder/cone 半径"},
                "height": {"type": "number", "description": "cylinder/cone 高度（默认 2）"},
            },
            "required": ["id", "shape"],
        },
    },
    {
        "name": "add_component",
        "description": ("给实体挂组件——真生效，不是死元数据。引擎在加载时把组件展开成场景级"
                        "粒子/光源，位置缺省继承宿主实体。type=light 加发光（color/radius/intensity）；"
                        "type=emitter 加粒子发射器（count/lifetime/speed/color 等）。"
                        "挂完用 reflect(entity_id) 能看见组件。"),
        "parameters": {
            "type": "object",
            "properties": {
                "entity_id": {"type": "string", "description": "宿主实体 id"},
                "type": {"type": "string", "enum": ["light", "emitter"], "description": "组件类型"},
                "params": {"type": "object", "description": "组件参数；light: color/radius/intensity；emitter: count/lifetime/speed/direction/color/size 等"},
            },
            "required": ["entity_id", "type"],
        },
    },
    {
        "name": "add_model",
        "description": "加载 glTF PBR 模型（真实纹理/法线/金属度）。model 用内置名字或自定义 .gltf/.glb 路径——引擎原生支持 GLB 二进制与内嵌贴图，无需拆包。陌生模型先用 asset_info 查尺寸算 scale。",
        "parameters": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "model": {"type": "string", "description": "内置名字，或 .gltf / .glb 路径"},
                "position": {"type": "array", "items": {"type": "number"}},
                "scale": {"type": "array", "items": {"type": "number"}},
                "spin": {"type": "number"},
                "rotation": {"type": "array", "items": {"type": "number"}, "description": "欧拉角度 [x,y,z]，不传则用模型预设"},
            },
            "required": ["id", "model"],
        },
    },
    {
        "name": "add_light",
        "description": (
            "加点光源（延迟渲染架构：加光源不重画几何体，最多 4 个）。"
            "适合让发光水晶真正照亮周围物体，或做局部色光。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "position": {"type": "array", "items": {"type": "number"}, "description": "[x,y,z]"},
                "color": {"type": "array", "items": {"type": "number"}, "description": "[r,g,b] 0~1"},
                "radius": {"type": "number", "description": "影响半径，默认 8"},
                "intensity": {"type": "number", "description": "强度，默认 8"},
            },
            "required": ["position"],
        },
    },
    {
        "name": "sky_presets",
        "description": (
            "列出程序化天空预设：clear-noon/golden-hour/blue-hour/starry-night/full-day-cycle。"
            "含大气渐变、云层、星空、太阳月亮；日夜循环会自动同步方向光与雾色。"
        ),
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "apply_sky_preset",
        "description": (
            "一键套用程序化天空（含日夜循环）。full-day-cycle 让天色在 5 秒内从黎明走到夜晚，"
            "做演示视频前用 render(time=0/2.5/5) 抽查三个时段。自动快照可 undo。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "enum": list(SKY_PRESETS), "description": "sky_presets 列出的预设名"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "particle_presets",
        "description": "列出粒子预设：fireflies/embers/snowfall/dust-motes/energy-rain。粒子按时间确定性求值，视频逐帧连续。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "apply_particle_preset",
        "description": "一键往场景加一个粒子发射器，可按 id/count/position/color 等整轨覆盖。自动快照可 undo。",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "enum": list(PARTICLE_PRESETS), "description": "particle_presets 列出的预设名"},
                "id": {"type": "string", "description": "发射器 id，默认用预设名"},
                "overrides": {"type": "object", "description": "如 {'position': [0,1,0], 'count': 400, 'color': [2,1,0]}"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "add_particles",
        "description": (
            "直接添加粒子发射器（比预设更可控）：position/direction/spread 定发射位置与锥角，"
            "gravity/wind/turbulence 定运动，size/size_end+color/color_end 定生命周期外观，"
            "kind 0=软光点 1=火星 2=烟雾 3=星芒。单发射器最多 1024 粒，全场 4096 粒。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "position": {"type": "array", "items": {"type": "number"}},
                "direction": {"type": "array", "items": {"type": "number"}},
                "count": {"type": "integer"},
                "lifetime": {"type": "number"},
                "speed": {"type": "number"},
                "spread": {"type": "number"},
                "gravity": {"type": "number"},
                "wind": {"type": "array", "items": {"type": "number"}},
                "size": {"type": "number"},
                "size_end": {"type": "number"},
                "color": {"type": "array", "items": {"type": "number"}},
                "color_end": {"type": "array", "items": {"type": "number"}},
                "intensity": {"type": "number"},
                "kind": {"type": "integer", "enum": [0, 1, 2, 3]},
                "turbulence": {"type": "number"},
            },
            "required": ["id"],
        },
    },
    {
        "name": "asset_info",
        "description": (
            "读取 .gltf/.glb 的几何自描述：包围盒、高度、三角形数、贴图数与建议缩放。"
            "AI 加陌生模型前先查这个，不用人肉猜 MODEL_SCALES。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "模型相对项目根的路径，或内置模型名"},
                "target_height": {"type": "number", "description": "期望在场景中的高度，给出 suggested_scale"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "match_model",
        "description": (
            "判断模型与当前场景是否匹配（'这个游戏跟这个模型是不是一套的'）："
            "尺度比例、面数预算、轴向、材质风格信号（PBR/纯色/透明）、场景剩余 slot。"
            "返回 fit 评分与可执行建议。先 inspect_model 再 match_model。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "模型路径或内置名"},
                "intended_height": {"type": "number", "description": "打算让它在场景里多高，默认按场景主体尺度估计"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "inspect_model",
        "description": (
            "模型体检：AI 不建模，但要知道模型哪里有问题、与引擎是否兼容。"
            "静态查轴向/尺度/原点/UV/法线/退化面/非流形/扩展/贴图引用/面数预算，"
            "再真正 load + render 验证引擎能否渲染，输出 verdict 与可执行修复建议。"
            "导入 Tripo/Meshy 等 AI 生成模型前先跑这个。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "模型路径或内置模型名"},
                "render_check": {"type": "boolean", "description": "true 则真正渲染一帧验证（默认 true）"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "frame_subject",
        "description": (
            "按主体包围盒自动取景：给定实体 id（或模型路径 + scale），反推 camera.distance/height/"
            "target_y/fov 让主体完整入画。解决'模型加载成功但太小/被裁切'——AI 不用手猜相机数。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "entity_id": {"type": "string", "description": "当前场景中已放置的实体 id"},
                "model": {"type": "string", "description": "模型路径或内置名（不传 entity_id 时用）"},
                "scale": {"type": "number", "description": "统一缩放（不传 entity_id 时用）"},
                "fill": {"type": "number", "description": "主体占画面高度比例 0~1，默认 0.8"},
                "fov": {"type": "number", "description": "垂直视角，默认 45"},
                "apply": {"type": "boolean", "description": "true 直接写进当前场景（可 undo）；默认只返回建议"},
            },
        },
    },
    {
        "name": "fog_presets",
        "description": "列出体积雾语义预设（AI 不用推 density/falloff/g 裸参数，一句预设名得成品雾效）。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "apply_fog_preset",
        "description": "一键套用体积雾预设（none/morning_mist/god_rays/night_fog/deep_forest）。自动快照可 undo。",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "fog_presets 列出的预设名"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "scene_templates",
        "description": "列出内置完整场景模板（比 preset 更进一步：含相机/实体/光源，一键得到可渲染的成品场景）。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "load_template",
        "description": "加载一个完整场景模板作为当前场景。会替换当前场景（旧场景仍可 undo 回退）。",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "scene_templates 列出的模板名"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "camera_path_presets",
        "description": "列出电影运镜预设（arc_reveal/dolly_in/crane_up/orbit_hero/hold_push），含时长与通道含义。做演示视频前先看。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "apply_camera_path",
        "description": (
            "一键给场景装运镜轨道：选预设名，可整轨平移 yaw/distance/height/target_y/fov 或改 duration/loop。"
            "引擎按 render(time) 或视频逐帧自动求值；自动快照可 undo。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "camera_path_presets 列出的预设名"},
                "overrides": {"type": "object", "description": "如 {'distance': -2, 'duration': 4.0, 'loop': true}"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "describe_camera_path",
        "description": "检查当前运镜轨道：返回关键帧表、采样点、俯视轨迹 SVG。用 render(time=...) 抽查首中尾帧。",
        "parameters": {
            "type": "object",
            "properties": {
                "samples": {"type": "integer", "description": "采样点数，默认 8"},
                "time": {"type": "number", "description": "可选：给出该时刻的相机值"},
            },
        },
    },
    {
        "name": "patch_scene",
        "description": (
            "批量原子修改场景：一次设置多字段+加实体/模型/灯+删实体。"
            "全部成功才生效，失败则场景不变。改前自动快照，可用 undo 回退。"
            "render 返回的 suggested_patch 可直接传给本工具。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "set": {"type": "object", "description": "字段路径→值，如 {'camera.distance': 4.5}"},
                "add_entities": {"type": "array", "items": {"type": "object"}, "description": "实体列表（含可选 model 字段）"},
                "add_lights": {"type": "array", "items": {"type": "object"}, "description": "点光源列表"},
                "remove_ids": {"type": "array", "items": {"type": "string"}, "description": "要删除的实体 id"},
                "camera_recipe": {"type": "string", "description": "套用相机配方（set 可覆盖）"},
                "camera_path_preset": {"type": "string", "description": "套用运镜预设（在 set 之前）"},
                "camera_path": {"type": "array", "items": {"type": "object"}, "description": "直接给关键帧数组，优先于预设"},
                "camera_path_overrides": {"type": "object", "description": "预设整轨覆盖项"},
                "sky_preset": {"type": "string", "enum": list(SKY_PRESETS), "description": "一键套用程序化天空（set 可继续覆盖单项）"},
                "particle_preset": {"type": "string", "enum": list(PARTICLE_PRESETS), "description": "按预设加一个粒子发射器"},
                "particle_id": {"type": "string", "description": "粒子预设生成的发射器 id"},
                "particle_overrides": {"type": "object", "description": "粒子预设的字段覆盖"},
                "add_particles": {"type": "array", "items": {"type": "object"}, "description": "直接添加粒子发射器列表"},
            },
        },
    },
    {
        "name": "undo",
        "description": "撤销上一次场景变更（恢复到变更前快照）。可连续调用回到更早状态，最多回溯 32 步。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "remove_entity",
        "description": "按 id 删除实体。",
        "parameters": {
            "type": "object",
            "properties": {"id": {"type": "string"}},
            "required": ["id"],
        },
    },
    {
        "name": "validate",
        "description": "校验场景能否被引擎渲染。返回问题列表，passed=true 表示通过。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "scene_doctor",
        "description": ("场景语义体检（渲染前）：查相机穿模、实体埋地、点光源够不到主体、主体出画/过小、"
                        "面数超预算、雾色与昼夜基调冲突。和 validate（结构合法性）互补，"
                        "和 diagnose（渲染后像素统计）互补。输出 verdict + findings + 可执行修复。"),
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "render",
        "description": (
            "关键工具：渲染当前场景，返回画面本身（image content，可直接看图）+ 构图诊断与调参建议。"
            "别只凭数字想象画面——先看图，再按 suggestions 改。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "项目名（英文，用于目录）"},
                "time": {"type": "number", "description": "动画时间参数，默认 1.5"},
                "include_image": {"type": "boolean", "description": "是否附渲染图，默认 true；无视觉能力的客户端可设 false 省流量"},
                "preview": {"type": "object", "description": "临时 patch（同 patch_scene 格式）：只用于本次渲染，不改当前场景。A/B 测试用"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "scene_state",
        "description": "返回当前场景完整 JSON 与渲染历史。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "visual_probe",
        "description": ("区域级视觉断言（v5.7）：对渲染 PNG 的指定区域采样，返回颜色/亮度方差、"
                        "主色、是否纯色，并能断言期望。AI 渲染后用它机器化验证画面——"
                        "全图 STATS_JSON 抓不到「某个面纯色」这类 bug（如砖块正面退化）。"
                        "region=[x,y,w,h] 归一化 0~1；png 可传 render 返回的路径，"
                        "或 name=项目名自动取 projects/<name>/render.png。"
                        "v5.8 自动定位：传 entity_id + scene，工具从场景几何算出该实体的屏幕区域，"
                        "AI 不用再猜坐标。"),
        "parameters": {"type": "object", "properties": {
            "png": {"type": "string", "description": "PNG 路径；不传则用 name 拼 projects/<name>/render.png"},
            "name": {"type": "string", "description": "项目名（render 时用的 name），用于定位 PNG"},
            "region": {"type": "array", "items": {"type": "number"},
                       "description": "[x,y,w,h] 归一化区域，左上为原点，如 [0.35,0.3,0.15,0.4]"},
            "entity_id": {"type": "string", "description": "自动定位：要检查的实体 id（替代 region）"},
            "scene": {"type": "object", "description": "自动定位用的场景 JSON；不传用当前场景"},
            "shrink": {"type": "number", "description": "自动定位时边缘收缩比例，默认 0.15"},
            "expect": {"type": "object", "description": "可选断言：min_chroma（色度下限，抓灰面退化，最关键）/ min_variance / max_variance / not_flat / mean_rgb_near + tolerance / min_dominant_ratio"},
        }, "required": []},
    },
    {
        "name": "set_entity",
        "description": ("改已有实体的字段（人/AI 对等）：set_entity(id, set={position:[x,y,z], material:'brick', "
                        "recipe:'noise', recipe_hue1:200, ...})。字段路径支持 'scale.0' 这种索引写法。"
                        "自动快照可 undo。改完 render 看效果。"),
        "parameters": {"type": "object", "properties": {
            "id": {"type": "string", "description": "实体 id"},
            "set": {"type": "object", "description": "字段→新值，如 {position:[1,2,3], recipe_hue1:200, 'scale.0':2}"},
        }, "required": ["id", "set"]},
    },
    {
        "name": "field_info",
        "description": ("查场景字段元数据：类型、合法值、默认值、说明。AI 自查能力用——"
                        "如 field_info(\"entity.material\") 看材质合法值，"
                        "field_info(\"post.pass_order\") 看后处理链合法项。未知字段给拼写建议。"),
        "parameters": {"type": "object", "properties": {
            "key": {"type": "string", "description": "字段名，如 entity.material / post.pass_order / fog.density"},
        }, "required": ["key"]},
    },
    {
        "name": "verify_visuals",
        "description": ("材质视觉契约体检（v5.9）：渲染后一条命令全场景体检。内置每种 material 的"
                        "视觉指纹（brick 偏红/wood 暖棕/marble 偏冷有纹理/terrazzo 高方差彩点），"
                        "自动定位每个实体、采样、比对——AI 不用知道该断言什么就能抓到"
                        "「材质退化成纯灰」这类 bug（v5.6 brick 正面）。传 scene + png。"),
        "parameters": {"type": "object", "properties": {
            "png": {"type": "string", "description": "渲染 PNG 路径（render 返回的 png 字段）"},
            "scene": {"type": "object", "description": "场景 JSON；不传用当前场景"},
            "shrink": {"type": "number", "description": "实体区域边缘收缩，默认 0.15"},
        }, "required": ["png"]},
    },
    {
        "name": "reflect",
        "description": ("运行时反射自查：schema 从 Rust 结构体源码抽取（不是手抄的第二份表），"
                        "返回当前场景每个实体的真实字段、类型、当前值；"
                        "scene JSON 里有但引擎不认的字段会报 dead_metadata_warning。"
                        "AI 不确定实体有什么能改时先调这个，别猜。"),
        "parameters": {"type": "object", "properties": {
            "entity_id": {"type": "string", "description": "只反射这个 id 的实体；不传则反射整个场景"},
            "schema_only": {"type": "boolean", "description": "true 只返回字段 schema（不读当前值），默认 false"},
        }},
    },
    {
        "name": "save_scene",
        "description": "把当前场景存到 projects/saved/<name>.json，AI 跨会话续工作用。不传 name 用场景自带名字。",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "存档名（英文，安全字符）"},
            "overwrite": {"type": "boolean", "description": "同名时是否覆盖，默认 false 防误覆盖"},
        }},
    },
    {
        "name": "load_scene",
        "description": "从存档恢复场景到当前会话（旧场景进 undo 栈可回退）。也可传任意 .json 场景路径。",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "save_scene 存的存档名，或 .json 路径"},
        }, "required": ["name"]},
    },
    {
        "name": "list_scenes",
        "description": "列出所有已保存的场景存档（名字、大小、实体数、保存时间），不加载。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "launch_window",
        "description": "在当前场景启动原生窗口（交互验收）。返回进程信息；窗口需用户自己看。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "package",
        "description": "把当前场景打包成 macOS dmg（含场景资源，双击进窗口模式）。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "composer_presets",
        "description": ("发现型：列出可用的场景编排器及其参数摘要（风格化小镇 / 写实展厅）。"
                        "只给名字+用途+可选参数名，**不返回资产清单**——"
                        "要找具体模型先 search(query, kind='asset')，按需发现，别一口吞全量。"
                        "composition 前先调这个确认编排器与参数。"),
        "parameters": {"type": "object", "properties": {
            "composer": {"type": "string", "description": "可选：只看一个编排器的详情"},
        }},
    },
    {
        "name": "compose_scene",
        "description": ("用编排器一条命令生成完整场景（含灯光/运镜），写盘并载入为当前场景。"
                        "先 composer_presets() 看参数、search(kind='asset') 按需找资产；"
                        "本工具只收少量意图参数，资产选择由编排器内部规则完成。"
                        "生成后接 verify_video() 验运镜、render_video() 出片。"),
        "parameters": {
            "type": "object",
            "properties": {
                "composer": {"type": "string", "description": "编排器名：town（风格化小镇）/ gallery（写实展厅）"},
                "mood": {"type": "string", "description": "gallery 专用：noir/atelier/sunset（省略则 noir）。用 composer_presets 查"},
                "seed": {"type": "integer", "description": "随机种子，默认 42（同 seed 可复现）"},
                "houses": {"type": "integer", "description": "town 专用：房屋数量，默认 12"},
                "trees": {"type": "integer", "description": "town 专用：树木数量，默认 14"},
                "name": {"type": "string", "description": "输出场景名，省略则自动生成"},
            },
            "required": ["composer"],
        },
    },
]


def rpc_result(id_value: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_value, "result": result}


def rpc_error(id_value: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_value, "error": {"code": code, "message": message}}


def _ensure_scene() -> dict[str, Any] | None:
    global _current
    if _current is None:
        _current = blank_scene("untitled")
    return _current


def _find_bin() -> Path:
    """优先 release，退回 debug。"""
    if RENDER_BIN.exists():
        return RENDER_BIN
    debug = ROOT / "target" / "debug" / "native-engine"
    return debug if debug.exists() else RENDER_BIN


def _validate_tool_args(name: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """统一参数契约校验——AI-first 的关键防线。

    MCP 客户端会按 schema 校验，但 Python 直调（AI 常见用法）会绕过。
    历史上这里缺参直接 KeyError 崩溃、传错参数结构静默成功，
    AI 拿到"成功"却什么都没改。现在所有工具统一在这里拦截：
      - 缺必填 → 明确列出缺哪个 + 正确调用示例
      - 未知参数 → 列出可用参数 + 最相近建议（帮 AI 纠正 patch_scene 传 path 而非 set）
      - enum 非法 → 列出合法值
    返回 None = 校验通过；返回 dict = 结构化错误（可直接回给 AI）。
    """
    spec = next((t for t in TOOLS if t["name"] == name), None)
    if spec is None:
        return None  # 未知工具由 handle_tool 末尾处理
    params = spec.get("parameters") or {}
    props = params.get("properties") or {}
    required = params.get("required") or []

    if not isinstance(args, dict):
        return {"ok": False, "error": f"{name} 的参数必须是对象，收到 {type(args).__name__}",
                "next": f"用 {{}} 调用无参工具，或按 {list(props)} 给参数"}

    # 少数工具的必填项是"二选一"（schema 的 required 表达不了互斥）
    alternatives = {
        "compile_scene": ("spec", "agix_file"),  # 直接给 spec 或引用已保存的 .agix
    }.get(name, ())

    missing = [k for k in required if k not in args and k not in alternatives]
    if alternatives and not any(k in args for k in alternatives):
        missing.append(f"{alternatives[0]} 或 {alternatives[1]}")
    if missing:
        example = {k: (props[k].get("example") or _example_value(k, props[k])) for k in required}
        return {"ok": False, "error": f"{name} 缺少必填参数: {missing}",
                "required": required, "example": example,
                "next": f"按 example 补齐后重试；可用参数: {list(props)}"}

    unknown = [k for k in args if k not in props]
    if unknown:
        # 语义别名：AI 常把"设置字段"写成 path/key/field，实际工具用 set:{字段:值}
        aliases = {"patch_scene": {"path": "set", "key": "set", "field": "set",
                                   "fields": "set", "value": "set"},
                   "set_scene": {"path": "key"}}.get(name, {})
        hints = []
        for k in unknown:
            suggest = aliases.get(k) or _closest(k, list(props))
            hints.append(f"{k} → {suggest}" if suggest else k)
        return {"ok": False, "error": f"{name} 收到未知参数: {unknown}",
                "available": list(props),
                "next": (f"改用建议的参数名: {'; '.join(hints)}；注意 set 是对象 {{字段: 值}}"
                         if any('→' in h for h in hints) else f"只用这些参数: {list(props)}")}

    for k, v in args.items():
        enum = (props.get(k) or {}).get("enum")
        if enum and v not in enum:
            return {"ok": False, "error": f"{name}.{k} 的值 {v!r} 不在允许范围",
                    "allowed": enum,
                    "next": f"从 allowed 里选一个；不确定可先调 *_presets() / list_capabilities() 查"}
    return None


def _example_value(key: str, prop: dict[str, Any]) -> Any:
    """从 schema 推一个可用的示例值——AI 照抄就能跑通。"""
    t = prop.get("type")
    if "enum" in prop:
        return prop["enum"][0]
    if t == "string":
        return "name" if key in ("id", "name") else "value"
    if t == "integer":
        return 1
    if t == "number":
        return 1.0
    if t == "boolean":
        return True
    if t == "array":
        return []
    if t == "object":
        return {}
    return None


def _closest(word: str, candidates: list[str]) -> str | None:
    """最相近参数名（简单编辑距离）——把 path 猜成 set 这类错误给个台阶。"""
    import difflib
    matches = difflib.get_close_matches(word, candidates, n=1, cutoff=0.5)
    return matches[0] if matches else None


def handle_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    global _current, _history, _last_diagnosis, _undo_stack, _guide_session

    # 统一契约校验：缺参/未知参数/enum 非法都在入口拦下，不让 AI 拿到假成功或崩溃
    problem = _validate_tool_args(name, args)
    if problem:
        return problem

    if name in ("guide_start", "guide_answer"):
        from guide import Guide
        if name == "guide_start":
            _guide_session = Guide(initial_brief=args.get("initial_brief") or None)
            q = _guide_session.next_question()
            if q is None:
                return {"ok": True, "status": "done", "brief": _guide_session.brief(),
                        "hint": "用户已给想法，直接用 make_game"}
            return {"ok": True, "status": "asking", "question": q,
                    "hint": "把 question.ask + options 展示给用户，取其一个 option.id 调 guide_answer"}
        if _guide_session is None:
            return {"ok": False, "error": "没有进行中的引导对话",
                    "next": "先调用 guide_start"}
        r = _guide_session.answer(str(args.get("answer", "")))
        q = _guide_session.next_question()
        out = dict(r)
        if q is not None:
            out["next_question"] = q
        else:
            out["status"] = "done"
            out["brief"] = _guide_session.brief()
            out["suggested_genes"] = _guide_session.spec().get("suggested_genes", [])
            out["next"] = "把 brief 交给 game_maker.make_game；suggested_genes 可给 gene_compose 参考"
        return out

    if name == "impact_query":
        # v9.2: 和 dev_loop 共用同一张依赖图——改前问影响面，改后 dev_loop 验，
        # 两边判断同源，不会"AI 以为只改了一处、实际漏测一片"。
        import impact as _impact
        changed = args.get("changed", [])
        if not isinstance(changed, list) or not changed:
            return {"ok": False, "error": "changed 必须是非空文件路径数组",
                    "next": 'impact_query(changed=["tools/gene.py"])'}
        result = _impact.impacted(_impact.build_graph(), changed,
                                  include_indirect=not bool(args.get("direct_only", False)))
        result["ok"] = True
        result["hint"] = ("把 tests 里的名字作为自检目标；hubs_trimmed 是枢纽节点"
                          "（改动影响其契约时单独跑对应契约测试）")
        return result

    if name in ("save_agix", "load_agix", "list_agix", "validate_agix"):
        if name == "save_agix":
            return save_agix(args.get("name", ""), args.get("spec"),
                             overwrite=bool(args.get("overwrite", True)))
        if name == "load_agix":
            return load_agix(args.get("name", ""))
        if name == "list_agix":
            return list_agix()
        return validate_agix(args.get("spec") or {})

    if name in ("compile_agx", "load_agx", "validate_agx", "run_agx_scripts", "agx_capabilities", "run_agx_vm"):
        if name == "agx_capabilities":
            return agx_bridge.capabilities()
        if name == "run_agx_vm":
            return agx_bridge.run_vm(source=args.get("source"), path=args.get("path"),
                                     frames=int(args.get("frames", 10)),
                                     dt=float(args.get("dt", 1.0/60.0)))
        if name == "compile_agx":
            src = args.get("source")
            if src:
                r = agx_bridge.compile_source(src)
                if r.pop("_cached", False):
                    r["cached"] = True  # 缓存命中，几乎零耗时
                return r
            if args.get("path"):
                return agx_bridge.compile(args["path"])
            return {"ok": False, "error": "compile_agx 需要 source 或 path",
                    "next": "传 .agx 源码字符串，或文件路径"}
        if name == "load_agx":
            return agx_bridge.load(args.get("path", ""))
        if name == "validate_agx":
            r = agx_bridge.compile_source(args.get("source", ""))
            # 校验只回结论，不回整场景（省上下文）
            if r.get("ok"):
                return {"ok": True, "valid": True, "warnings": r.get("warnings", []),
                        "scripts": len(r.get("scripts", [])), "next": "compile_agx 生成场景"}
            return r
        return {"ok": True, "results": agx_bridge.run_scripts(
            args.get("scripts", []), at_time=args.get("at_time"))}

    if name == "compile_scene":
        spec_arg = args.get("spec") or {}
        if args.get("agix_file"):
            loaded = load_agix(args["agix_file"])
            if not loaded.get("ok"):
                return loaded  # 带 ok=false + next
            spec_arg = loaded["spec"]
        try:
            out = compile_auto(spec_arg)
        except ValueError as exc:
            return {"ok": False, "error": str(exc),
                    "next": "mood/shot 用 list_capabilities(brief=true).vocab 查；subject 用 search(query) 查"}
        if not args.get("execute"):
            # v2 内部靠 _scene 执行，但绝不回传 AI（变体多了会撑爆上下文）
            if out.get("version") == 2:
                for v in out["variants"].values():
                    v.pop("_scene", None)
            out["next"] = "确认计划后 compile_scene(spec, execute=true) 真正渲染"
            return out
        # execute：v1 直接取 scene；v2 取指定变体（默认第一个）。
        # 多分镜合成尚未实现——只渲染单个变体，并在返回里明确说明。
        if out.get("version") == 2:
            vname = args.get("variant") or next(iter(out["variants"]), None)
            if vname not in out["variants"]:
                return {"ok": False, **out, "error": f"变体 '{vname}' 不存在",
                        "next": f"可选 {list(out['variants'])}"}
            chosen = out["variants"][vname]
            scene = chosen.get("scene") or chosen.get("_scene")
            estimate, name_used = chosen["estimate"], vname
            out["executed_variant"] = vname
            if len(out.get("timeline", [])) > 1:
                out["warning"] = "v2 timeline 有多段分镜；当前只渲染所选变体，多段合成未实现"
        else:
            scene, estimate, name_used = out["scene"], out["estimate"], out["spec"].get("name", "compiled")
        # 把编译好的场景装进会话，走既有 render / render_video
        _snapshot()
        _current = scene
        _history = []
        _last_diagnosis = None
        deliver = args.get("deliver", "image")
        if deliver == "video":
            cam = _current.get("camera", {})
            if not cam.get("path"):
                return {"ok": False, **out, "error": "编译结果没有 camera.path",
                        "next": "spec.intent.shot 用带轨道的预设（hero/closeup/orbit 等）"}
            video = handle_tool("render_video", {
                "name": name_used,
                "frames": estimate["frames"], "fps": estimate["fps"],
                "width": estimate["width"], "height": estimate["height"],
                "verify": False,  # 编译期已用 scene_doctor 体检过
            })
            if not video.get("ok"):
                return {"ok": False, **out, "error": video.get("error"), "next": video.get("next", "")}
            out["video"] = {k: video.get(k) for k in ("mp4", "size_mb", "duration_s", "verdict", "frame_check")}
            out["next"] = f"MP4 已生成：{video.get('mp4')}"
        else:
            r = handle_tool("render", {"name": name_used,
                                       "include_image": bool(args.get("include_image", False))})
            if not r.get("ok"):
                return {"ok": False, **out, "error": r.get("error")}
            out["render"] = {"stats": r.get("stats"), "diagnosis": r.get("diagnosis")}
            out["next"] = "看图确认；或 compile_scene(spec, execute=true, deliver='video') 出片"
        if out.get("version") == 2:
            for v in out["variants"].values():
                v.pop("_scene", None)
        return out

    if name == "render_video":
        import shutil
        import tempfile

        if not _current:
            return {"ok": False, "error": "当前没有场景", "next": "先 new_scene 或 load_scene"}
        cam = _current.get("camera", {})
        if not cam.get("path"):
            return {"ok": False, "error": "场景没有 camera.path，无法出片",
                    "next": "apply_camera_path(name) 装轨道；camera_path_presets() 列可用预设"}
        script = ROOT / "tools" / "render_video.py"
        if not RENDER_BIN.exists():
            return {"ok": False, "error": f"渲染器未编译: {RENDER_BIN}",
                    "next": "cargo build --release 后重试"}
        if not shutil.which("ffmpeg"):
            return {"ok": False, "error": "系统缺 ffmpeg，无法编码 MP4",
                    "next": "安装 ffmpeg（brew install ffmpeg）后重试"}

        vname = args.get("name", "video")
        frames = int(args.get("frames", 96))
        fps = int(args.get("fps", 24))
        result: dict[str, Any] = {"ok": True, "name": vname, "frames": frames, "fps": fps}

        # 出片门禁：先几何验裁切，避免渲染 1 分钟才发现主体出画
        if args.get("verify", True):
            v = handle_tool("verify_video", {"samples": 9})
            if not v.get("ok"):
                return {"ok": False, "error": f"出片前验收失败: {v.get('error')}", "next": v.get("next", "")}
            result["video_check"] = {"verdict": v.get("verdict"), "bad_ratio": v.get("bad_ratio")}
            if v.get("verdict") == "cropped":
                if not args.get("auto_fix", True):
                    return {"ok": False, **result,
                            "error": f"运镜有 {len(v.get('bad_frames', []))}/9 帧裁切，拒绝出片",
                            "next": "verify_video(apply_fix=true) 一键修后再 render_video"}
                handle_tool("verify_video", {"samples": 9, "apply_fix": True})
                final = handle_tool("verify_video", {"samples": 9})
                result["video_check"] = {"verdict": final.get("verdict"),
                                         "bad_ratio": final.get("bad_ratio"),
                                         "before": result["video_check"]["bad_ratio"], "fixed": True}
                if final.get("verdict") != "pass":
                    return {"ok": False, **result, "error": "自动修复后仍有裁切",
                            "next": "describe_camera_path 看轨道；手动 patch_scene 调整关键帧"}

        project = PROJECTS / vname
        project.mkdir(parents=True, exist_ok=True)
        scene_path = project / "video_scene.json"
        scene_path.write_text(json.dumps(_current, ensure_ascii=False, indent=2), encoding="utf-8")
        out_path = ROOT / "output" / f"{vname}.mp4"
        out_path.parent.mkdir(parents=True, exist_ok=True)

        cmd = [sys.executable, str(script), str(scene_path), str(out_path),
               "--frames", str(frames), "--fps", str(fps),
               "--width", str(args.get("width", 960)), "--height", str(args.get("height", 540))]
        try:
            proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                                  timeout=max(180, frames * 3))
        except subprocess.TimeoutExpired:
            return {"ok": False, **result, "error": f"出片超时（{frames} 帧）",
                    "next": "减少 frames（如 48）后重试"}
        if proc.returncode != 0 or not out_path.exists():
            return {"ok": False, **result,
                    "error": f"出片失败: {(proc.stderr or proc.stdout)[-500:]}"}

        duration = frames / fps
        result.update({"mp4": str(out_path.relative_to(ROOT)),
                       "size_mb": round(out_path.stat().st_size / (1024 * 1024), 2),
                       "duration_s": round(duration, 2)})

        # 出片后质量抽查：首/中/尾黑帧。MP4 是最终产物，必须验成品而不是信渲染统计。
        if args.get("quality_check", True):
            import io
            from PIL import Image

            probes = []
            # 用 image2pipe 从 stdout 读 PNG，不落地临时文件：
            # 沙箱里 ffmpeg 写 /var/folders 下的临时目录会"成功但文件不存在"。
            # 末帧取倒数第二帧的时间戳：最后一帧的显示边界上 ffmpeg 可能输出 0 帧。
            last_t = max(0.0, (frames - 2) / fps)
            for label, t in (("first", 0.0), ("mid", duration / 2), ("last", last_t)):
                try:
                    r = subprocess.run(
                        ["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.3f}",
                         "-i", str(out_path), "-frames:v", "1", "-f", "image2pipe",
                         "-vcodec", "png", "-"],
                        capture_output=True, timeout=30,
                    )
                    im = Image.open(io.BytesIO(r.stdout)).convert("RGB")
                    px = list(im.resize((32, 18)).getdata())
                    luma = sum(0.2126 * rr + 0.7152 * gg + 0.0722 * bb for rr, gg, bb in px) / len(px)
                    probes.append({"frame": label, "luma": round(luma, 1), "black": luma < 5})
                except Exception as exc:
                    probes.append({"frame": label, "error": str(exc)[:80]})
            result["frame_check"] = probes
            if any(p.get("black") for p in probes):
                result["verdict"] = "black_frame"
                result["next"] = "有黑帧：检查 light/sky 与相机是否看向场景外"
            elif any("error" in p for p in probes):
                result["verdict"] = "unverified"
                result["next"] = "抽帧失败，无法确认成品质量；检查 ffmpeg 与视频文件"
            else:
                result["verdict"] = "pass"
        if "next" not in result:
            result["next"] = f"MP4 已生成：output/{vname}.mp4；save_scene 留档可复现"
        return result

    if name == "produce":
        # 任务级编排：把散落的原语串成一条可追溯的流水线。
        # 复用 handle_tool 本身而不是复制逻辑——工具行为只在一处定义。
        steps: list[dict[str, Any]] = []
        subject = args.get("subject", "")
        sname = args.get("name", "untitled")
        target_h = args.get("target_height")
        cam_preset = args.get("camera_path")
        want_verify = args.get("verify", True)
        want_save = args.get("save", True)
        trace: dict[str, Any] = {}

        def run(label: str, tool: str, params: dict[str, Any]) -> dict[str, Any] | None:
            r = handle_tool(tool, params)
            ok = bool(r.get("ok"))
            entry = {"step": label, "tool": tool, "ok": ok}
            if not ok:
                entry["error"] = r.get("error", "未知错误")
                entry["next"] = r.get("next", "")
            steps.append(entry)
            if not ok:
                trace["failed_at"] = label
            return r if ok else None

        # 1) 建场景
        if not run("建场景", "new_scene", {"name": sname, "preset": args.get("preset", "mist-mountain")}):
            return {"ok": False, **trace, "trace": steps, "next": "检查 preset 名是否合法：list_capabilities(brief=true).presets"}

        # 2) 查资产尺寸（AI 不再手猜 scale）
        info = run("查资产尺寸", "asset_info", {"path": subject, **({"target_height": target_h} if target_h else {})})
        if info is None:
            return {"ok": False, **trace, "trace": steps, "next": "subject 用内置名或存在的 .glb/.gltf 路径；asset_info(path) 可单独排查"}

        if target_h:
            scale = float(info.get("suggested_scale") or 1.0)
        elif subject in MODELS:
            scale = float(MODEL_SCALES.get(subject, 1.0))
        else:
            h = float(info.get("height") or 0.0)
            scale = round(2.0 / h, 6) if h > 1e-6 else 1.0  # 无注册表时按 2 单位摆件高
        trace["scale"] = scale
        trace["model_height"] = info.get("height")

        # 3) 加载主体
        if not run("加载主体", "add_model", {"id": "subject", "model": subject, "scale": [scale] * 3}):
            return {"ok": False, **trace, "trace": steps}

        # 4) 按包围盒取景（解决"加载了但看不见"）
        framed = run("自动取景", "frame_subject", {"entity_id": "subject", "apply": True,
                                                **({"fill": 0.78} if cam_preset else {})})
        if framed is None:
            return {"ok": False, **trace, "trace": steps}
        trace["camera_patch"] = framed.get("patch")

        # 5) 装运镜（可选）
        if cam_preset:
            if not run("装运镜", "apply_camera_path", {"name": cam_preset}):
                return {"ok": False, **trace, "trace": steps,
                        "next": "camera_path_presets() 列出可用预设名"}

            # 6) 裁切验收 + 自动修（可选，这里正是上一轮新增但 AI 看不见的能力）
            if want_verify:
                first = run("运镜验收", "verify_video", {"samples": 9})
                if first is None:
                    return {"ok": False, **trace, "trace": steps}
                trace["video_check"] = {
                    "verdict": first.get("verdict"), "bad_ratio": first.get("bad_ratio"),
                    "bad_frames": len(first.get("bad_frames", [])),
                }
                if first.get("verdict") == "cropped":
                    run("自动修裁切", "verify_video", {"samples": 9, "apply_fix": True})
                    final = run("复验", "verify_video", {"samples": 9})
                    if final:
                        trace["video_check"] = {
                            "verdict": final.get("verdict"), "bad_ratio": final.get("bad_ratio"),
                            "before": trace["video_check"]["bad_ratio"], "fixed": True,
                        }

        # 7) 校验 + 渲染
        checked = run("场景校验", "validate", {})
        if checked is None or not checked.get("passed"):
            return {"ok": False, **trace, "trace": steps, "problems": (checked or {}).get("problems", [])}
        # 语义体检：结构合法 ≠ 画面能看。硬伤（相机在模型内部等）直接拦下，别浪费一次渲染
        checkup = run("场景体检", "scene_doctor", {})
        if checkup is None:
            return {"ok": False, **trace, "trace": steps}
        trace["scene_check"] = {"verdict": checkup.get("verdict"),
                                "findings": [f["code"] for f in checkup.get("findings", [])]}
        if checkup.get("verdict") == "needs_fixes":
            return {"ok": False, **trace, "trace": steps,
                    "error": "场景体检发现硬伤，已停止出片",
                    "findings": checkup.get("findings", []),
                    "next": "按 findings[].fix 修好后重跑 produce；undo 可回退"}
        rendered = run("渲染", "render", {"name": sname, "time": args.get("time", 1.0),
                                      "include_image": bool(args.get("include_image", False))})
        if rendered is None:
            return {"ok": False, **trace, "trace": steps}
        trace["stats"] = {k: rendered.get("stats", {}).get(k) for k in ("avg_luma", "color_bins")}
        # render 把 problems 放在 diagnosis（list），suggestions 是平级字段——别当成嵌套 dict
        trace["diagnosis"] = {"problems": rendered.get("diagnosis", []),
                              "suggestions": rendered.get("suggestions", [])}

        # 8) 视频交付（可选）：出片前裁切已在第 6 步验过并修好，这里不重复验，只抽帧查成品
        if args.get("deliver") == "video":
            if not cam_preset:
                return {"ok": False, **trace, "trace": steps,
                        "error": "deliver=video 需要 camera_path（静态相机出不了运镜视频）",
                        "next": "传 camera_path='arc_reveal' 等预设，或先 apply_camera_path"}
            video = run("出片", "render_video", {
                "name": sname, "frames": int(args.get("frames", 96)),
                "fps": int(args.get("fps", 24)), "verify": False,
            })
            if video is None:
                return {"ok": False, **trace, "trace": steps}
            trace["video"] = {"mp4": video.get("mp4"), "size_mb": video.get("size_mb"),
                              "verdict": video.get("verdict"), "frame_check": video.get("frame_check")}

        # 9) 存档（可选）
        if want_save:
            saved = run("存档", "save_scene", {"name": sname, "overwrite": args.get("overwrite", True)})
            if saved is None:
                return {"ok": False, **trace, "trace": steps}
            trace["saved"] = saved.get("name")

        # 像素统计的"主体不显著"对镂空/细长主体是误报——几何取景已经保证占比，
        # 照着它去推相机会反而造成裁切。这类软诊断保留在 trace 里，但不定 verdict。
        problems = trace.get("diagnosis", {}).get("problems", [])
        soft = [p for p in problems if "主体不显著" in p]
        hard = [p for p in problems if p not in soft]
        if soft:
            trace["diagnosis_note"] = "主体不显著属像素统计软诊断，已由几何取景覆盖，勿据此推近相机"
        vid = trace.get("video") or {}
        verdict = ("needs_attention" if hard
                   or (trace.get("video_check") or {}).get("bad_ratio", 0) > 0
                   or (vid.get("verdict") not in (None, "pass")) else "pass")
        next_step = ("按 diagnosis.suggestions 微调后重跑 produce，或 patch_scene 手动改"
                     if verdict != "pass" else
                     f"MP4 已生成：{vid['mp4']}" if vid.get("mp4") else
                     "launch_window 预览 / package 交付；undo 可回退整条流水线")
        return {
            "ok": True, "verdict": verdict, "name": sname, "subject": subject,
            "steps_done": len(steps), **trace, "trace": steps, "next": next_step,
        }

    if name == "verify_video":
        if not _current:
            return {"ok": False, "error": "当前没有场景", "next": "先 new_scene 或 load_scene"}
        cam = _current.get("camera", {})
        if not cam.get("path"):
            return {"ok": False, "error": "场景没有 camera.path，无法验收运镜",
                    "next": "先 apply_camera_path(name) 装轨道，或手写一个 camera.path"}
        # 收集主体 bbox（世界空间：模型 bbox × 实体 scale + position）
        targets = []
        for e in _current["entities"]:
            if args.get("entity_id") and e["id"] != args["entity_id"]:
                continue
            if not e.get("model"):
                continue
            p = ROOT / e["model"]
            if not p.exists():
                continue
            try:
                info = describe_asset(p)
            except Exception:
                continue
            sc = e.get("scale", [1.0, 1.0, 1.0])
            sc = [float(sc[i]) for i in range(3)] if isinstance(sc, list) else [float(sc)] * 3
            pos = [float(e.get("position", [0, 0, 0])[i]) for i in range(3)]
            bmin = [info["bbox_min"][i] * sc[i] + pos[i] for i in range(3)]
            bmax = [info["bbox_max"][i] * sc[i] + pos[i] for i in range(3)]
            targets.append({"id": e["id"], "bmin": bmin, "bmax": bmax})

        if not targets:
            return {"ok": False, "error": "场景里没有可投影的模型实体",
                    "next": "先 add_model 放主体；程序化几何实体不参与 bbox 投影验收"}

        samples = max(3, min(61, int(args.get("samples", 9))))
        duration = max(float(cam.get("path_duration", 3.0)), 1e-3)
        frames = []
        for i in range(samples):
            t = duration * i / (samples - 1)
            at = camera_at_time(_current, t) or cam
            cam_at = {"yaw": at["yaw"], "distance": at["distance"], "height": at["height"],
                      "target_y": at["target_y"], "fov": at["fov"]}
            per_target = []
            for tg in targets:
                p = project_bbox_ndc(tg["bmin"], tg["bmax"], cam_at)
                per_target.append({"id": tg["id"], "visible": p["visible"],
                                   "overflow": p["overflow"], "fill_y": p["fill_y"],
                                   "ndc": p["ndc"]})
            bad = [x for x in per_target if not x["visible"]]
            frames.append({"t": round(t, 3), "u": round(i / (samples - 1), 3),
                           "ok": not bad, "issues": bad,
                           "camera": {k: round(v, 2) for k, v in cam_at.items()}})

        bad_frames = [f for f in frames if not f["ok"]]
        # 取第一个坏帧的主体做修复建议（用该帧相机）
        fix_patch = None
        if bad_frames:
            bad_t = bad_frames[0]["t"]
            at = camera_at_time(_current, bad_t) or cam
            # 对每一帧都算一次修复距离取最大值：不同 yaw 下 bbox 投影大小不同，
            # 只按单个坏帧算会漏掉其他角度（实测 bad_ratio 1.0→0.44 没清干净）。
            worst = None
            for f in frames:
                at_f = camera_at_time(_current, f["t"]) or cam
                cam_f = {"yaw": at_f["yaw"], "distance": at_f["distance"],
                         "height": at_f["height"], "target_y": at_f["target_y"], "fov": at_f["fov"]}
                # margin 1.15：俯视/斜角时最近角点深度比 d-radius 更近，1.08 会留 ~2% 底边裁切
                cand = framing_fix(targets[0]["bmin"], targets[0]["bmax"], cam_f, margin=1.15)
                if worst is None or cand["camera.distance"] > worst["camera.distance"]:
                    worst = cand
            fix = worst
            # 场景有 camera.path 时引擎只用关键帧，顶层 camera.* 会被忽略——
            # 所以修复必须落到 path 的关键帧上，否则 apply_fix 看起来成功但画面不变。
            fix_patch = {"camera.path": [], "camera.distance": fix["camera.distance"],
                         "camera.height": fix["camera.height"],
                         "camera.target_y": fix["camera.target_y"]}
            for kf in cam["path"]:
                new_kf = dict(kf)
                new_kf["distance"] = fix["camera.distance"]
                new_kf["height"] = fix["camera.height"]
                new_kf["target_y"] = fix["camera.target_y"]
                fix_patch["camera.path"].append(new_kf)
            if args.get("apply_fix"):
                _snapshot()
                _current["camera"]["path"] = fix_patch["camera.path"]
                for k in ("camera.distance", "camera.height", "camera.target_y"):
                    set_field(_current, k, fix_patch[k])

        result = {
            "ok": True, "verdict": "pass" if not bad_frames else "cropped",
            "samples": samples, "duration": duration,
            "subjects": [t["id"] for t in targets],
            "bad_frames": [{"t": f["t"], "u": f["u"], "issues": f["issues"]} for f in bad_frames],
            "bad_ratio": round(len(bad_frames) / samples, 3),
            "suggested_patch": fix_patch,
            "frames": frames,
        }
        if bad_frames:
            result["next"] = ("已应用修复 patch，重新 verify_video 确认" if args.get("apply_fix")
                              else f"patch_scene(set={fix_patch}) 推远相机，或 verify_video(apply_fix=true) 一键修")
        else:
            result["next"] = "运镜全程主体完整入画，可以 render_video(name) 出 MP4"

        # 可选：首/中/尾真实渲染查黑帧
        if args.get("render_check"):
            render_states = []
            for label, idx in (("first", 0), ("middle", samples // 2), ("last", samples - 1)):
                f = frames[idx]
                at = camera_at_time(_current, f["t"]) or cam
                # 用临时场景固定该帧相机（去掉 path 避免引擎再插值）
                probe = copy.deepcopy(_current)
                probe["camera"].pop("path", None)
                probe["camera"].update({k: at[k] for k in ("yaw", "distance", "height", "target_y", "fov")})
                proj = PROJECTS / "_verify"
                proj.mkdir(parents=True, exist_ok=True)
                sp, pp = proj / f"{label}.json", proj / f"{label}.png"
                sp.write_text(json.dumps(probe, ensure_ascii=False), encoding="utf-8")
                bin_path = _find_bin()
                if not bin_path.exists():
                    render_states.append({"frame": label, "error": "release 二进制未编译"})
                    break
                try:
                    proc = subprocess.run([str(bin_path), str(pp), str(sp), str(f["t"])],
                                          cwd=ROOT, capture_output=True, text=True, timeout=90)
                    stats = {}
                    for line in proc.stdout.splitlines():
                        if line.startswith("STATS_JSON:"):
                            stats = json.loads(line[len("STATS_JSON:"):])
                    luma = float(stats.get("avg_luma", 0))
                    render_states.append({"frame": label, "t": f["t"], "avg_luma": round(luma, 1),
                                          "black_frame": luma < 5,
                                          "color_bins": stats.get("color_bins")})
                except Exception as exc:
                    render_states.append({"frame": label, "error": str(exc)})
            result["render_check"] = render_states
            if any(r.get("black_frame") for r in render_states):
                result["verdict"] = "black_frame"
                result["next"] = "有黑帧：检查 light/sky/相机是否看向场景外"
        return result

    if name == "engine_health":
        debug_bin = ROOT / "target" / "debug" / "native-engine"
        checks = [
            {"name": "release_binary", "ok": RENDER_BIN.exists(),
             "detail": str(RENDER_BIN),
             "fix": "cargo build --release" if not RENDER_BIN.exists() else None},
            {"name": "debug_binary", "ok": debug_bin.exists(), "detail": str(debug_bin)},
            {"name": "registered_models", "ok": len(MODELS) >= 6,
             "detail": f"{len(MODELS)} 个：{', '.join(MODELS)}",
             "fix": "检查 assets/models/ 是否完整" if len(MODELS) < 6 else None},
        ]
        missing = [n for n, p in MODELS.items() if not (ROOT / p).exists()]
        checks.append({"name": "model_files", "ok": not missing,
                       "detail": f"缺失 {missing}" if missing else "全部存在",
                       "fix": "缺失的资产重新拉取" if missing else None})
        # v4.6：源码新鲜度。此前只查二进制"存在"，AI 改完 Rust 忘重编时
        # health 照样说就绪 → 渲染的是旧代码，画面不变且无报错（静默失败）。
        stale_sources = []
        # 按 crate 归属比较——studio/agxc 源码由各自二进制负责，
        # 不能拿 native-engine 的 mtime 去比（历史上 studio_tasks.rs 被误报 stale）。
        _bin_mtimes = {"studio": ROOT / "target/release/studio",
                       "agxc": ROOT / "target/release/agxc",
                       "rt-tools": ROOT / "target/release/rt-tools",
                       "player-runtime": PLAYER_BIN}
        for pattern in ("src/**/*.rs", "src/**/*.wgsl", "crates/**/*.rs",
                        "crates/**/*.wgsl", "Cargo.toml", "crates/*/Cargo.toml"):
            for p in ROOT.glob(pattern):
                if not p.is_file():
                    continue
                rel = str(p.relative_to(ROOT))
                parts = p.relative_to(ROOT).parts
                owner = parts[1] if len(parts) > 1 and parts[0] == "crates" else None
                bin_path = _bin_mtimes.get(owner, RENDER_BIN)
                if bin_path.exists() and p.stat().st_mtime > bin_path.stat().st_mtime + 1.0:
                    stale_sources.append(rel)
        stale_sources.sort()
        checks.append({"name": "release_fresh", "ok": not stale_sources,
                       "detail": (f"源码比二进制新：{', '.join(stale_sources[:5])}"
                                  f"{' 等' if len(stale_sources) > 5 else ''}"
                                  if stale_sources else "二进制与源码同步"),
                       "fix": "cargo build --release" if stale_sources else None})
        healthy = all(c["ok"] for c in checks)
        stale = bool(stale_sources)
        # 顶层冗余一个 release_binary：known_pitfalls 教 AI 用
        # engine_health().release_binary 自查，但此前只在 checks[] 里，
        # 顶层是 None——AI 按文档写会误判为失败。保留 checks[] 给细节。
        release_ready = next(c["ok"] for c in checks if c["name"] == "release_binary")
        return {"ok": True, "healthy": healthy, "release_binary": release_ready,
                "stale": stale, "checks": checks,
                "tool_count": len(TOOLS), "protocol": PROTOCOL,
                "next": ("引擎就绪，可以 new_scene / load_template 开始"
                         if healthy else
                         ("源码已改但二进制未重编：先 cargo build --release，否则渲染的是旧代码且不会报错"
                          if stale else
                          "按 checks[].fix 修复后再渲染"))}

    if name == "search":
        q = args.get("query", "")
        return search_engine(q, kind=args.get("kind"), limit=int(args.get("limit", 8)),
                             force_refresh=bool(args.get("force_refresh", False)))

    if name == "composer_presets":
        # 发现型：只给摘要，不返回资产清单。资产靠 search(kind='asset') 按需发现。
        only = args.get("composer")
        out = {
            "ok": True,
            "principle": "先 search(query, kind='asset') 按需发现资产，再 compose_scene 编排；"
                         "不要把资产清单一次塞进上下文。",
            "composers": {
                "town": {
                    "desc": "风格化低多边形小镇（Kenney CC0）：房子/树阵/喷泉/风车 + 灯光 + 运镜",
                    "params": {
                        "seed": "int，默认 42（同 seed 可复现）",
                        "houses": "int，默认 12（房屋数）",
                        "trees": "int，默认 14（树木数）",
                        "name": "可选，输出场景名",
                    },
                    "next": "compose_scene(composer='town', seed=42, houses=12)",
                },
                "gallery": {
                    "desc": "写实 PBR 展厅（Poly Haven CC0 雕塑）：布光情绪预设 + 展台 + 运镜",
                    "params": {
                        "mood": "noir / atelier / sunset（省略则 noir）",
                        "seed": "int，默认 42",
                        "name": "可选，输出场景名",
                    },
                    "note": "mood 是成套布光规则（雾/曝光/SSR/bloom/天空色联动），不是单个数值",
                    "next": "compose_scene(composer='gallery', mood='noir')",
                },
            },
            "workflow": "composer_presets → [search 按需发现资产] → compose_scene → "
                        "verify_video → render_video → save_scene",
        }
        if only:
            if only not in out["composers"]:
                return {"ok": False, "error": f"未知编排器 {only}",
                        "next": "composer_presets() 看可用编排器"}
            out = {k: v for k, v in out.items() if k != "composers"} | {"composer": only, **out["composers"][only]}
        return out

    if name == "compose_scene":
        import subprocess as _sp
        composer = args.get("composer")
        if composer not in ("town", "gallery"):
            return {"ok": False, "error": f"未知编排器 {composer}",
                    "next": "composer_presets() 看可用编排器（town / gallery）"}
        seed = int(args.get("seed", 42))
        sname = re.sub(r"[^A-Za-z0-9_-]", "_",
                       args.get("name") or f"generated-{'town' if composer == 'town' else 'gallery'}")
        out_path = ROOT / "scenes" / f"{sname}.json"
        cmd = [sys.executable, f"tools/{'town_composer' if composer == 'town' else 'gallery_composer'}.py",
               "--seed", str(seed), "--out", str(out_path)]
        if composer == "town":
            cmd += ["--houses", str(int(args.get("houses", 12))),
                    "--trees", str(int(args.get("trees", 14)))]
        else:
            mood = args.get("mood", "noir")
            if mood not in ("noir", "atelier", "sunset"):
                return {"ok": False, "error": f"未知 mood {mood}",
                        "next": "composer_presets(composer='gallery') 看可用 mood"}
            cmd += ["--mood", mood, "--name", sname]
        try:
            r = _sp.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=60)
        except Exception as exc:
            return {"ok": False, "error": f"编排器执行失败: {exc}",
                    "next": "engine_health() 检查引擎状态"}
        if r.returncode != 0 or not out_path.exists():
            return {"ok": False, "error": "编排器执行失败", "detail": (r.stderr or r.stdout)[:400],
                    "next": "检查参数；composer_presets() 看合法参数"}
        try:
            scene = json.loads(out_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return {"ok": False, "error": f"生成场景读取失败: {exc}"}
        problems = validate(scene)
        if problems:
            return {"ok": False, "error": "生成场景校验失败", "problems": problems,
                    "next": "换参数重试；或 search(query='构建场景', kind='pitfall') 查已知坑"}
        # 同时存入 projects/saved/ —— 否则 load_scene(name) 找不到（它只读 saved 目录），
        # AI 会被迫猜"传完整路径"这种非直觉用法（实测踩过）。
        saved_dir = PROJECTS / "saved"
        saved_dir.mkdir(parents=True, exist_ok=True)
        (saved_dir / f"{sname}.json").write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
        _snapshot()
        _current = scene
        _history = []
        _last_diagnosis = None
        return {
            "ok": True, "composer": composer, "name": sname, "path": str(out_path),
            "entities": len(scene["entities"]), "seed": seed,
            "mood": args.get("mood") if composer == "gallery" else None,
            "has_camera_path": bool(scene.get("camera", {}).get("path")),
            "note": "已载入为当前场景；旧场景已进 undo 栈",
            "next": "verify_video() 验运镜裁切 → render_video() 出 MP4；"
                    "已自动存入 saved，load_scene(name) 可跨会话恢复",
        }

    if name == "list_capabilities":
        if args.get("field"):
            # 字段级精确查询：AI 设值前只查一个字段，不用吞 9KB 全量表。
            # 关键价值：scene_fields 只给当前值（tone_mapper=aces），
            # 这里给出合法枚举（agx/punchy...），避免 AI 先犯错再从报错里学。
            return field_info(args["field"])
        if args.get("brief"):
            # AI-first：首次接入只需知道"能做什么"，不必一次吞下完整字段枚举
            return {
                "ok": True, "brief": True,
                "shapes": list(SHAPES),
                "presets": list(PRESETS),
                "models": [n for n in MODELS],
                "model_formats": [".gltf", ".glb"], "glb_native": True,
                "sky_presets": list(SKY_PRESETS), "particle_presets": list(PARTICLE_PRESETS),
                "scene_templates": template_names(),
                "max_entities": MAX_ENTITIES, "max_point_lights": MAX_POINT_LIGHTS,
                "workflow": WORKFLOW, "tool_groups": TOOL_GROUPS,
                "vocab": (lambda v: {"moods": list(v["moods"]), "shots": list(v["shots"]),
                                     "quality": list(v["quality"]),
                                     "aliases": v.get("aliases", {})})(load_vocab()),
                "next": "先照 workflow 用 produce 出片；需要完整 scene_fields / camera_recipes / model_qa 时调 list_capabilities()",
            }
        return {
            "ok": True,
            "shapes": list(SHAPES),
            "scene_fields": SCENE_FIELDS,
            "presets": list(PRESETS),
            "models": [
                {"name": n, "path": p, "default_scale": MODEL_SCALES.get(n, 1.0),
                 "rotation": MODEL_ROTATIONS.get(n, [0.0, 0.0, 0.0])}
                for n, p in MODELS.items()
            ],
            "model_formats": [".gltf", ".glb"],
            "glb_native": True,  # GLB 二进制 + 内嵌贴图由 Rust 解析器直读，无需拆包
            "model_qa": {
                "inspect_model": "外部生成模型先体检：兼容性 verdict + 问题清单 + 可执行修复",
                "match_model": "判断模型与当前场景是否匹配（尺度/面数/轴向/材质风格）",
                "known_ai_asset_pitfalls": ["Z-up 躺倒", "尺度失真", "原点不在底部", "UV 缺失",
                                            "退化面/非流形", "Draco/KTX2 扩展不支持", "面数超预算"],
            },
            "templates": template_names(),
            "fog_presets": fog_preset_names(),
            "max_entities": MAX_ENTITIES,
            "max_point_lights": MAX_POINT_LIGHTS,
            "sky_presets": list(SKY_PRESETS),
            "particle_presets": list(PARTICLE_PRESETS),
            "particle_kinds": ["soft", "ember", "smoke", "star"],
            "max_particles_total": 4096,
            "render_pipeline": "Shadow → GBuffer → SSAO → Lighting → Particle → SSR → SSGI → Glass → VolumetricFog → MotionBlur → DOF → TAA → Exposure → Bloom → Tonemap",
            "workflow": WORKFLOW,
            "tool_groups": TOOL_GROUPS,
            "tools_list_hint": ("tools/list 支持 params.group 按组取工具（如 'workflow'）、"
                                "params.brief=true 只取名字+一句话；不传则全量 84 个约 38K 字符。"
                                "不确定用哪组先 tools/list(params={brief:true}) 看目录。"),
            "vocab": load_vocab(),
            "camera_recipes": CAMERA_RECIPES,
            "camera_path_presets": [
                {"name": n, "description": v["description"], "duration": v["duration"]}
                for n, v in CAMERA_PATH_PRESETS.items()
            ],
            "camera_path_channels": list(CHANNELS),
            "camera_path_easings": list(EASINGS),
            "diagnosis_fields": ["avg_luma", "grid_luma(3x3)", "tone[shadow,mid,highlight]", "dominant(top4)"],
        }

    if name == "new_scene":
        _current = blank_scene(args.get("name", "untitled"), args.get("preset", "mist-mountain"))
        _history = []
        _last_diagnosis = None
        _undo_stack.clear()
        return {"ok": True, "scene": _current, "next": "用 patch_scene 一次搭好场景，然后 render 看画面"}

    scene = _ensure_scene()
    assert scene is not None

    if name == "sky_presets":
        return {"ok": True, "presets": [
            {"name": n, "config": dict(v)} for n, v in SKY_PRESETS.items()
        ], "next": "apply_sky_preset(name) 套用；patch_scene(set={'sky.time_of_day': ...}) 微调"}

    if name == "apply_sky_preset":
        preset = args.get("name")
        if preset not in SKY_PRESETS:
            return {"ok": False, "error": f"未知天空预设 {preset}，可选 {list(SKY_PRESETS)}"}
        _snapshot()
        scene["sky"] = copy.deepcopy(SKY_PRESETS[preset])
        return {"ok": True, "preset": preset, "sky": scene["sky"],
                "next": "render 看天空；full-day-cycle 用 render(time=0/2.5/5) 抽查日夜"}

    if name == "particle_presets":
        return {"ok": True, "presets": [
            {"name": n, "config": dict(v), "kind": v.get("kind", 0)}
            for n, v in PARTICLE_PRESETS.items()
        ], "kinds": ["soft", "ember", "smoke", "star"],
            "next": "apply_particle_preset(name, overrides) 或 add_particles 自定义"}

    if name == "apply_particle_preset":
        preset = args.get("name")
        try:
            built = build_emitter(preset, args.get("id"), args.get("overrides"))
        except (ValueError, TypeError) as exc:
            return {"ok": False, "error": str(exc)}
        if any(p.get("id") == built["id"] for p in scene.get("particles", [])):
            return {"ok": False, "error": f"发射器 id 重复: {built['id']}"}
        _snapshot()
        scene.setdefault("particles", []).append(built)
        return {"ok": True, "emitter": built,
                "next": "render(time=...) 看粒子；与 sky preset + camera path 组合做演示视频"}

    if name == "add_particles":
        spec = dict(args)
        emitter_id = spec.pop("id", None)
        if not emitter_id:
            return {"ok": False, "error": "add_particles 需要 id"}
        try:
            built = new_emitter(emitter_id, **spec)
        except (ValueError, TypeError) as exc:
            return {"ok": False, "error": str(exc)}
        if any(p.get("id") == emitter_id for p in scene.get("particles", [])):
            return {"ok": False, "error": f"发射器 id 重复: {emitter_id}"}
        if built["count"] > MAX_PARTICLES_PER_EMITTER:
            return {"ok": False, "error": f"单发射器 count 超过 {MAX_PARTICLES_PER_EMITTER}"}
        _snapshot()
        scene.setdefault("particles", []).append(built)
        return {"ok": True, "emitter": built, "next": "render 看粒子效果"}

    if name == "asset_info":
        key = args["path"]
        path = ROOT / MODELS.get(key, key)
        if not path.exists():
            return {"ok": False, "error": f"模型不存在: {path}"}
        if path.suffix.lower() not in (".gltf", ".glb"):
            return {"ok": False, "error": "只支持 .gltf / .glb"}
        try:
            info = describe_asset(path, args.get("target_height"))
        except Exception as exc:
            return {"ok": False, "error": f"解析资产失败: {exc}"}
        if key in MODELS:
            info["registered_name"] = key
            info["current_scale"] = MODEL_SCALES.get(key, 1.0)
        info["next"] = "用 add_model(id, model=<路径或名字>, scale=[s,s,s]) 摆入场景；引擎原生支持 glb/gltf"
        return {"ok": True, **info}

    if name == "match_model":
        key = args["path"]
        path = ROOT / MODELS.get(key, key)
        if not path.exists():
            return {"ok": False, "error": f"模型不存在: {path}"}
        try:
            info = describe_asset(path)
            report = examine_model(path)
        except Exception as exc:
            return {"ok": False, "error": f"分析失败: {exc}"}
        scene = _current or {}
        ents = scene.get("entities", [])
        # 场景尺度：取已有模型/实体的世界尺寸中位数作为"主体尺度"
        peer_heights: list[float] = []
        for e in ents:
            if e.get("model"):
                p = ROOT / e["model"]
                if p.exists():
                    try:
                        d = describe_asset(p)
                        sc = e.get("scale", [1.0])[0]
                        peer_heights.append(d["height"] * sc)
                    except Exception:
                        pass
            elif e["id"] != "ground":
                sc = e.get("scale", [1.0])
                peer_heights.append(float(sc[1]) if isinstance(sc, list) else 2.0)
        intended = args.get("intended_height")
        if intended is None:
            intended = sorted(peer_heights)[len(peer_heights) // 2] if peer_heights else 2.0
        intended = float(intended)

        checks: list[dict[str, Any]] = []

        def check(name: str, ok: bool, note: str, fix: str | None = None) -> None:
            checks.append({"name": name, "ok": ok, "note": note, "fix": fix})

        # 1. 尺度适配：模型归一到 intended 后是否合理
        scale = intended / info["height"] if info["height"] > 1e-6 else 1.0
        check("scale", 0.01 <= scale <= 1000,
              f"模型高 {info['height']:.4g} → 目标 {intended:.4g}，scale={scale:.5g}",
              "超出 0.01~1000 说明模型单位与场景严重不匹配，换资产或重导出")

        # 2. 面数预算：加上现有三角形是否超实用上限
        existing_tris = 0
        for e in ents:
            if e.get("model"):
                p = ROOT / e["model"]
                if p.exists():
                    try:
                        existing_tris += describe_asset(p)["triangles"]
                    except Exception:
                        pass
        total = existing_tris + info["triangles"]
        budget = 500_000
        check("triangle_budget", total <= budget,
              f"场景已有 {existing_tris:,} + 本模型 {info['triangles']:,} = {total:,} / 预算 {budget:,}",
              "超预算时减面或减同场景模型数量")

        # 3. slot 预算：实体 + primitive 数
        prim_total = sum(describe_asset(ROOT / e["model"])["primitives"]
                         for e in ents if e.get("model") and (ROOT / e["model"]).exists())
        prim_total += info["primitives"]
        check("slot_budget", len(ents) + 1 <= MAX_ENTITIES and prim_total <= 240,
              f"实体 {len(ents)}+1 / {MAX_ENTITIES}，primitive {prim_total} / 240",
              "超限时合并 primitive 或删减实体")

        # 4. 轴向：躺倒模型与直立场景（有塔/柱/角色）不搭
        w, h, d = info["size_xyz"]
        lying = max(w, d) > h * 3.0 if h > 1e-6 else False
        check("axis", not lying,
              "轴向上：Y-up 直立" if not lying else "水平跨度远大于高度——疑似 Z-up 躺倒，与直立场景不一致",
              "实体 rotation=[-90,0,0] 转回 Y-up")

        # 5. 材质风格：PBR 贴图 vs 场景是否纯色摆件
        textured = info["textures"] > 0
        has_hdr = bool(scene.get("env_map"))
        check("material_style", textured or not has_hdr,
              f"模型 {info['materials']} 材质 / {info['textures']} 贴图；"
              f"场景 {'有 HDRI 环境光（建议模型带 PBR 贴图）' if has_hdr else '无 HDRI'}",
              "HDRI 场景配纯色模型会显得像塑料，优先选带 PBR 贴图的资产")

        # 6. 体检结论
        fatal = [f for f in report["findings"] if f["level"] == "error"]
        check("model_health", not fatal,
              "体检通过" if not fatal else f"体检有 {len(fatal)} 个阻断点: " +
              ", ".join(f["code"] for f in fatal[:3]),
              "先 inspect_model 按 error 项修模型")

        passed = sum(1 for c in checks if c["ok"])
        score = round(passed / len(checks), 2)
        fit = "good" if score >= 0.85 else "partial" if score >= 0.6 else "poor"
        suggestions = [c["fix"] for c in checks if not c["ok"] and c["fix"]]
        return {
            "ok": True, "path": str(path), "fit": fit, "score": score,
            "checks": checks, "intended_height": intended,
            "suggested_scale": round(scale, 6),
            "suggestions": suggestions,
            "next": "fit=good 直接 add_model + frame_subject；partial 按 suggestions 调；poor 换资产",
        }

    if name == "inspect_model":
        key = args["path"]
        path = ROOT / MODELS.get(key, key)
        if not path.exists():
            return {"ok": False, "error": f"模型不存在: {path}"}
        if path.suffix.lower() not in (".gltf", ".glb"):
            return {"ok": False, "error": "只支持 .gltf / .glb"}
        try:
            report = examine_model(path)
        except Exception as exc:
            return {"ok": False, "error": f"体检失败: {exc}"}

        # 引擎实测：把模型单独摆进临时场景真正渲染一帧，
        # 看 Rust 解析器是否报错、贴图能否解码、画面是否非空
        if args.get("render_check", True):
            try:
                scale = report["suggested_fixes"].get("scale", [1.0, 1.0, 1.0])
                py = report["suggested_fixes"].get("position_y", 0.0)
                probe = blank_scene("model-probe", "studio")
                probe["entities"] = [
                    new_entity("ground", "plane", size=40.0, position=[0, -0.5, 0],
                               color=[0.2, 0.2, 0.22], roughness=0.9),
                    new_entity("subject", "cube", model=str(path.relative_to(ROOT)),
                               position=[0, py, 0], scale=scale),
                ]
                probe["camera"] = {"distance": 8.0, "height": 1.6, "target_y": 1.0, "fov": 50.0}
                probe["post"]["auto_exposure"] = True
                bin_path = _find_bin()
                if bin_path.exists():
                    proj = PROJECTS / "_inspect"
                    proj.mkdir(parents=True, exist_ok=True)
                    sp = proj / "scene.json"
                    pp = proj / "probe.png"
                    sp.write_text(json.dumps(probe, ensure_ascii=False), encoding="utf-8")
                    proc = subprocess.run([str(bin_path), str(pp), str(sp), "1.0"],
                                          cwd=ROOT, capture_output=True, text=True, timeout=90)
                    stdout = proc.stdout
                    if "加载 glTF 模型" in stdout:
                        report["runtime_load"] = "ok"
                    else:
                        report["runtime_load"] = "failed"
                        report["findings"].append({
                            "level": "error", "code": "runtime_load_failed",
                            "message": "引擎未能加载该模型",
                            "fix": stdout[-300:]})
                    texture_errors = [l for l in stdout.splitlines() if "纹理加载失败" in l]
                    if texture_errors:
                        report["findings"].append({
                            "level": "error", "code": "texture_decode_failed",
                            "message": f"{len(texture_errors)} 张贴图解码失败",
                            "fix": texture_errors[0][:200]})
                    stats = {}
                    for line in stdout.splitlines():
                        if line.startswith("STATS_JSON:"):
                            try:
                                stats = json.loads(line[len("STATS_JSON:"):])
                            except json.JSONDecodeError:
                                pass
                    report["runtime_stats"] = {k: stats.get(k) for k in ("avg_luma", "color_bins", "non_dark_ratio")}
                    report["runtime_verdict"] = "rendered" if proc.returncode == 0 and stats else "render_failed"
                else:
                    report["runtime_load"] = "skipped"
                    report["runtime_note"] = "release 二进制未编译，先 cargo build --release"
            except Exception as exc:
                report["runtime_verdict"] = "error"
                report["runtime_error"] = str(exc)

        # 依据静态 + 实测重算最终结论
        errors = [f for f in report["findings"] if f["level"] == "error"]
        warns = [f for f in report["findings"] if f["level"] == "warning"]
        report["counts"] = {"errors": len(errors), "warnings": len(warns)}
        report["verdict"] = ("incompatible" if errors else
                             "needs_fixes" if warns else "compatible")
        report["ai_action"] = (
            "不要导入：先按 error 项修模型或换格式" if errors else
            "可导入但需调参：见 suggested_fixes" if warns else
            "直接导入：add_model(model=<path>) + frame_subject 自动取景"
        )
        return report

    if name == "frame_subject":
        import math
        eid = args.get("entity_id")
        if eid:
            ent = next((e for e in _current["entities"] if e["id"] == eid), None) if _current else None
            if not ent:
                return {"ok": False, "error": f"当前场景没有实体 {eid}"}
            model_path = ent.get("model")
            if not model_path:
                return {"ok": False, "error": f"实体 {eid} 不是模型（无 model 字段）"}
            sc = ent.get("scale", [1.0, 1.0, 1.0])
            scale = float(sc[1]) if isinstance(sc, list) else float(sc)
            base_pos = [float(ent.get("position", [0, 0, 0])[i]) for i in range(3)]
        else:
            key = args.get("model", "")
            model_path = MODELS.get(key, key)
            scale = float(args.get("scale", 1.0))
            base_pos = [0.0, 0.0, 0.0]
        path = ROOT / model_path
        if not path.exists():
            return {"ok": False, "error": f"模型不存在: {path}"}
        try:
            info = describe_asset(path)
        except Exception as exc:
            return {"ok": False, "error": f"解析资产失败: {exc}"}
        bmin = info["bbox_min"]
        bmax = info["bbox_max"]
        h_world = (bmax[1] - bmin[1]) * scale
        r_world = max(bmax[0] - bmin[0], bmax[2] - bmin[2]) * 0.5 * scale
        cy = base_pos[1] + (bmin[1] + bmax[1]) * 0.5 * scale
        if h_world <= 1e-6:
            return {"ok": False, "error": "模型高度为 0，无法取景"}
        fill = max(0.2, min(0.95, float(args.get("fill", 0.8))))
        fov = max(15.0, min(100.0, float(args.get("fov", 45.0))))
        # 垂直方向：物体视角 = 2*atan(H/2d)，占 fov 的 fill 比例
        d_height = h_world / (2.0 * math.tan(math.radians(fov) * fill / 2.0))
        # 水平方向（16:9 宽高比）：水平 fov = 2*atan(tan(vfov/2)*aspect)
        aspect = 16.0 / 9.0
        hfov = 2.0 * math.atan(math.tan(math.radians(fov) / 2.0) * aspect)
        d_width = r_world / (math.tan(hfov * fill / 2.0)) if r_world > 1e-6 else 0.0
        distance = max(d_height, d_width, 1.0) * 1.05  # 5% 余量防裁切
        # 俯仰 10° 左右给点立体感：height = distance * sin(pitch)
        pitch = math.radians(10.0)
        height = distance * math.sin(pitch)
        patch = {
            "camera.distance": round(distance, 3),
            "camera.height": round(height, 3),
            "camera.target_y": round(cy, 3),
            "camera.fov": round(fov, 2),
        }
        result = {"ok": True, "entity_id": eid, "model": model_path,
                  "world_size": [round((bmax[i] - bmin[i]) * scale, 3) for i in range(3)],
                  "world_center_y": round(cy, 3), "patch": patch}
        if args.get("apply"):
            if not _current:
                return {"ok": False, "error": "当前没有场景，先 new_scene"}
            for k, v in patch.items():
                try:
                    set_field(_current, k, v)
                except ValueError as exc:
                    return {"ok": False, "error": str(exc)}
            result["applied"] = True
        else:
            result["next"] = "patch_scene(set=<patch>) 应用，或 frame_subject(..., apply=true) 一步到位"
        return result

    if name == "fog_presets":
        return {"ok": True, "presets": [
            {"name": n, "fields": fog_preset_fields(n)} for n in fog_preset_names()
        ], "next": "apply_fog_preset(name) 一键套用；也可 patch_scene(set={'fog.density': ...}) 微调"}

    if name == "apply_fog_preset":
        preset = args.get("name")
        try:
            fields = fog_preset_fields(preset)
        except (ValueError, TypeError) as exc:
            return {"ok": False, "error": str(exc)}
        _snapshot()
        for key, value in fields.items():
            group, field = key.split(".", 1)
            scene.setdefault(group, {})[field] = value
        return {"ok": True, "preset": preset, "fog": scene["fog"],
                "next": "render 看效果；不满意 undo 回退"}

    if name == "scene_templates":
        return {"ok": True, "templates": [
            {"name": n, "description": build_template(n).get("description", ""),
             "entities": len(build_template(n)["entities"]),
             "lights": len(build_template(n).get("lights", []))}
            for n in template_names()
        ], "next": "load_template(name) 一键加载"}

    if name == "load_template":
        try:
            loaded = build_template(args["name"])
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        _snapshot()
        _current = loaded
        _history = []
        _last_diagnosis = None
        return {"ok": True, "scene": loaded, "next": "render 看画面；或 patch_scene 继续调"}

    if name == "camera_path_presets":
        return {
            "ok": True,
            "presets": [
                {"name": n, "description": v["description"], "duration": v["duration"],
                 "keyframes": len(v["keys"]())}
                for n, v in CAMERA_PATH_PRESETS.items()
            ],
            "channels": list(CHANNELS),
            "easings": list(EASINGS),
            "next": "apply_camera_path(name, overrides) 装轨道；describe_camera_path 检查；render(time=...) 抽查",
        }

    if name == "apply_camera_path":
        preset = args.get("name")
        try:
            built = build_camera_path(preset, args.get("overrides"))
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        _snapshot()
        scene.setdefault("camera", {}).update(built)
        return {
            "ok": True, "preset": preset, "camera": scene["camera"],
            "next": "describe_camera_path 看轨迹；render(time=0/duration/中间) 抽查首中尾帧；undo 回退",
        }

    if name == "describe_camera_path":
        path = scene.get("camera", {}).get("path")
        if not path:
            return {"ok": False, "error": "当前场景没有运镜轨道，先用 apply_camera_path"}
        try:
            info = describe_path(path, int(args.get("samples", 8)))
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        duration = float(scene["camera"].get("path_duration", 3.0))
        info["duration"] = duration
        info["loop"] = bool(scene["camera"].get("path_loop", False))
        if "time" in args:
            info["at_time"] = {k: round(v, 3) for k, v in
                               (camera_at_time(scene, float(args["time"])) or {}).items()}
        info["next"] = f"render(time=0), render(time={duration/2:.2f}), render(time={duration:.2f}) 抽查三帧"
        return {"ok": True, **info}

    if name == "patch_scene":
        # AI-first：提前拒绝坏模型路径，别让 patch 表面成功、render 才空场
        for spec in args.get("add_entities") or []:
            mdl = spec.get("model")
            if not mdl:
                continue
            mp = ROOT / MODELS.get(mdl, mdl)
            if not mp.exists():
                return {"ok": False, "error": f"模型文件不存在: {mdl}",
                        "next": "用 asset_info(path) 确认路径；外部生成模型先 inspect_model(path) 体检",
                        "note": "patch 失败，场景未改变"}
            if mp.suffix.lower() not in (".gltf", ".glb"):
                return {"ok": False, "error": f"不支持的模型格式: {mp.suffix}",
                        "next": "导出为 glTF 2.0 后再试", "note": "patch 失败，场景未改变"}
        try:
            new_scene = apply_patch(scene, args)  # 纯函数：失败不改原场景
        except ValueError as exc:
            return {"ok": False, "error": str(exc), "note": "patch 失败，场景未改变"}
        problems = validate(new_scene)
        if problems:
            return {"ok": False, "error": "patch 后场景校验失败", "problems": problems,
                    "note": "patch 失败，场景未改变"}
        _snapshot()
        _current = new_scene
        return {
            "ok": True,
            "summary": {
                "set_fields": list((args.get("set") or {}).keys()),
                "added_entities": [e.get("id") for e in (args.get("add_entities") or [])],
                "added_lights": len(args.get("add_lights") or []),
                "removed_ids": args.get("remove_ids") or [],
                "camera_recipe": args.get("camera_recipe"),
                "camera_path_preset": args.get("camera_path_preset"),
                "camera_path_keys": len(new_scene["camera"].get("path", [])),
            },
            "entity_count": len(new_scene["entities"]),
            "light_count": len(new_scene.get("lights", [])),
            "scene": new_scene,
            "next": "render 看结果；不满意可 undo 或继续 patch",
        }

    if name == "undo":
        if not _undo_stack:
            return {"ok": False, "error": "没有可撤销的变更"}
        _current = _undo_stack.pop()
        return {"ok": True, "scene": _current, "remaining": len(_undo_stack),
                "note": f"已回退，还可继续撤销 {len(_undo_stack)} 步"}

    if name == "set_scene":
        # 先在副本上验证，避免失败时污染快照栈
        trial = copy.deepcopy(scene)
        try:
            set_field(trial, args["key"], args["value"])
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        _snapshot()
        set_field(scene, args["key"], args["value"])
        return {"ok": True, "scene": scene}

    if name == "add_entity":
        if len(scene["entities"]) >= MAX_ENTITIES:
            return {"ok": False, "error": f"实体数已达上限 {MAX_ENTITIES}"}
        try:
            ent = new_entity(
                args["id"], args.get("shape", "cube"),
                **{k: v for k, v in args.items() if k not in ("id", "shape")},
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if any(e["id"] == ent["id"] for e in scene["entities"]):
            return {"ok": False, "error": f"实体 id 重复: {ent['id']}"}
        _snapshot()
        scene["entities"].append(ent)
        return {"ok": True, "entity": ent, "count": len(scene["entities"])}

    if name == "add_component":
        eid = args.get("entity_id")
        found = next((e for e in scene["entities"] if e.get("id") == eid), None)
        if not found:
            return {"ok": False, "error": f"无实体 {eid}",
                    "suggest": [e["id"] for e in scene["entities"]][:5],
                    "next": "用 scene_state 看现有实体 id"}
        kind = args.get("type")
        if kind not in ("light", "emitter"):
            return {"ok": False, "error": f"未知组件类型 {kind}", "suggest": ["light", "emitter"]}
        params = dict(args.get("params") or {})
        params["type"] = kind
        _snapshot()
        found.setdefault("components", []).append(params)
        return {"ok": True, "entity": eid, "component": params,
                "component_count": len(found["components"]),
                "next": "渲染时组件真生效（引擎加载时展开为光源/粒子）；用 reflect(entity_id) 自查"}

    if name == "add_model":
        if len(scene["entities"]) >= MAX_ENTITIES:
            return {"ok": False, "error": f"实体数已达上限 {MAX_ENTITIES}"}
        model_key = args["model"]
        # 内置名字 → 路径；自定义路径直接用
        path = MODELS.get(model_key, model_key)
        # AI-first：入口就拒绝坏路径，别让 AI 以为成功、render 时才发现模型是空的
        model_path = ROOT / path
        if not model_path.exists():
            return {"ok": False, "error": f"模型文件不存在: {path}",
                    "next": "用 asset_info(path) 确认路径；外部生成模型先 inspect_model(path) 体检"}
        if model_path.suffix.lower() not in (".gltf", ".glb"):
            return {"ok": False, "error": f"不支持的模型格式: {model_path.suffix}（只支持 .gltf/.glb）",
                    "next": "用 glb_to_gltf.py 转换其他格式，或重新导出为 glTF 2.0"}
        rotation = args.get("rotation", MODEL_ROTATIONS.get(model_key, [0.0, 0.0, 0.0]))
        scale = args.get("scale")
        if scale is None and model_key in MODEL_SCALES:
            s = MODEL_SCALES[model_key]
            scale = [s, s, s]
        extra = {k: v for k, v in args.items() if k not in ("id", "model", "rotation", "scale")}
        if scale is not None:
            extra["scale"] = scale
        try:
            ent = new_entity(
                args["id"], "cube",  # shape 只是占位，引擎读 model 字段
                model=path, rotation=rotation, **extra,
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if any(e["id"] == ent["id"] for e in scene["entities"]):
            return {"ok": False, "error": f"实体 id 重复: {ent['id']}"}
        _snapshot()
        scene["entities"].append(ent)
        return {"ok": True, "entity": ent, "note": "glTF 模型将在 render 时加载纹理并渲染"}

    if name == "add_light":
        lights = scene.setdefault("lights", [])
        if len(lights) >= MAX_POINT_LIGHTS:
            return {"ok": False, "error": f"点光源已达上限 {MAX_POINT_LIGHTS}"}
        try:
            light = new_light(
                args["position"], args.get("color"),
                args.get("radius", 8.0), args.get("intensity", 8.0),
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        _snapshot()
        lights.append(light)
        return {"ok": True, "light": light, "count": len(lights),
                "note": "延迟渲染：点光源在光照 pass 生效，不增加几何 pass 成本"}

    if name == "remove_entity":
        _snapshot()
        before = len(scene["entities"])
        scene["entities"] = [e for e in scene["entities"] if e["id"] != args.get("id")]
        removed = before - len(scene["entities"])
        return {"ok": removed > 0, "removed": removed, "count": len(scene["entities"])}

    if name == "validate":
        problems = validate(scene)
        return {"ok": True, "passed": not problems, "problems": problems}

    if name == "scene_doctor":
        report = examine_scene(scene, MODELS)
        return {"ok": True, **report}

    if name == "render":
        # preview：在临时场景副本上套 patch 渲染，不动 _current（A/B 测试不用手动记原值）
        preview_patch = args.get("preview")
        if preview_patch:
            try:
                scene = apply_patch(scene, preview_patch)
            except ValueError as exc:
                return {"ok": False, "error": f"preview patch 无效: {exc}"}
        problems = validate(scene)
        if problems:
            return {"ok": False, "error": "场景未通过校验", "problems": problems}
        bin_path = _find_bin()
        if not bin_path.exists():
            return {"ok": False, "error": f"渲染器未编译: {bin_path}，请先 cargo build --release"}
        project = PROJECTS / args.get("name", "render")
        project.mkdir(parents=True, exist_ok=True)
        scene_path = project / "scene.json"
        scene_path.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
        png_path = project / "render.png"
        t = args.get("time", 1.5)
        try:
            proc = subprocess.run(
                [str(bin_path), str(png_path), str(scene_path), str(t)],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "渲染超时（60s）"}
        if proc.returncode != 0:
            return {"ok": False, "error": f"渲染失败: {proc.stdout[-500:]} {proc.stderr[-500:]}"}
        # 解析 STATS_JSON 行
        stats: dict[str, Any] = {}
        for line in proc.stdout.splitlines():
            if line.startswith("STATS_JSON:"):
                try:
                    stats = json.loads(line[len("STATS_JSON:"):])
                except json.JSONDecodeError:
                    pass
        # 构图级诊断 + 可执行建议
        diag = diagnose(stats, scene)
        _last_diagnosis = {"name": args.get("name", "render"), "stats": stats, **diag}
        _history.append({"tool": "render", "name": args.get("name", "render"), "stats": stats})
        result: dict[str, Any] = {
            "ok": True,
            "png": str(png_path),
            "scene_json": str(scene_path),
            "stats": stats,
            "diagnosis": diag["problems"],
            "suggestions": diag["suggestions"],
            "suggested_patch": diag["suggested_patch"],
            "preview": bool(preview_patch),
            "note": "preview 渲染未改动当前场景" if preview_patch else "当前场景的渲染",
            "next": (
                "看图后：patch_scene(**suggested_patch) 一键应用，或用 render(preview=patch) 先试"
                if diag["suggested_patch"] else
                "看图后如需调整，用 patch_scene 批量改参再 render"
            ),
        }
        # 标准 MCP image content：支持视觉的 AI 能直接看图，不只看数字。
        # 用独立 content part 传递，绝不把 base64 塞进 text（会污染上下文）。
        if args.get("include_image", True):
            try:
                result["_image"] = {
                    "data": base64.b64encode(png_path.read_bytes()).decode("ascii"),
                    "mimeType": "image/png",
                }
            except OSError:
                pass
        return result

    if name == "generate_lut":
        from cube_lut import PRESETS as LUT_PRESETS, generate_cube
        preset = args.get("preset")
        if preset not in LUT_PRESETS:
            return {"ok": False, "error": f"未知 LUT 预设: {preset}；可用: {', '.join(LUT_PRESETS)}"}
        size = int(args.get("size", 33))
        if not (2 <= size <= 64):
            return {"ok": False, "error": "LUT size 需在 2~64"}
        out = ROOT / "luts" / f"{args.get('name') or preset}.cube"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(generate_cube(preset, size))
        return {"ok": True, "path": str(out.relative_to(ROOT)),
                "hint": "用 patch_scene 设置 post.lut_file 为该路径，post.lut_intensity 控制混合强度（0~1）"}

    if name == "long_run_check":
        from playability import long_run_check as _lrc
        src = args.get("source")
        if not src and args.get("path"):
            pp = ROOT / args["path"]
            src = pp.read_text(encoding="utf-8") if pp.exists() else Path(args["path"]).read_text(encoding="utf-8")
        return _lrc(source=src, frames=int(args.get("frames", 350)))

    if name == "adversarial_check":
        from playability import adversarial_regret as _adv
        src = args.get("source")
        if not src and args.get("path"):
            pp = ROOT / args["path"]
            src = pp.read_text(encoding="utf-8") if pp.exists() else Path(args["path"]).read_text(encoding="utf-8")
        return _adv(source=src, frames=int(args.get("frames", 120)))

    if name == "contract_checklist":
        from contract import Contract
        action = args.get("action", "show")
        c = Contract.load()
        if action == "add":
            rule = str(args.get("rule", "")).strip()
            if not rule:
                return {"ok": False, "error": "add 需要 rule"}
            c.add(f"manual_{rule[:40]}", rule, "human")
            c.save()
        elif action == "from_source":
            src = args.get("source", "")
            if not src:
                return {"ok": False, "error": "from_source 需要 source"}
            from playability import adversarial_regret as _adv2
            rep = _adv2(source=src, frames=90)
            added = c.add_from_regret(rep)
            c.save()
            return {"ok": True, "added_rules": added, "total": len(c),
                    "verdict": rep["verdict"], "prompt": c.as_prompt()}
        return {"ok": True, "count": len(c), "rules": c.rules,
                "prompt": c.as_prompt(), "path": str(c.path)}

    if name == "evolution_archive":
        from map_elites import Archive, evolve
        action = args.get("action", "status")
        af = ROOT / "projects/.evolution/archive.json"
        if action == "evolve":
            src = args.get("source")
            if not src:
                return {"ok": False, "error": "evolve 需要 source"}
            a = evolve(src, generations=int(args.get("generations", 20)),
                       bins=int(args.get("bins", 8)))
            a.save(af)
        elif af.exists():
            a = Archive.load(af)
        else:
            return {"ok": True, "status": "empty",
                    "hint": "还没有档案——用 action=evolve 传 source 启动进化"}
        elites = a.elites()
        return {"ok": True, "coverage": round(a.coverage(), 3),
                "qd_score": round(a.qd_score(), 1), "elite_count": len(a.grid),
                "heatmap": a.heatmap(),
                "top": [{"fitness": round(e["fitness"], 1), "bd": e["bd"],
                         "generation": e.get("meta", {}).get("generation")}
                        for e in elites[:5]],
                "best_source": elites[0]["source"] if elites else "",
                "archive_path": str(af)}

    if name == "playability_check":
        from playability import evaluate as _eval
        src = args.get("source")
        if not src and args.get("path"):
            src = (ROOT / args["path"]).read_text(encoding="utf-8") if (ROOT / args["path"]).exists() else Path(args["path"]).read_text(encoding="utf-8")
        return _eval(source=src, frames=int(args.get("frames", 180)))

    if name == "learning_curve":
        from playability import learning_curve as _lc
        src = args.get("source")
        if not src and args.get("path"):
            p = ROOT / args["path"]
            src = p.read_text(encoding="utf-8") if p.exists() else Path(args["path"]).read_text(encoding="utf-8")
        return _lc(source=src, episodes=int(args.get("episodes", 10)),
                   seed=int(args.get("seed", 42)))

    if name in ("capsule_seal", "capsule_verify", "capsule_affected"):
        # P0b: 胶囊四层 + 血缘 DAG，和 dev_loop 共用内容寻址思想
        import capsule as _capsule
        if name == "capsule_seal":
            genes = args.get("genes", [])
            if not genes:
                return {"ok": False, "error": "genes 不能为空", "next": "gene_list 查看可用基因"}
            return _capsule.seal(genes, name=str(args.get("name", "capsule")),
                                 visibility=str(args.get("visibility", "public")),
                                 frames=int(args.get("frames", 350)))
        if name == "capsule_verify":
            p = Path(str(args.get("path", "")))
            if not p.exists():
                return {"ok": False, "error": f"胶囊不存在: {p}"}
            player = args.get("player")
            if isinstance(player, str):
                try:
                    player = json.loads(player)
                except (ValueError, TypeError):
                    return {"ok": False, "error": "player 不是合法 JSON"}
            return _capsule.verify(_capsule.load(p),
                                   check_capabilities=bool(args.get("check_capabilities", False)),
                                   player=player)
        return _capsule.handle_affected(str(args.get("gene_hash", "")))

    if name == "workstation":
        # P3 工位状态机：按状态发工具，证书交接；不把全部工具暴露给 AI。
        import workstation as _workstation
        action = str(args.get("action", ""))
        if action == "start":
            return _workstation.start(str(args.get("goal", "")))
        if action == "tools":
            return _workstation.tools_for(str(args.get("state", "requirement")))
        if action == "advance":
            return _workstation.advance(str(args.get("state", "requirement")),
                                        args.get("certificate"))
        return {"ok": False, "error": "action 只能是 start / tools / advance"}

    if name == "pipeline":
        # P5 工位流水线：有状态整链执行 + 真血缘绑定 + 断点续跑。
        import pipeline as _pipeline
        action = str(args.get("action", ""))
        if action == "start":
            return _pipeline.start(str(args.get("goal", "")), run_id=args.get("run"))
        if action == "advance":
            return _pipeline.advance(str(args.get("run", "")), args.get("certificate"))
        if action == "status":
            return _pipeline.status(str(args.get("run", "")))
        if action == "verify":
            return _pipeline.verify(str(args.get("run", "")))
        if action == "recover":
            idle = args.get("idle_seconds")
            return _pipeline.recover(idle_seconds=int(idle) if idle is not None else None)
        return {"ok": False, "error": "action 只能是 start / advance / status / verify / recover"}

    if name == "longtask":
        # MEA 长任务：管理-执行-审计分离，执行器自报不入状态。
        import longtask as _longtask
        action = str(args.get("action", ""))
        if action == "start":
            return _longtask.start(str(args.get("goal", "")), plan=args.get("plan"),
                                   run_id=args.get("run"))
        if action == "brief":
            return _longtask.brief(str(args.get("run", "")))
        if action == "audit":
            return _longtask.audit(str(args.get("run", "")), report=str(args.get("report", "")))
        if action == "status":
            return _longtask.status(str(args.get("run", "")))
        if action == "verify":
            return _longtask.verify(str(args.get("run", "")))
        if action == "resume":
            return _longtask.resume(str(args.get("run", "")), reason=str(args.get("reason", "")))
        if action == "wait":
            return _longtask.wait(str(args.get("run", "")))
        return {"ok": False,
                "error": "action 只能是 start / brief / audit / status / verify / resume / wait",
                "next": "longtask(action='status', run='<run_id>') 先看当前状态"}

    if name == "publish_game":
        # P2 发布工位：创作峰到游玩峰的唯一交接入口。
        import publish as _publish
        genes = args.get("genes", [])
        if not genes:
            return {"ok": False, "error": "genes 不能为空", "next": "gene_list 查看可用基因"}
        player = args.get("player")
        if isinstance(player, str):
            try:
                player = json.loads(player)
            except (ValueError, TypeError):
                return {"ok": False, "error": "player 不是合法 JSON"}
        return _publish.publish(
            genes,
            name=str(args.get("name", "capsule")),
            visibility=str(args.get("visibility", "public")),
            frames=int(args.get("frames", 350)),
            smoke_frames=int(args.get("smoke_frames", 30)),
            player=player,
            require_runtime=bool(args.get("require_runtime", False)),
        )

    if name == "community":
        # P4 社区分发：内容寻址目录 + git clone 分发，private 不进公开目录。
        import community as _community
        action = str(args.get("action", ""))
        if action == "build":
            return _community.build()
        if action == "verify":
            return _community.verify()
        if action == "search":
            return _community.search(
                tag=args.get("tag"), provides=args.get("provides"),
                dialect=args.get("dialect"), tier=args.get("tier"),
                min_fitness=args.get("min_fitness"))
        if action == "resolve":
            return _community.resolve(key=str(args.get("key", "")))
        if action == "export":
            return _community.export()
        return {"ok": False, "error": "action 只能是 build / verify / search / resolve / export"}

    if name == "player_runtime":
        # P1 游玩峰：只调瘦二进制，不把 Studio/LLM 依赖带进玩家端。
        if not PLAYER_BIN.exists():
            return {"ok": False, "error": "player-runtime 未编译",
                    "next": "cargo build -p player-runtime --release"}
        p = Path(str(args.get("path", "")))
        if not p.exists():
            return {"ok": False, "error": f"胶囊不存在: {p}"}
        cmd = [str(PLAYER_BIN), str(p),
               "--frames", str(int(args.get("frames", 60))),
               "--dt", str(float(args.get("dt", 0.016)))]
        player = args.get("player")
        if player:
            cmd += ["--player", json.dumps(player, ensure_ascii=False)]
        if args.get("check_capabilities"):
            cmd.append("--check-capabilities")
        if args.get("trace"):
            cmd.append("--trace")
        try:
            proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=60)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "player-runtime 超时（60s）",
                    "next": "减少 frames 或检查胶囊源码是否有长循环"}
        out = (proc.stdout or proc.stderr).strip()
        try:
            return json.loads(out)
        except ValueError:
            return {"ok": False, "error": "player-runtime 输出不是 JSON", "raw": out[-500:]}

    if name in ("gene_list", "gene_publish", "gene_compose"):
        from gene import GeneLibrary, compose as _compose
        lib = GeneLibrary()
        if name == "gene_list":
            genes = lib.search(tag=args.get("tag"), provides=args.get("provides"))
            return {"ok": True, "count": len(genes),
                    "genes": [{"id": g["id"], "name": g.get("name", ""),
                               "description": g.get("description", ""),
                               "tags": g.get("tags", []),
                               "contract": g.get("contract", {}),
                               "certificate": g.get("certificate", {})}
                              for g in genes],
                    "next": "gene_compose(ids=[...]) 把基因拼成完整游戏"}
        if name == "gene_publish":
            gene_obj = args.get("gene")
            if not isinstance(gene_obj, dict):
                return {"ok": False, "error": "gene_publish 需要 gene 对象",
                        "next": "传 {schema:'agx-gene/1', id, contract:{...}, source:{scene,ready,update}}"}
            if args.get("overwrite"):
                return lib.overwrite(gene_obj)
            return lib.publish(gene_obj)
        ids = args.get("ids") or []
        if not isinstance(ids, list) or len(ids) < 2:
            return {"ok": False, "error": "gene_compose 至少需要 2 个基因 id",
                    "next": "先 gene_list 看有哪些基因"}
        return _compose(ids, name=str(args.get("name", "composed")), library=lib,
                        verify=bool(args.get("verify", True)),
                        frames=int(args.get("frames", 350)))

    if name == "audio_library":
        sfx = ROOT / "assets" / "sfx"
        names = sorted(p.stem for p in sfx.glob("*.wav")) if sfx.exists() else []
        return {"ok": True, "sfx_dir": str(sfx), "sounds": names,
                "short_names": [n[3:] if n.startswith("gm_") else n for n in names],
                "usage": "AGX 里写 audio_play(\"coin\") 或 audio_play(\"gm_coin\")",
                "count": len(names)}

    if name == "audio_mix":
        # Python stdlib wave 混音（与 Rust engine-audio 同算法），AI 自检用
        import wave
        import struct
        import math
        sfx = ROOT / "assets" / "sfx"
        duration = float(args.get("duration", 2.0))
        out = ROOT / args.get("out", "projects/.audio/mix.wav")
        out.parent.mkdir(parents=True, exist_ok=True)
        events = args.get("events") or []
        rate = 44100
        n = int(rate * duration)
        buf = [0.0] * n
        for ev in events:
            snd = str(ev.get("sound", ""))
            fp = sfx / (snd if snd.startswith("gm_") else "gm_" + snd + ".wav")
            if not fp.exists():
                fp = sfx / (snd + ".wav")
            if not fp.exists():
                continue
            with wave.open(str(fp), "rb") as w:
                raw = w.readframes(w.getnframes())
            vals = struct.unpack("<" + "h" * (len(raw) // 2), raw)
            vol = float(ev.get("volume", 1.0))
            dist = float(ev.get("distance", 0.0))
            gain = vol * max(0.0, 1.0 - min(dist / 20.0, 1.0))
            for i, v in enumerate(vals[:n]):
                buf[i] += (v / 32768.0) * gain
        pcm = [int(max(-1.0, min(1.0, math.tanh(x))) * 32767) for x in buf]
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
            w.writeframes(struct.pack("<" + "h" * len(pcm), *pcm))
        return {"ok": True, "wav": str(out), "duration": duration,
                "events": len(events), "next": f"用播放器打开 {out} 听效果"}

    if name == "audio_status":
        fp = ROOT / "projects" / ".audio" / "last_play.json"
        if not fp.exists():
            return {"ok": True, "playing": False, "count": 0,
                    "hint": "还没有试玩记录——先在 studio 点「试玩」启动窗口，按 WASD 触发音效"}
        try:
            d = json.loads(fp.read_text(encoding="utf-8"))
            d["ok"] = True
            d["playing"] = d.get("count", 0) > 0
            return d
        except (json.JSONDecodeError, OSError) as e:
            return {"ok": False, "error": f"读播放日志失败: {e}"}

    if name == "gpu_capabilities":
        global _gpu_caps_cache
        if _gpu_caps_cache is not None:
            return _gpu_caps_cache
        exe = ROOT / "target" / "release" / "native-engine"
        if not exe.exists():
            return {"ok": False, "error": "native-engine 未编译，先 cargo build --release"}
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            png = Path(td) / "probe.png"
            try:
                proc = subprocess.run([str(exe), str(png), "scenes/demo.json", "1.5"],
                                      cwd=ROOT, capture_output=True, text=True, timeout=60)
            except subprocess.TimeoutExpired:
                return {"ok": False, "error": "GPU 能力探测超时"}
        caps = None
        for line in proc.stdout.splitlines():
            if line.startswith("GPU_CAPS_JSON:"):
                try:
                    caps = json.loads(line.split(":", 1)[1])
                except json.JSONDecodeError:
                    pass
                break
        if caps is None:
            return {"ok": False, "error": f"未能读取 GPU 能力报告: {proc.stdout[-500:]} {proc.stderr[-500:]}"}
        _gpu_caps_cache = {
            "ok": True, "caps": caps,
            "adaptive": {
                "available": True,
                "thresholds": {"downgrade_ms": 33, "upgrade_ms": 16, "cooldown_frames": 90},
                "tier_0": "全部 pass（场景原始设置）",
                "tier_1": "关 SSGI + DOF + 自动曝光（实测省 ~4ms，最大单项）",
                "tier_2": "再关 SSR + Motion Blur + Contact Shadow + Bloom（实测再省 ~8ms）",
                "note": "仅窗口模式启用；ADAPTIVE_QUALITY=0 可关闭。离屏渲染不受影响（回归确定性）",
            },
            "hint": "tier=low 时引擎自动关闭 GPU-driven/高成本 pass；timestamp=false 时 GPU profiling 关闭",
        }
        return _gpu_caps_cache

    if name == "scene_state":
        return {"ok": True, "scene": _current, "history": _history, "last_diagnosis": _last_diagnosis}

    if name == "reflect":
        if args.get("schema_only"):
            return {"ok": True, "schema": reflect_schema(),
                    "next": "schema 来自 Rust 源码；当前值用 reflect() 不带 schema_only"}
        if _current is None:
            return {"ok": False, "error": "当前无场景", "next": "先 new_scene 或 load_scene"}
        eid = args.get("entity_id")
        if eid:
            found = next((e for e in _current.get("entities", []) if e.get("id") == eid), None)
            if not found:
                return {"ok": False, "error": f"无实体 {eid}",
                        "suggest": [e.get("id", "?") for e in _current.get("entities", [])][:5],
                        "next": "用 reflect() 不带 entity_id 看全部实体"}
            return reflect_entity(found)
        return reflect_scene(_current)

    if name == "set_entity":
        # v7.0：人和编辑器改实体字段的对等入口——patch_scene 只能改全局字段，
        # 之前 AI 改不了实体属性（只能重建实体）。支持 position.0 这类索引路径。
        if _current is None:
            return {"ok": False, "error": "当前无场景", "next": "先 load_scene 或 new_scene"}
        eid = str(args.get("id", ""))
        ent = next((e for e in _current.get("entities", []) if e.get("id") == eid), None)
        if not ent:
            return {"ok": False, "error": f"无实体 {eid}",
                    "suggest": [e.get("id", "?") for e in _current.get("entities", [])][:8],
                    "next": "用 scene_state 看实体 id"}
        changes = args.get("set") or {}
        if not isinstance(changes, dict) or not changes:
            return {"ok": False, "error": "set 必须是非空对象", "next": "set_entity(id, set={position:[1,2,3]})"}
        _snapshot()
        applied = {}
        for k, v in changes.items():
            parts = str(k).split(".")
            if len(parts) == 1:
                ent[parts[0]] = v
                applied[k] = v
            elif len(parts) == 2 and parts[0] in ent and isinstance(ent[parts[0]], list):
                idx = int(parts[1]) if parts[1].lstrip("-").isdigit() else -1
                if 0 <= idx < len(ent[parts[0]]):
                    ent[parts[0]][idx] = v
                    applied[k] = v
                else:
                    return {"ok": False, "error": f"索引越界: {k}", "applied": applied}
            else:
                return {"ok": False, "error": f"不支持的字段路径: {k}",
                        "applied": applied,
                        "next": "用 position / scale / material / recipe 等实体字段，或 position.0 索引"}
        return {"ok": True, "entity_id": eid, "applied": applied,
                "next": "render 看效果；undo 可回退"}

    if name == "field_info":
        from scene_model import field_info as _field_info
        return _field_info(str(args.get("key", "")))

    if name == "verify_visuals":
        from visual_contract import verify_visuals
        sc = args.get("scene") or _current
        if not sc:
            return {"ok": False, "error": "需要场景：传 scene 或先 new_scene/load_scene",
                    "next": "传 scene=<当前场景 JSON>"}
        return verify_visuals(sc, args.get("png", ""), float(args.get("shrink", 0.15)))

    if name == "visual_probe":
        from visual_probe import assert_region, probe_region
        png = args.get("png")
        if not png and args.get("name"):
            png = str(PROJECTS / args["name"] / "render.png")
        if not png:
            return {"ok": False, "error": "要传 png 路径或 name（项目名）",
                    "next": "render 工具返回 png 字段，把它传给 visual_probe"}
        region = args.get("region")
        if not region and args.get("entity_id"):
            # v5.8：自动定位——AI 说实体 id，工具从场景几何算出屏幕区域，不用猜坐标
            from visual_probe import locate_entity
            sc = args.get("scene") or _current
            if not sc:
                return {"ok": False, "error": "自动定位需要场景：传 scene 或先 new_scene",
                        "next": "传 scene=<当前场景 JSON>，或改用 region=[x,y,w,h]"}
            loc = locate_entity(sc, args["entity_id"], float(args.get("shrink", 0.15)))
            if not loc["ok"]:
                return loc
            region = loc["region"]
        if not region:
            return {"ok": False, "error": "缺 region",
                    "next": "传 region=[x,y,w,h]，或传 entity_id + scene 自动定位"}
        result = assert_region(png, region, args["expect"]) if args.get("expect") else probe_region(png, region)
        if args.get("entity_id"):
            result["entity_id"] = args["entity_id"]
            result["region_source"] = "auto"
        return result

    if name in ("save_scene", "load_scene", "list_scenes"):
        saved_dir = PROJECTS / "saved"
        saved_dir.mkdir(parents=True, exist_ok=True)

        if name == "list_scenes":
            items = []
            for p in sorted(saved_dir.glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True):
                try:
                    s = json.loads(p.read_text(encoding="utf-8"))
                    problems = validate(s)
                    items.append({"name": p.stem, "size_kb": round(p.stat().st_size / 1024, 2),
                                  "entities": len(s.get("entities", [])),
                                  "saved_at": p.stat().st_mtime,
                                  "valid": not problems,
                                  "camera": s.get("camera", {}).get("path_duration")})
                except Exception as exc:
                    items.append({"name": p.stem, "error": str(exc)})
            return {"ok": True, "scenes": items, "count": len(items),
                    "next": ("load_scene(name) 恢复；" if items else "先 new_scene 建场景再 save_scene(name)；") +
                            "存档在 projects/saved/，可跨会话续工作"}

        if name == "save_scene":
            if not _current:
                return {"ok": False, "error": "当前没有场景可保存",
                        "next": "先 new_scene 或 load_template 建场景"}
            sname = re.sub(r"[^A-Za-z0-9_-]", "_", args.get("name") or _current.get("name", "untitled"))
            path = saved_dir / f"{sname}.json"
            if path.exists() and not args.get("overwrite"):
                return {"ok": False, "error": f"存档 {sname} 已存在",
                        "next": "换名字，或 save_scene(name, overwrite=true) 覆盖"}
            problems = validate(_current)
            if problems:
                return {"ok": False, "error": "场景未通过校验，拒绝存档", "problems": problems,
                        "next": "按 problems 修好后重试；validate() 可看详情"}
            path.write_text(json.dumps(_current, ensure_ascii=False, indent=2), encoding="utf-8")
            return {"ok": True, "name": sname, "path": str(path),
                    "entities": len(_current["entities"]),
                    "size_kb": round(path.stat().st_size / 1024, 2),
                    "next": "load_scene(name) 可在新会话恢复；list_scenes() 看全部存档"}

        # load_scene
        lname = args["name"]
        path = ROOT / lname if lname.endswith(".json") else saved_dir / f"{lname}.json"
        if not path.exists():
            return {"ok": False, "error": f"存档不存在: {path}",
                    "next": "先 list_scenes() 看有哪些存档；或传完整 .json 路径"}
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            return {"ok": False, "error": f"读取存档失败: {exc}",
                    "next": "检查文件是否为合法 JSON 场景"}
        problems = validate(loaded)
        if problems:
            return {"ok": False, "error": "存档场景校验失败", "problems": problems,
                    "next": "存档可能损坏或来自旧版本；换一个存档或手工修 JSON"}
        _snapshot()  # 旧场景进 undo 栈，可回退
        _current = loaded
        _history = []
        _last_diagnosis = None
        return {"ok": True, "name": path.stem, "scene": _current,
                "entities": len(_current["entities"]),
                "note": "旧场景已进 undo 栈，可 undo 回退",
                "next": "render 看画面；patch_scene 继续迭代；save_scene 存新版本"}

    if name == "launch_window":
        bin_path = _find_bin()
        if not bin_path.exists():
            return {"ok": False, "error": f"引擎未编译: {bin_path}"}
        scene_path = PROJECTS / "_window_scene.json"
        scene_path.parent.mkdir(parents=True, exist_ok=True)
        scene_path.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            proc = subprocess.Popen([str(bin_path), "--window", str(scene_path)], cwd=ROOT,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as exc:
            return {"ok": False, "error": f"启动窗口失败: {exc}"}
        return {"ok": True, "pid": proc.pid, "note": "原生窗口已启动，用户可在桌面交互；工具层不持有窗口"}

    if name == "package":
        script = ROOT / "tools" / "package_mac.sh"
        try:
            proc = subprocess.run(["bash", str(script)], cwd=ROOT,
                                  capture_output=True, text=True, timeout=300)
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "打包超时（300s）"}
        if proc.returncode != 0:
            return {"ok": False, "error": f"打包失败: {proc.stderr[-800:]}"}
        dmg = ROOT / "dist" / "NativeEngine.dmg"
        return {"ok": True, "dmg": str(dmg), "size_mb": round(dmg.stat().st_size / 1024 / 1024, 2) if dmg.exists() else None}

    suggest = _closest(name, [t["name"] for t in TOOLS])
    return {"ok": False, "error": f"未知工具: {name}",
            "next": (f"是不是想用 {suggest}？不确定可先 list_capabilities() 看工具分组"
                     if suggest else "先 list_capabilities() 看可用工具分组")}


def _error_next(tool: str, error: str) -> str:
    """把常见失败翻译成 AI 的下一步动作——错误信息本身不足以让 AI 自救。"""
    if "模型不存在" in error or "解析资产失败" in error:
        return "先用 asset_info(path) 确认路径；外部生成模型先 inspect_model(path) 体检"
    if "实体 id 重复" in error:
        return "换个 id，或先 remove_entity(id) 删掉旧的；patch_scene 是原子的不会留半成品"
    if "上限" in error:
        return "删掉不必要实体/灯/粒子，或减小发射器 count 后重试"
    if "未知" in error and "预设" in error:
        return "先调对应的 *_presets() 列出可用名字，再传精确名字"
    if "未通过校验" in error or "校验失败" in error:
        return "看 problems 字段逐项修；不确定字段是否合法可 list_capabilities() 查 scene_fields"
    if "没有场景" in error or "当前场景没有" in error:
        return "先 new_scene(name, preset) 建场景，或用 scene_state() 看当前有什么"
    if "渲染器未编译" in error:
        return "在项目根执行 cargo build --release 后重试"
    if "无 NORMAL" in error or "高度为 0" in error:
        return "模型几何异常，先 inspect_model(path) 看体检报告"
    return f"检查 {tool} 的参数；可用 scene_state() 看当前状态，或 validate() 查场景问题"


def handle_request(request: dict[str, Any]) -> dict[str, Any] | None:
    if "id" not in request:
        return None
    rid = request["id"]
    method = request.get("method", "")
    if method == "initialize":
        return rpc_result(rid, {
            "protocolVersion": PROTOCOL,
            "capabilities": {"tools": {}, "prompts": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        })
    if method == "ping":
        return rpc_result(rid, {})
    if method == "tools/list":
        # stdio 体验：84 个工具的完整 schema 约 38K 字符，每次 tools/list 都全量吞
        # 是持续 token 成本。支持 group 过滤 + brief 摘要（客户端不传则行为不变）。
        # MCP 规范要求字段名 inputSchema（不是 parameters）。内部 TOOLS 沿用
        # parameters 便于 Python 侧读取，出口做一次映射，避免真实客户端拒绝连接。
        params = request.get("params") or {}
        group = params.get("group")
        brief = params.get("brief") is True
        selected = TOOLS
        if isinstance(group, str) and group:
            names = set(TOOL_GROUPS.get(group, []))
            if not names:
                return rpc_error(rid, -32602,
                                 f"未知工具组: {group}；可用 {', '.join(sorted(TOOL_GROUPS))}")
            selected = [t for t in TOOLS if t["name"] in names]
        if brief:
            wire_tools = [{"name": t["name"],
                           "description": str(t.get("description", "")).split("。")[0]}
                          for t in selected]
        else:
            wire_tools = [
                {k: v for k, v in t.items() if k != "parameters"} |
                {"inputSchema": t.get("parameters", {"type": "object", "properties": {}})}
                for t in selected
            ]
        result: dict[str, Any] = {"tools": wire_tools}
        if group is not None or brief:
            # 元数据只在用了过滤时附带：默认响应与标准 MCP 客户端完全一致。
            result.update(group=group if isinstance(group, str) else "all",
                          count=len(wire_tools), groups=sorted(TOOL_GROUPS))
        return rpc_result(rid, result)
    if method == "prompts/list":
        return rpc_result(rid, {"prompts": [
            {"name": "guided_game", "description": "【用户没想清楚时先用这个】AI 主动问引导问题，不让用户面对空白输入框"},
            {"name": "build_scene", "description": "从零搭一个可渲染场景的标准工作流（含工具调用顺序）"},
            {"name": "iterate_scene", "description": "看渲染诊断后用 patch/preview/undo 迭代画面"},
            {"name": "cinematic_video", "description": "给场景装数据化运镜轨道并抽查首中尾帧，生成演示视频"},
        ]})
    if method == "prompts/get":
        name = request.get("params", {}).get("name")
        if name == "guided_game":
            text = (
                "用户说'想做个游戏'但没说清楚时——不要丢一个空白输入框让他描述。"
                "大部分人想不了那么远，'" + "你做什么游戏？'是个坏问题。\n"
                "正确做法：\n"
                "1) guide_start() —— AI 主动问第一个问题，是带选项的封闭题"
                "（'想哪种玩的感觉'），用户点一下就能答\n"
                "2) 把 question.ask 和 options 展示给用户，收一个 option.id\n"
                "3) guide_answer(id) 自动给下一问；重复直到 status=done\n"
                "4) done 时拿 brief 和 suggested_genes：brief 交给 game_maker，"
                "suggested_genes 可给 gene_compose 搭骨架\n"
                "5) 用户说'直接做/随便'会跳过引导；他若一开始就说清楚了，"
                "直接用 guide_start(initial_brief=...) 或跳过引导直接做\n"
                "原则：引导是帮用户把模糊感觉收敛成规格，不是审问。"
                "每轮只问一个、都是封闭题、随时可跳。"
            )
        elif name == "build_scene":
            text = (
                "用 native-engine 工具从零搭场景：\n" + "\n".join(WORKFLOW) +
                "\n更快的方式：scene_templates 选一个模板 → load_template → render 看画面 → patch_scene 微调。"
                "\n相机不确定时直接套 camera_recipes（model_closeup / wide_scene / low_angle）。"
                "\n氛围：apply_sky_preset 一键程序化天空（日夜/云/星空），apply_particle_preset 一键撒粒子"
                "（萤火/火星/雪/尘埃/能量雨）；两者都可用 set 微调，不必推裸参数。"
            )
        elif name == "cinematic_video":
            text = (
                "做电影运镜演示：\n"
                "1) camera_path_presets 看有哪些轨道（arc_reveal / dolly_in / crane_up / orbit_hero / hold_push）\n"
                "2) apply_camera_path(name, overrides) 装轨道；overrides 可整轨平移 distance/yaw 或改 duration\n"
                "3) describe_camera_path(samples=8, time=...) 看轨迹与关键帧表，确认不会穿模\n"
                "3.5) 想让演示更抓眼：apply_sky_preset('full-day-cycle') + apply_particle_preset(...)，"
                "并 set post.auto_exposure=false 保留昼夜光比；用 render(time=...) 抽查不同天色\n"
                "3.6) 运镜快时开 set post.motion_blur_enabled=true + camera.motion_blur_dt=0.08（等效长快门），"
                "慢速运镜不必开（速度 <1px 时 shader 自动直通）\n"
                "4) render(time=0)、render(time=duration/2)、render(time=duration) 抽查首中尾三帧；"
                "不满意就 undo 换预设\n"
                "5) 用 render_video(name) 工具出片（自带裁切门禁+黑帧抽查），不要让用户敲命令行；"
                "也可打开 tools/camera_editor.html 人工拖动关键帧后导出 JSON"
            )
        elif name == "iterate_scene":
            text = (
                "迭代已有场景：\n"
                "1) render 看 image + diagnosis + suggested_patch\n"
                "2) 想试不同参数不动当前场景：render(preview={...})，对比后再决定\n"
                "3) 满意就 patch_scene(**suggested_patch) 或自己写 patch（一次改多个字段）\n"
                "4) 改坏了 undo（最多 32 步）；patch 是原子的，失败不会留半成品\n"
                "5) 重复 1-4 直到画面满意，再 launch_window / package 交付"
            )
        else:
            return rpc_error(rid, -32602, f"未知 prompt: {name}")
        return rpc_result(rid, {
            "description": name,
            "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
        })
    if method == "tools/call":
        params = request.get("params", {})
        tool_name = params.get("name", "")
        arguments = params.get("arguments") or {}
        try:
            result = handle_tool(tool_name, arguments)
        except Exception as exc:
            # 兜底：工具内部意外异常不能让 MCP 连接崩掉，
            # 否则 AI 拿到的是断连而非可修正的错误。
            import traceback
            result = {"ok": False,
                      "error": f"{tool_name} 内部错误: {type(exc).__name__}: {exc}",
                      "detail": traceback.format_exc(limit=3)}
        # AI-first：任何失败都要带可执行的 next，别让 AI 对着裸错误猜。
        if not result.get("ok") and "next" not in result:
            err = str(result.get("error", ""))
            result["next"] = _error_next(tool_name, err)
        # 关键：必须先摘出图片再序列化 text，否则 base64 会被塞进文本
        # content（AI 每帧吞几十万字符，视觉 token 被按文本计费）。
        image = result.pop("_image", None)

        def strip_private(obj: Any) -> Any:
            """递归剥离所有 _ 开头的内部键（如 v2 变体的 _scene）——
            内部执行需要它们，但绝不能回传 AI 撑爆上下文。"""
            if isinstance(obj, dict):
                return {k: strip_private(v) for k, v in obj.items() if not k.startswith("_")}
            if isinstance(obj, list):
                return [strip_private(v) for v in obj]
            return obj
        result = strip_private(result)
        content: list[dict[str, Any]] = [{
            "type": "text", "text": json.dumps(result, ensure_ascii=False),
        }]
        if image:
            # text 保持第一项：老客户端只读 content[0] 也不受影响
            content.append({"type": "image", **image})
        return rpc_result(rid, {
            "content": content,
            "isError": not result.get("ok", False),
        })
    return rpc_error(rid, -32601, f"未知方法: {method}")


def main() -> None:
    print(f"[{SERVER_NAME}] ready", file=sys.stderr, flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            print(json.dumps(rpc_error(None, -32700, str(exc)), ensure_ascii=False), flush=True)
            continue
        resp = handle_request(req)
        if resp:
            print(json.dumps(resp, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
