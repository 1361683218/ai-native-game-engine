#!/usr/bin/env python3
"""声明式场景表达（SceneSpec）编译器 —— AI 和引擎之间的桥梁。

为什么需要这层：
  AI 说的是意图（"夜景铁塔特写"），引擎吃的是参数（fog.density=0.01,
  camera.height=6, target_y=17...）。67 个字段 × 39 个工具逼着 AI 学机器语言。
  这层让 AI 只写声明式意图，编译器负责展开、校验、补全、出执行计划。

三个约束同时满足：
  AI   —— 表达短、语义化、允许缺省（编译器补全）
  引擎 —— 输出就是现有 scene JSON，不改一行 Rust
  性能 —— 编译期一次性校验 + 成本预估，错误不流到渲染；减少 AI 往返

语义词汇表在 scene_spec.json（数据，不是代码）——加新 mood/shot 不用改这里。

用法：
  compile_spec({"name":"x","subject":"eiffel-tower","intent":{"mood":"night","shot":"hero"}})
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
VOCAB_PATH = HERE / "scene_spec.json"

import sys  # noqa: E402
sys.path.insert(0, str(HERE))

from asset_info import describe as describe_asset  # noqa: E402
from camera_framing import suggest_fix  # noqa: E402
from camera_path import build_camera_path  # noqa: E402
from engine_catalog import search as search_catalog  # noqa: E402
from scene_doctor import examine as examine_scene  # noqa: E402
from scene_model import (  # noqa: E402
    FOG_PRESETS, MODELS, PRESETS, SKY_PRESETS, apply_patch,
    blank_scene, new_entity,
)


def load_vocab() -> dict[str, Any]:
    return json.loads(VOCAB_PATH.read_text(encoding="utf-8"))


def _normalize(word: str, vocab: dict[str, Any]) -> str | None:
    w = str(word).strip().lower()
    aliases = vocab.get("aliases", {})
    if w in aliases:
        return aliases[w]
    for group in ("moods", "shots", "quality"):
        if w in vocab.get(group, {}):
            return w
    return None


def _resolve_subject(subject: str) -> tuple[str, dict[str, Any] | None]:
    """subject → 模型路径 + 元数据。先查注册表，再查检索目录。"""
    if subject in MODELS:
        p = MODELS[subject]
        try:
            return p, describe_asset(ROOT / p)
        except Exception:
            return p, None
    # 用 search 找候选（复用 L2 检索，而不是让 AI 手动找路径）
    r = search_catalog(subject, kind="asset", limit=3)
    for hit in r.get("hits", []):
        path = hit.get("path")
        if path:
            try:
                info = describe_asset(ROOT / path)
                return path, info
            except Exception:
                continue
    raise ValueError(f"找不到主体 '{subject}'：注册表和资产目录都没匹配。"
                     "先用 search(query) 看有哪些资产，别编模型名")


def compile_spec(spec: dict[str, Any], vocab: dict[str, Any] | None = None) -> dict[str, Any]:
    """把声明式 spec 编译成完整 scene JSON + 执行计划 + 体检 + 成本预估。

    不修改任何全局状态，纯函数。execute 由调用方（MCP handler）决定。
    """
    vocab = vocab or load_vocab()
    name = spec.get("name", "untitled")
    intent = spec.get("intent", {}) or {}
    constraints = spec.get("constraints", {}) or {}
    warnings: list[str] = []
    plan: list[str] = []

    if not isinstance(intent, dict):
        raise ValueError("intent 必须是对象")
    subject = spec.get("subject") or intent.get("subject")
    if not subject:
        raise ValueError("spec 需要 subject（模型名或可检索描述）")

    # 1) 解析语义词（中英文 alias）
    raw_mood = str(intent.get("mood", "night"))
    raw_shot = str(intent.get("shot", "steady"))
    mood = _normalize(raw_mood, vocab) or raw_mood
    shot = _normalize(raw_shot, vocab) or raw_shot
    if mood not in vocab.get("moods", {}):
        raise ValueError(f"未知 mood '{raw_mood}'；可选 {list(vocab['moods'])} "
                         f"或别名 {list(vocab.get('aliases', {}))[:8]}")
    if shot not in vocab.get("shots", {}):
        raise ValueError(f"未知 shot '{raw_shot}'；可选 {list(vocab['shots'])}")
    mood_cfg = vocab["moods"][mood]
    shot_cfg = vocab["shots"][shot]

    # 2) subject → 路径 + bbox（编译期就算 scale，不让 AI 手猜）
    model_path, info = _resolve_subject(str(subject))
    target_h = float(intent.get("height") or constraints.get("height") or 0)
    if info and info.get("height"):
        natural_h = float(info["height"])
        scale = round(target_h / natural_h, 6) if target_h > 0 else 1.0
    else:
        natural_h = 0.0
        scale = 1.0
        warnings.append("无法读取模型尺寸，scale 用 1.0；用 asset_info(path) 确认")

    # 3) 建场景（纯函数，全用现有 API）
    scene = blank_scene(name, mood_cfg.get("preset", "mist-mountain"))
    scene["description"] = f"{mood} · {shot} · {subject}（SceneSpec 编译）"
    if mood_cfg.get("sky") and mood_cfg["sky"] in SKY_PRESETS:
        sky = dict(SKY_PRESETS[mood_cfg["sky"]])
        scene["sky"] = {"procedural": True, **sky}
    if mood_cfg.get("fog") and mood_cfg["fog"] in FOG_PRESETS:
        scene = apply_patch(scene, {"set": dict(FOG_PRESETS[mood_cfg["fog"]])})

    # 4) 放主体 + 按包围盒取景（复用 frame_subject 的公式）
    entity = new_entity("subject", "cube", model=model_path, scale=[scale] * 3)
    scene["entities"].append(entity)
    fill = float(intent.get("fill") or shot_cfg.get("fill") or 0.78)
    path_name = shot_cfg.get("path", "hold_push")
    try:
        built = build_camera_path(path_name)
        scene.setdefault("camera", {}).update(built)
    except ValueError as exc:
        raise ValueError(f"运镜预设 {path_name} 无效: {exc}")
    if info and info.get("bbox_min") and info.get("bbox_max"):
        bmin = [info["bbox_min"][i] * scale for i in range(3)]
        bmax = [info["bbox_max"][i] * scale for i in range(3)]
        fix = suggest_fix(bmin, bmax, scene["camera"], margin=1.15)
        for k, v in fix.items():
            leaf = k.split(".")[-1]
            if leaf in scene["camera"]:
                scene["camera"][leaf] = v
        for kf in scene["camera"].get("path", []):
            for k, v in fix.items():
                leaf = k.split(".")[-1]
                if leaf in kf:
                    kf[leaf] = v

    # 5) 编译期体检 —— 错误不流到渲染
    qa = examine_scene(scene, MODELS)
    if qa.get("verdict") == "needs_fixes":
        hard = [f for f in qa["findings"] if f["level"] == "error"]
        raise ValueError("SceneSpec 编译失败，场景体检发现硬伤：" +
                         "; ".join(f["message"] for f in hard[:3]) +
                         "。修正 spec 后重试（别硬渲染）")

    # 6) 执行计划 + 成本预估
    quality = str(constraints.get("quality", "draft"))
    qname = _normalize(quality, vocab) or quality
    qcfg = vocab.get("quality", {}).get(qname, vocab["quality"]["draft"])
    frames = int(constraints.get("frames") or qcfg.get("frames", 48))
    tris = int(info.get("triangles", 0)) if info else 0
    # 实测约 0.6s/帧（19k 三角形），按面数线性粗估，只做量级提示
    est_s = round(frames * 0.6 * max(0.3, tris / 19000), 1)
    plan.extend([
        f"subject={subject} → {model_path} (高 {natural_h:.1f} × scale {scale})",
        f"mood={mood} → preset={mood_cfg.get('preset')}, sky={mood_cfg.get('sky')}, fog={mood_cfg.get('fog')}",
        f"shot={shot} → path={path_name}, fill={fill:.0%}",
        f"体检 verdict={qa['verdict']}（error={qa['counts']['error']} warning={qa['counts']['warning']}）",
        f"出片 {frames} 帧 / {qcfg.get('fps')}fps / {qcfg.get('width')}×{qcfg.get('height')}，约 {est_s}s",
    ])
    return {
        "ok": True, "spec": spec, "resolved": {
            "mood": mood, "shot": shot, "quality": qname,
            "model_path": model_path, "scale": scale,
            "natural_height": round(natural_h, 3), "target_height": target_h or None,
        },
        "scene": scene,
        "scene_json_chars": len(json.dumps(scene, ensure_ascii=False)),
        "qa": {"verdict": qa["verdict"], "counts": qa["counts"],
               "findings": [{"level": f["level"], "code": f["code"],
                             "message": f["message"]} for f in qa["findings"]]},
        "estimate": {"frames": frames, "fps": qcfg.get("fps"),
                     "width": qcfg.get("width"), "height": qcfg.get("height"),
                     "seconds": est_s, "triangles": tris},
        "plan": plan, "warnings": warnings,
        "next": "compile 只产出计划；确认后 execute=true 真正渲染/出片",
    }


def compile_auto(spec: dict[str, Any], vocab: dict[str, Any] | None = None) -> dict[str, Any]:
    """版本路由：按 agix 格式声明（顶层 'agix' 字段）决定 v1/v2。

    声明优先且有校验——声明与结构冲突会当场报错，不再靠猜。
    裸 spec（AI 直接传对象、未落盘）由 ensure 按结构自动补声明，保持兼容。
    延迟导入避免 spec_v2 ↔ scene_spec 循环。
    """
    from agix_format import ensure, validate
    from spec_v2 import compile_v2

    check = validate(spec, require=False)
    if not check["ok"]:
        raise ValueError(check["error"])
    normalized = ensure(spec)  # 注入声明；声明与结构冲突时 validate 已拦下
    if check["version"] == "2":
        return compile_v2(normalized, vocab)
    return compile_spec(normalized, vocab)


if __name__ == "__main__":
    s = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")) if len(sys.argv) > 1 else {
        "name": "demo", "subject": "eiffel-tower",
        "intent": {"mood": "夜景", "shot": "特写", "height": 33},
    }
    out = compile_spec(s)
    print(json.dumps({k: v for k, v in out.items() if k != "scene"},
                     ensure_ascii=False, indent=2))
