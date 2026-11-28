#!/usr/bin/env python3
"""SceneSpec 落盘层 —— .spec 格式的读写与校验。

后缀约定：
  .spec  —— 声明式意图（人/AI 写，短，语义化）
  .json  —— 编译后的引擎场景（编译器产，引擎吃）

存在 specs/ 目录，和 scenes/ 分开：一眼能分清"意图"和"产物"。

保存前强制干跑编译（plan-only）——坏 spec 拒绝落盘。
这保证 specs/ 里每个文件都能编译成可渲染场景，不会出现"存了但用不了"。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from scene_spec import compile_auto

ROOT = Path(__file__).resolve().parent.parent
SPEC_DIR = ROOT / "specs"
SUFFIX = ".spec"
SAFE_NAME = re.compile(r"[^A-Za-z0-9_-]")


def _display(p: Path) -> str:
    """存储目录可被替换（测试临时目录），别硬 relative_to(ROOT) 崩掉。"""
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        return str(p)


def _spec_path(name: str) -> Path:
    """接受 'foo' / 'foo.spec' / 绝对路径，统一解析到 specs/<name>.spec。"""
    raw = str(name).strip()
    if raw.endswith(SUFFIX):
        raw = raw[:-len(SUFFIX)]
    safe = SAFE_NAME.sub("_", Path(raw).name)
    if not safe:
        raise ValueError("spec 名不能为空")
    return SPEC_DIR / f"{safe}{SUFFIX}"


def save_spec(name: str, spec: dict[str, Any] | None = None,
              overwrite: bool = True) -> dict[str, Any]:
    """保存 spec。保存前干跑编译校验，坏 spec 不落盘。"""
    if not isinstance(spec, dict):
        return {"ok": False, "error": "spec 必须是对象",
                "next": "spec={name, subject, intent:{mood,shot,height}}"}
    path = _spec_path(name)
    if path.exists() and not overwrite:
        return {"ok": False, "error": f"spec {path.stem} 已存在",
                "next": "换名字，或 overwrite=true 覆盖"}
    # 用文件名做 spec.name，保持一致（除非调用方显式给了 name）
    payload = dict(spec)
    payload.setdefault("name", path.stem)
    # 干跑：编译失败就拒绝保存
    try:
        compiled = compile_auto(payload)
    except ValueError as exc:
        return {"ok": False, "error": f"spec 校验失败，拒绝保存: {exc}",
                "next": "修好后重试；不确定 mood/shot 看 list_capabilities(brief=true).vocab"}
    SPEC_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # v1 返回 resolved，v2 返回 variants —— 预览要兼容两种形状
    if compiled.get("version") == 2:
        first = next(iter(compiled["variants"].values()), {})
        r = first.get("resolved", {})
        preview = {"version": 2, "variants": list(compiled["variants"]),
                   "shots": len(compiled.get("timeline", [])),
                   "first_mood": r.get("mood"), "first_shot": r.get("shot")}
    else:
        r = compiled.get("resolved", {})
        preview = {"version": 1, "mood": r.get("mood"), "shot": r.get("shot"),
                   "model": r.get("model_path")}
    return {
        "ok": True, "name": path.stem, "path": _display(path),
        "suffix": SUFFIX, "chars": len(json.dumps(payload, ensure_ascii=False)),
        "preview": preview,
        "next": f"compile_scene(spec_file='{path.stem}') 编译；或直接 execute",
    }


def load_spec(name: str) -> dict[str, Any]:
    """读取 .spec 文件。"""
    path = _spec_path(name)
    if not path.exists():
        return {"ok": False, "error": f"找不到 spec: {_display(path)}",
                "next": "list_specs() 看有哪些存档"}
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"ok": False, "error": f"spec 解析失败: {exc}",
                "next": "检查 .spec 文件是否为合法 JSON"}
    return {"ok": True, "name": path.stem, "path": _display(path),
            "spec": spec, "next": "compile_scene(spec=<读到的 spec>) 编译"}


def list_specs() -> dict[str, Any]:
    """列出所有 .spec 文件。"""
    if not SPEC_DIR.exists():
        return {"ok": True, "count": 0, "specs": [],
                "next": "save_spec(name, spec) 存第一个意图"}
    out = []
    for p in sorted(SPEC_DIR.glob(f"*{SUFFIX}")):
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
            intent = s.get("intent", {}) or {}
            out.append({
                "name": p.stem, "subject": s.get("subject"),
                "mood": intent.get("mood"), "shot": intent.get("shot"),
                "chars": p.stat().st_size,
            })
        except Exception as exc:
            out.append({"name": p.stem, "error": str(exc)[:80]})
    return {"ok": True, "count": len(out), "specs": out,
            "suffix": SUFFIX, "dir": _display(SPEC_DIR),
            "next": "load_spec(name) 读取；compile_scene(spec_file=name) 编译"}


def validate_spec(spec: dict[str, Any]) -> dict[str, Any]:
    """只校验不落盘——返回编译预览或明确错误。"""
    if not isinstance(spec, dict):
        return {"ok": False, "error": "spec 必须是对象", "next": "见 list_capabilities(brief=true).vocab"}
    try:
        c = compile_auto(spec)
    except ValueError as exc:
        return {"ok": False, "error": str(exc),
                "next": "mood/shot 看 vocab；subject 先 search(query) 查"}
    if c.get("version") == 2:
        return {"ok": True, "version": 2, "variants": list(c["variants"]),
                "timeline": c["timeline"], "totals": c["totals"],
                "meta_warnings": c["meta_warnings"], "plan": c["plan"],
                "next": "确认变体/分镜后 save_spec 落盘，或 compile_scene(spec, execute=true) 出片"}
    return {"ok": True, "version": 1, "resolved": c["resolved"], "qa": c["qa"]["verdict"],
            "estimate": c["estimate"], "plan": c["plan"],
            "next": "save_spec(name, spec) 落盘，或 compile_scene(spec, execute=true) 直接执行"}


if __name__ == "__main__":
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "list":
        print(json.dumps(list_specs(), ensure_ascii=False, indent=2))
    elif cmd == "load" and len(sys.argv) > 2:
        print(json.dumps(load_spec(sys.argv[2]), ensure_ascii=False, indent=2))
    else:
        print("用法: spec_store.py list | load <name>")
