"""Native Engine 的 AI 工具层（MCP server, stdio JSON-RPC 2.0）。

AI 通过这套工具"做完整个游戏"，全程不写一行 Rust：
  查能力 → 建场景 → 加实体/调光调雾 → 渲染截图自测 → 迭代 → 开窗口/打包 dmg

闭环关键：render 工具调 Rust 离屏渲染，返回像素统计（亮度/非黑占比/色彩分箱），
AI 能据此判定画面质量，而不是盲改。

设计原则：AI 不写引擎代码，只调结构化工具。场景是数据，引擎是解释器。
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from scene_model import (  # noqa: E402
    MAX_ENTITIES, MODELS, MODEL_ROTATIONS, PRESETS, SCENE_FIELDS, SHAPES,
    blank_scene, new_entity, set_field, validate,
)

PROTOCOL = "2024-11-05"
SERVER_NAME = "native-game-engine"
SERVER_VERSION = "0.2.0"
PROJECTS = ROOT / "projects"
RENDER_BIN = ROOT / "target" / "release" / "native-engine"

# 当前活跃场景与渲染历史（server 生命周期内保持）
_current: dict[str, Any] | None = None
_history: list[dict[str, Any]] = []


# ---------- 工具 schema ----------
TOOLS = [
    {
        "name": "list_capabilities",
        "description": "列出引擎能力：支持的形状、场景参数、视觉预设、实体上限。建场景前先看。",
        "parameters": {"type": "object", "properties": {}},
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
        "description": "添加实体。shape: plane/cube/sphere；emissive>0 触发 bloom；metallic=1 是金属。",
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
                "size": {"type": "number", "description": "plane 半边长"},
                "radius": {"type": "number", "description": "sphere 半径"},
            },
            "required": ["id", "shape"],
        },
    },
    {
        "name": "add_model",
        "description": "加载 glTF PBR 模型（有真实纹理/法线/金属度）。model 用内置名字或自定义 .gltf 路径；自动转正坐标系。",
        "parameters": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "model": {"type": "string", "description": "damaged-helmet 或 .gltf 路径"},
                "position": {"type": "array", "items": {"type": "number"}},
                "scale": {"type": "array", "items": {"type": "number"}},
                "spin": {"type": "number"},
                "rotation": {"type": "array", "items": {"type": "number"}, "description": "欧拉角度 [x,y,z]，不传则用模型预设"},
            },
            "required": ["id", "model"],
        },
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
        "name": "render",
        "description": "关键工具：渲染当前场景为 PNG 并返回像素统计（亮度/非黑占比/色彩数）。AI 据此判断画面质量并迭代。",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "项目名（英文，用于目录）"},
                "time": {"type": "number", "description": "动画时间参数，默认 1.5"},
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
        "name": "launch_window",
        "description": "在当前场景启动原生窗口（交互验收）。返回进程信息；窗口需用户自己看。",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "package",
        "description": "把当前场景打包成 macOS dmg（含场景资源，双击进窗口模式）。",
        "parameters": {"type": "object", "properties": {}},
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


def handle_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    global _current, _history

    if name == "list_capabilities":
        return {
            "ok": True,
            "shapes": list(SHAPES),
            "scene_fields": SCENE_FIELDS,
            "presets": list(PRESETS),
            "models": list(MODELS),
            "max_entities": MAX_ENTITIES,
            "render_pipeline": "ShadowDepths → Sky → BasePass(HDR) → Bloom → Tonemap",
        }

    if name == "new_scene":
        _current = blank_scene(args.get("name", "untitled"), args.get("preset", "mist-mountain"))
        _history = []
        return {"ok": True, "scene": _current, "next": "用 add_entity 加物体，然后 render 看画面"}

    scene = _ensure_scene()
    assert scene is not None

    if name == "set_scene":
        try:
            set_field(scene, args["key"], args["value"])
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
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
        scene["entities"].append(ent)
        return {"ok": True, "entity": ent, "count": len(scene["entities"])}

    if name == "add_model":
        if len(scene["entities"]) >= MAX_ENTITIES:
            return {"ok": False, "error": f"实体数已达上限 {MAX_ENTITIES}"}
        model_key = args["model"]
        # 内置名字 → 路径；自定义路径直接用
        path = MODELS.get(model_key, model_key)
        rotation = args.get("rotation", MODEL_ROTATIONS.get(model_key, [0.0, 0.0, 0.0]))
        try:
            ent = new_entity(
                args["id"], "cube",  # shape 只是占位，引擎读 model 字段
                model=path, rotation=rotation,
                **{k: v for k, v in args.items() if k not in ("id", "model", "rotation")},
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if any(e["id"] == ent["id"] for e in scene["entities"]):
            return {"ok": False, "error": f"实体 id 重复: {ent['id']}"}
        scene["entities"].append(ent)
        return {"ok": True, "entity": ent, "note": "glTF 模型将在 render 时加载纹理并渲染"}

    if name == "remove_entity":
        before = len(scene["entities"])
        scene["entities"] = [e for e in scene["entities"] if e["id"] != args.get("id")]
        removed = before - len(scene["entities"])
        return {"ok": removed > 0, "removed": removed, "count": len(scene["entities"])}

    if name == "validate":
        problems = validate(scene)
        return {"ok": True, "passed": not problems, "problems": problems}

    if name == "render":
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
        # AI 可判定的画面诊断
        diag = []
        if stats.get("avg_luma", 0) < 15:
            diag.append("画面过暗，可能光照不足或全黑")
        if stats.get("avg_luma", 0) > 240:
            diag.append("画面过曝")
        if stats.get("color_bins", 0) < 4:
            diag.append("色彩过于单一，可能是纯色画面")
        _history.append({"tool": "render", "name": args.get("name", "render"), "stats": stats})
        return {
            "ok": True,
            "png": str(png_path),
            "scene_json": str(scene_path),
            "stats": stats,
            "diagnosis": diag or ["画面亮度与色彩分布正常"],
            "next": "查看 png 截图，对照画面调整场景后再次 render",
        }

    if name == "scene_state":
        return {"ok": True, "scene": _current, "history": _history}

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
