"""AI 可调用的工具层。

设计要点：引擎不暴露内部 Python 对象给 AI，只暴露一组带 JSON Schema 的工具。
AI 通过 call_tool(name, arguments) 操作世界 —— 这和将来接 MCP / function calling
是同一套结构，只是当前用本地 Python 实现。

每个工具返回结构化 dict，AI 能直接读。错误也以 dict 返回，不抛异常中断循环。
"""
from __future__ import annotations

from typing import Any, Callable

from .engine import Engine


# ---------- 工具 schema ----------
TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "reset",
        "description": "用指定种子重置世界到初始关卡。种子相同则世界完全相同。",
        "parameters": {
            "type": "object",
            "properties": {"seed": {"type": "integer", "description": "随机种子"}},
            "required": ["seed"],
        },
    },
    {
        "name": "step",
        "description": "推进 N 帧。inputs 是逐帧输入覆盖表：left/right/jump 为布尔值。",
        "parameters": {
            "type": "object",
            "properties": {
                "ticks": {"type": "integer", "minimum": 1, "maximum": 10000},
                "inputs": {
                    "type": "object",
                    "properties": {
                        "left": {"type": "boolean"},
                        "right": {"type": "boolean"},
                        "jump": {"type": "boolean"},
                    },
                },
            },
            "required": ["ticks"],
        },
    },
    {
        "name": "query",
        "description": "查询世界中的实体。可按 kind 过滤，返回实体组件的 JSON 列表。",
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "description": "实体类型，如 player/platform/goal"},
                "fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "只返回指定字段，省略则返回全部",
                },
            },
        },
    },
    {
        "name": "spawn",
        "description": "在世界里生成一个新实体。组件必须是 JSON 可序列化的键值对。",
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string"},
                "components": {"type": "object", "description": "实体的组件字典"},
            },
            "required": ["kind", "components"],
        },
    },
    {
        "name": "get_state",
        "description": "返回完整世界的规范化状态快照（含状态哈希）。用于验证与存档。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "get_status",
        "description": "返回当前对局状态：running / won / dead，以及 tick 数。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "render",
        "description": "把当前世界渲染成 ASCII 画面（80x24）。@ 玩家 / # 平台 / G 终点 / . 空地。渲染不进入状态哈希。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "render_ansi",
        "description": "彩色 ANSI 渲染（80x24），按实体类型着色。渲染不进入状态哈希。",
        "parameters": {"type": "object", "properties": {}},
    },
]


# ---------- 工具实现 ----------
def _reset(engine: Engine, args: dict[str, Any]) -> dict[str, Any]:
    from . import platformer
    from .state import World

    seed = int(args.get("seed", 1))
    engine.seed = seed
    engine.world = World(seed)
    platformer.build_level(engine.world)
    return {"ok": True, "seed": seed, "state_hash": engine.state_hash}


def _step(engine: Engine, args: dict[str, Any]) -> dict[str, Any]:
    ticks = int(args.get("ticks", 1))
    inputs = args.get("inputs", {}) or {}
    engine.run(ticks, lambda _w: inputs)
    return {
        "ok": True,
        "ticks": ticks,
        "status": engine.world.status,
        "tick": engine.world.tick,
        "state_hash": engine.state_hash,
    }


def _query(engine: Engine, args: dict[str, Any]) -> dict[str, Any]:
    kind = args.get("kind")
    fields = args.get("fields")
    entities = [e.to_dict() for e in engine.world.all(kind)]
    if fields:
        entities = [
            {k: v for k, v in e.items() if k in fields or k == "id"} for e in entities
        ]
    return {"ok": True, "count": len(entities), "entities": entities}


def _spawn(engine: Engine, args: dict[str, Any]) -> dict[str, Any]:
    kind = args.get("kind")
    components = args.get("components", {})
    if not isinstance(kind, str) or not isinstance(components, dict):
        return {"ok": False, "error": "kind 必须是字符串，components 必须是对象"}
    entity = engine.world.spawn(kind=kind, **components)
    return {"ok": True, "id": entity.id, "state_hash": engine.state_hash}


def _get_state(engine: Engine, args: dict[str, Any]) -> dict[str, Any]:
    state = engine.export()
    return {"ok": True, "state": state, "state_hash": engine.state_hash}


def _get_status(engine: Engine, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": True,
        "status": engine.world.status,
        "tick": engine.world.tick,
        "seed": engine.seed,
    }


def _render(engine: Engine, args: dict[str, Any]) -> dict[str, Any]:
    from .render import render

    return {"ok": True, "ascii": render(engine.world), "width": 80, "height": 24}


def _render_ansi(engine: Engine, args: dict[str, Any]) -> dict[str, Any]:
    from .render import render_ansi

    return {"ok": True, "ansi": render_ansi(engine.world), "width": 80, "height": 24}


_IMPL: dict[str, Callable[[Engine, dict[str, Any]], dict[str, Any]]] = {
    "reset": _reset,
    "step": _step,
    "query": _query,
    "spawn": _spawn,
    "get_state": _get_state,
    "get_status": _get_status,
    "render": _render,
    "render_ansi": _render_ansi,
}


def call_tool(engine: Engine, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """统一的工具调用入口。参数或名字错误都返回结构化错误。"""
    handler = _IMPL.get(name)
    if handler is None:
        return {"ok": False, "error": f"未知工具: {name}", "available": list(_IMPL)}
    try:
        return handler(engine, arguments or {})
    except Exception as exc:  # noqa: BLE001 - 工具层要吞掉异常，返回给 AI 自行处理
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
