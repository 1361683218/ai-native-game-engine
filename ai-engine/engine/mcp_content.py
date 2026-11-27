"""MCP resources / prompts 的静态定义和内容生成。

与 Rust 版 src/mcp.rs 严格对应，用于两端协议一致性验证。
全部是纯函数，便于测试。
"""
from __future__ import annotations

from typing import Any

from .engine import Engine
from .render import render
from .tools import TOOL_SCHEMAS

PROTOCOL_DOC = """AI 原生游戏引擎 · 状态协议
============================

确定性：同样种子 + 同样输入序列 => 同样状态哈希（逐帧可复现）。
固定时间步：step() 不接受真实时间，只推进整数帧。
定点数：所有物理量是整数，SCALE=256，避开浮点误差。
xorshift32：RNG 状态参与哈希，随机数可复现。

状态哈希 = SHA256(规范化 JSON)。规范化指：键排序、紧凑分隔符、实体按 id 排序。

双实现：Python（参考）+ Rust（性能）。两者对同一输入产出相同哈希。
WebAssembly 版本也验证过哈希一致。

工具层是 AI 唯一操作入口，全部带 JSON Schema。渲染层是可选的，不进入状态哈希。"""

VERIFICATION_DOC = """验收规则
========

一次改动只有同时满足以下条件才算通过：
1. 状态断言全绿：玩家存活、不越界、无非法数值、哈希稳定
2. 跨语言一致：8 条状态向量 + 7 组工具向量，Python 与 Rust 结果一致
3. 可通关：bot 能在 1200 帧内到达终点
4. 黄金快照：状态哈希与基线一致（若变化是预期的，需显式更新基线）

失败原因以结构化 JSON 返回，可直接喂回 AI 形成闭环。"""

RESOURCES = [
    {
        "uri": "engine://protocol",
        "name": "状态协议说明",
        "description": "确定性状态哈希、定点数物理、跨语言一致性协议的说明",
        "mimeType": "text/plain",
    },
    {
        "uri": "engine://tools",
        "name": "工具清单",
        "description": "AI 可调用的全部工具及其 JSON Schema",
        "mimeType": "application/json",
    },
    {
        "uri": "engine://state",
        "name": "当前世界状态",
        "description": "当前世界的完整规范化状态快照（含状态哈希）",
        "mimeType": "application/json",
    },
    {
        "uri": "engine://view",
        "name": "当前 ASCII 画面",
        "description": "当前世界的 80x24 ASCII 渲染：@ 玩家 / # 平台 / G 终点",
        "mimeType": "text/plain",
    },
    {
        "uri": "engine://verification",
        "name": "验证规则",
        "description": "怎样判定一次改动是否可以被接受：断言、快照、通关",
        "mimeType": "text/plain",
    },
]

PROMPTS = [
    {
        "name": "play_level",
        "description": "引导 AI 观察画面并操作角色走到终点",
        "arguments": [{"name": "seed", "description": "关卡种子", "required": False}],
    },
    {
        "name": "verify_change",
        "description": "改动后的标准验收流程：状态、断言、画面、通关",
        "arguments": [],
    },
    {
        "name": "read_state",
        "description": "教 AI 如何用工具查询和解释当前世界状态",
        "arguments": [],
    },
    {
        "name": "generate_level",
        "description": "引导 AI 用 spawn 工具搭建一个关卡并验证可通关",
        "arguments": [
            {"name": "theme", "description": "关卡主题，如 阶梯 / 跳台 / 长跑", "required": False},
            {"name": "difficulty", "description": "难度：easy / medium / hard", "required": False},
        ],
    },
]

VERIFY_PROMPT = """验证一次改动是否可接受，按这个顺序调用工具：
1. get_state —— 记录当前状态哈希
2. render —— 看图确认画面正常（@ 玩家、# 平台、G 终点都在）
3. query(kind=player) —— 确认玩家坐标在合理范围
4. get_status —— 确认状态是 running 或 won，不是 dead
5. reset(seed=1) 后用 step 反复推进，直到 get_status 返回 won

任何一步失败，把错误 JSON 作为反馈，修正后重跑全流程。"""

READ_STATE_PROMPT = """读取并解释当前世界状态：
1. 调用 get_state 拿到完整快照和 state_hash
2. 调用 query(kind=platform) 看平台布局
3. 调用 query(kind=player, fields=[x,y,vx,vy,on_ground]) 看玩家物理状态
4. 调用 render 把状态转成人类可读的画面
5. 用一句话总结：玩家在哪、要去哪、当前状态是什么"""


def resources_list() -> dict[str, Any]:
    return {"resources": RESOURCES}


def resources_read(uri: str, engine: Engine) -> dict[str, Any] | None:
    import json

    if uri == "engine://protocol":
        text = PROTOCOL_DOC
    elif uri == "engine://tools":
        text = json.dumps(TOOL_SCHEMAS, ensure_ascii=False, indent=2)
    elif uri == "engine://state":
        text = json.dumps(engine.export(), ensure_ascii=False, indent=2)
    elif uri == "engine://view":
        text = render(engine.world)
    elif uri == "engine://verification":
        text = VERIFICATION_DOC
    else:
        return None
    mime = "application/json" if uri in ("engine://tools", "engine://state") else "text/plain"
    return {"contents": [{"uri": uri, "mimeType": mime, "text": text}]}


def prompts_list() -> dict[str, Any]:
    return {"prompts": PROMPTS}


def prompts_get(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any] | None:
    if name == "play_level":
        seed = (arguments or {}).get("seed", "42")
        text = (
            f"你正在操作一个 AI 原生游戏引擎。目标：让角色 @ 走到终点 G。\n"
            f"步骤：\n"
            f"1. 调用 reset(seed={seed}) 重置关卡\n"
            f"2. 调用 render 查看 ASCII 画面，确认玩家和终点位置\n"
            f"3. 调用 step 推进若干帧，inputs 用 right/left/jump 组合\n"
            f"4. 反复 render + step，直到 get_status 返回 won\n"
            f"注意：@ 是玩家，# 是平台，G 是终点。渲染不进入状态哈希，可以放心调用。"
        )
    elif name == "verify_change":
        text = VERIFY_PROMPT
    elif name == "read_state":
        text = READ_STATE_PROMPT
    elif name == "generate_level":
        args = arguments or {}
        theme = args.get("theme", "阶梯")
        difficulty = args.get("difficulty", "medium")
        platform_count, hint = {
            "easy": (3, "平台间距小、高度差低，保证一路向右能通关"),
            "hard": (7, "平台间距大、需要精确跳跃，但必须留出可通关路径"),
        }.get(difficulty, (5, "平台间距适中，既有挑战又能通关"))
        text = (
            f"你正在为 AI 原生游戏引擎设计一个「{theme}」主题关卡，难度 {difficulty}。\n"
            f"优先用优化管线自动闭环，不要手工盲目试错：\n"
            f"1. 调用 optimize_level(seed, difficulty=\"{difficulty}\", target_ticks, tolerance, max_iterations)\n"
            f"   它会反复生成→评估→判定，返回最佳关卡和每轮迭代历史\n"
            f"2. 检查返回的 reached 字段：true 表示找到达标关卡，false 表示已尽力\n"
            f"3. 查看 history 里每轮的 ticks/score，理解为什么达标或不达标\n"
            f"4. 用 load_level(entities=result.level) 把最佳关卡落地到世界\n"
            f"5. 用 render 看画面，用 step + right/jump 亲自验证一遍\n"
            f"6. 若想调整目标：改 target_ticks 或 tolerance 重跑管线\n"
            f"手工兜底（管线不可用时）：reset(seed=1) → spawn 约 {platform_count} 块 platform → spawn goal → render 检查\n"
            f"设计提示：{hint}。物理约束：真实跳高 4.77px，平台高差需 ≤3px。\n"
            f"实体类型：platform（solid=true）、goal、coin（可选装饰）。\n"
        )
    else:
        return None
    return {
        "description": f"工作流提示词: {name}",
        "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
    }
