"""Web Engine 的 AI 工具层（MCP server, stdio JSON-RPC 2.0）。

AI 通过这套工具"做完整个游戏"：
  查预设 → 建场景 → 加实体/玩法 → 打包 → 截图自测 → 对照SPEC迭代

设计原则：AI 不写 three.js，只调这些结构化工具。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from scene import PRESETS, Scene, validate_scene  # noqa: E402

PROTOCOL = "2024-11-05"
SERVER_NAME = "web-game-engine"
SERVER_VERSION = "0.1.0"
PROJECTS = ROOT / "projects"

# 当前活跃场景（server 生命周期内保持）
_current: Scene | None = None
_current_path: Path | None = None


# ---------- 工具 schema ----------
TOOLS = [
    {
        "name": "list_presets",
        "description": "列出所有可用的质感预设（氛围/地形/水面/植被/后处理/手感）。建场景前先看有哪些选择。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "new_scene",
        "description": "创建新场景。title 是游戏标题，atmosphere 决定整体视觉基调。",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "atmosphere": {"type": "string", "description": "氛围预设名"},
                "terrain": {"type": "string", "description": "地形预设名"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "set_scene",
        "description": "设置场景属性：water/foliage/postfx/feel/goal/controls/clearRadius 等。",
        "parameters": {
            "type": "object",
            "properties": {
                "key": {"type": "string"},
                "value": {},
            },
            "required": ["key", "value"],
        },
    },
    {
        "name": "add_entity",
        "description": "添加实体（角色/目标/道具）。player 是玩家，goal_orb 是发光目标。",
        "parameters": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "shape": {"type": "string", "enum": ["humanoid", "orb"]},
                "color": {"type": "string"},
                "x": {"type": "number"}, "y": {"type": "number"}, "z": {"type": "number"},
            },
            "required": ["id"],
        },
    },
    {
        "name": "validate",
        "description": "校验场景是否完整可构建。返回问题列表，空表示通过。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "build",
        "description": "把当前场景打包成单 HTML 游戏文件。",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "项目名（英文，用于目录）"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "quality_checklist",
        "description": "返回质感验收清单（对标Fable5.2的可判定标准）。截图后逐条对照自检。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "scene_state",
        "description": "返回当前场景的完整 JSON 与构建历史。",
        "parameters": {"type": "object", "properties": {}},
    },
]


def rpc_result(id_value: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_value, "result": result}


def rpc_error(id_value: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_value, "error": {"code": code, "message": message}}


def handle_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    global _current, _current_path

    if name == "list_presets":
        return {"ok": True, "presets": PRESETS}

    if name == "new_scene":
        _current = Scene({
            "title": args.get("title", "Untitled"),
            "atmosphere": args.get("atmosphere", "mist-mountain"),
            "terrain": args.get("terrain", "rolling-hills"),
        })
        _current_path = None
        return {"ok": True, "scene": _current.to_dict()}

    if _current is None:
        return {"ok": False, "error": "请先调用 new_scene 创建场景"}

    if name == "set_scene":
        try:
            _current.set(args["key"], args["value"])
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "scene": _current.to_dict()}

    if name == "add_entity":
        entity_args = {k: v for k, v in args.items() if k != "name"}
        _current.add_entity(**entity_args)
        return {"ok": True, "scene": _current.to_dict()}

    if name == "validate":
        problems = validate_scene(_current.to_dict())
        return {"ok": True, "problems": problems, "passed": not problems}

    if name == "build":
        from build import build as build_html
        project_name = args.get("name", "game")
        project_dir = PROJECTS / project_name
        project_dir.mkdir(parents=True, exist_ok=True)
        scene_path = project_dir / "scene.json"
        _current.save(scene_path)
        html_path = project_dir / "game.html"
        out = build_html(scene_path, html_path)
        _current_path = out
        return {
            "ok": True,
            "html": str(out),
            "size_kb": round(out.stat().st_size / 1024, 1),
            "next": "用 capture.mjs 截图，对照 quality_checklist 自检",
        }

    if name == "quality_checklist":
        spec_path = ROOT / "spec" / "QUALITY_SPEC.md"
        return {"ok": True, "checklist": spec_path.read_text(encoding="utf-8")}

    if name == "scene_state":
        return {"ok": True, "scene": _current.to_dict(), "history": _current.history}

    return {"ok": False, "error": f"未知工具: {name}"}


def handle_request(request: dict[str, Any]) -> dict[str, Any] | None:
    if "id" not in request:
        return None
    rid = request["id"]
    method = request.get("method", "")

    if method == "initialize":
        return rpc_result(rid, {
            "protocolVersion": PROTOCOL,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        })
    if method == "ping":
        return rpc_result(rid, {})
    if method == "tools/list":
        return rpc_result(rid, {"tools": TOOLS})
    if method == "tools/call":
        params = request.get("params", {})
        result = handle_tool(params.get("name", ""), params.get("arguments") or {})
        return rpc_result(rid, {
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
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
