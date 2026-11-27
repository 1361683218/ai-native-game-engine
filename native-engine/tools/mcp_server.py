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
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from scene_model import (  # noqa: E402
    MAX_ENTITIES, MAX_POINT_LIGHTS, MODELS, MODEL_ROTATIONS, PRESETS, SCENE_FIELDS, SHAPES,
    blank_scene, new_entity, new_light, set_field, validate,
)

PROTOCOL = "2024-11-05"
SERVER_NAME = "native-game-engine"
SERVER_VERSION = "0.2.0"
PROJECTS = ROOT / "projects"
RENDER_BIN = ROOT / "target" / "release" / "native-engine"

# 当前活跃场景与渲染历史（server 生命周期内保持）
_current: dict[str, Any] | None = None
_history: list[dict[str, Any]] = []
_last_diagnosis: dict[str, Any] | None = None

# 给 AI 的引导：按场景类型直接抄相机参数，避免「建完发现只看得到头盔顶」这类返工
CAMERA_RECIPES: dict[str, dict[str, float]] = {
    "model_closeup": {"camera.distance": 4.5, "camera.height": 1.2, "camera.target_y": 1.0},
    "wide_scene": {"camera.distance": 13.0, "camera.height": 6.0, "camera.target_y": 2.0},
    "low_angle": {"camera.distance": 8.0, "camera.height": 0.8, "camera.target_y": 1.5},
}
WORKFLOW = [
    "1) new_scene(name, preset) 定视觉基调",
    "2) 先用 set_scene 调相机（可直接套 camera_recipes；相机不对，后面全白调）",
    "3) add_model / add_entity 放主体（最多 8 个实体）",
    "4) validate 校验 → render 看画面与诊断",
    "5) 不满意就照 suggestions 调参再 render，不要盲改",
    "6) launch_window / package 交付",
]


def diagnose(stats: dict[str, Any]) -> dict[str, Any]:
    """把构图级像素统计翻译成 AI 能判断、能执行的建议。"""
    problems: list[str] = []
    suggestions: list[str] = []
    luma = float(stats.get("avg_luma", 0.0))
    grid = stats.get("grid_luma", [])
    tone = stats.get("tone", [0.0, 0.0, 0.0])
    dominant = stats.get("dominant", [])

    if luma < 15:
        problems.append(f"画面几乎全黑（平均亮度 {luma:.1f}）")
        suggestions.append("set_scene post.exposure 提到 2~3，或 light.intensity 加大")
    elif luma > 235:
        problems.append(f"画面过曝（平均亮度 {luma:.1f}）")
        suggestions.append("set_scene post.exposure 降到 0.5~0.8")
    if stats.get("color_bins", 99) < 4:
        problems.append("色彩过于单一，可能是纯色画面")
    if len(tone) == 3:
        if tone[2] > 0.35:
            problems.append(f"高光占比 {tone[2]:.0%} 偏高，可能过曝")
            suggestions.append("降低 post.bloom_intensity 或 post.exposure")
        if tone[0] > 0.60:
            problems.append(f"暗部占比 {tone[0]:.0%} 偏高")
            suggestions.append("检查 light.intensity，或提高 post.exposure")
    if len(grid) == 9:
        center = float(grid[4])
        contrast = (luma - center) / max(luma, 1.0)
        if contrast < 0.12:
            problems.append(f"主体不显著：中心区域亮度 {center:.0f} 与全图 {luma:.0f} 接近")
            suggestions.append(
                "主体可能太远/太小或偏离中心：套 camera_recipes.model_closeup"
                "（distance 4.5 / height 1.2 / target_y 1.0），或拉近 camera.distance"
            )
        elif contrast > 0.45:
            problems.append(f"中心主体突出（亮度对比 {contrast:.0%}），构图良好")
    if dominant:
        top = dominant[0]
        ratio = float(top.get("ratio", 0.0))
        if ratio > 0.90:
            problems.append(f"单一颜色占画面 {ratio:.0%}，画面偏空")
            suggestions.append("拉近相机或增加实体填充画面")

    hard = [p for p in problems if "构图良好" not in p]
    return {
        "problems": problems or ["画面亮度与色彩分布正常"],
        "suggestions": suggestions,
        "good": not hard,
    }


# ---------- 工具 schema ----------
TOOLS = [
    {
        "name": "list_capabilities",
        "description": "列出引擎能力：形状、场景参数、视觉预设、模型、实体上限，以及推荐工作流和相机配方。建场景前先看。",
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
    global _current, _history, _last_diagnosis

    if name == "list_capabilities":
        return {
            "ok": True,
            "shapes": list(SHAPES),
            "scene_fields": SCENE_FIELDS,
            "presets": list(PRESETS),
            "models": list(MODELS),
            "max_entities": MAX_ENTITIES,
            "max_point_lights": MAX_POINT_LIGHTS,
            "render_pipeline": "ShadowDepths → Sky → BasePass(HDR) → Bloom → Tonemap",
            "workflow": WORKFLOW,
            "camera_recipes": CAMERA_RECIPES,
            "diagnosis_fields": ["avg_luma", "grid_luma(3x3)", "tone[shadow,mid,highlight]", "dominant(top4)"],
        }

    if name == "new_scene":
        _current = blank_scene(args.get("name", "untitled"), args.get("preset", "mist-mountain"))
        _history = []
        _last_diagnosis = None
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
        lights.append(light)
        return {"ok": True, "light": light, "count": len(lights),
                "note": "延迟渲染：点光源在光照 pass 生效，不增加几何 pass 成本"}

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
        # 构图级诊断 + 可执行建议
        diag = diagnose(stats)
        _last_diagnosis = {"name": args.get("name", "render"), "stats": stats, **diag}
        _history.append({"tool": "render", "name": args.get("name", "render"), "stats": stats})
        result: dict[str, Any] = {
            "ok": True,
            "png": str(png_path),
            "scene_json": str(scene_path),
            "stats": stats,
            "diagnosis": diag["problems"],
            "suggestions": diag["suggestions"],
            "next": "看渲染图（image content）；按 suggestions 调参后再次 render，不要盲改",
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

    if name == "scene_state":
        return {"ok": True, "scene": _current, "history": _history, "last_diagnosis": _last_diagnosis}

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
        content: list[dict[str, Any]] = [{
            "type": "text", "text": json.dumps(result, ensure_ascii=False),
        }]
        image = result.pop("_image", None)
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
