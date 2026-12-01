#!/usr/bin/env python3
"""AGX 互操作层 —— Python 侧加载 .agx / 执行其中的 Python 脚本调用。

双向：
  .agx → Python：编译器输出的 scripts=[{t,path,func}]，在这里按时间轴执行
  Python → .agx：load()/compile() 调 Rust 编译器，拿回 scene JSON

AI 写 .agx 少写样板；复杂逻辑（图像算法、外部 API）用 Python 兜底。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import tempfile
from collections import OrderedDict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
AGXC = ROOT / "target" / "release" / "agxc"
REGISTRY = ROOT / "tools" / "model_registry.json"

# 进程内编译缓存：AI 迭代时反复编译同一段源码，命中后从 ~4ms 降到 ~0。
# LRU 上限 128，避免长会话内存膨胀；错误结果也缓存（同样错误不必重编）。
_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_CACHE_MAX = 128
_CACHE_STATS = {"hit": 0, "miss": 0}


def _run_compiler(src_path: str | Path, registry: str | Path | None = None) -> dict[str, Any]:
    """调 Rust 编译器，返回完整结果（ok + scene + scripts 或 ok=false + 错误）。"""
    if not AGXC.exists():
        return {"ok": False, "error": f"编译器不存在: {AGXC}",
                "next": "cd 项目根 && cargo build --release --bin agxc"}
    cmd = [str(AGXC), str(src_path)]
    if registry is not None:
        cmd += ["--registry", str(registry)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), timeout=30)
        return json.loads(proc.stdout.strip())
    except Exception as exc:
        return {"ok": False, "error": f"编译器调用失败: {exc}",
                "next": "检查 .agx 语法；cargo build --release --bin agxc"}


def compile_source(src: str, registry: str | Path | None = None) -> dict[str, Any]:
    """编译 .agx 源码字符串（带 LRU 缓存）。"""
    import tempfile
    reg = str(registry or REGISTRY)
    key = hashlib.sha256((src + "\x00" + reg).encode("utf-8")).hexdigest()
    if key in _CACHE:
        _CACHE_STATS["hit"] += 1
        _CACHE.move_to_end(key)
        r = dict(_CACHE[key])
        r["_cached"] = True
        return r
    _CACHE_STATS["miss"] += 1
    with tempfile.NamedTemporaryFile("w", suffix=".agx", delete=False, encoding="utf-8") as f:
        f.write(src)
        tmp = f.name
    try:
        result = _run_compiler(tmp, reg)
    finally:
        Path(tmp).unlink(missing_ok=True)
    _CACHE[key] = result
    if len(_CACHE) > _CACHE_MAX:
        _CACHE.popitem(last=False)
    return result


def cache_stats() -> dict[str, int]:
    """缓存命中统计——AI 可自查迭代效率。"""
    return {"hit": _CACHE_STATS["hit"], "miss": _CACHE_STATS["miss"],
            "size": len(_CACHE), "max": _CACHE_MAX}


def run_vm(source: str | None = None, *, path: str | None = None,
           frames: int = 10, dt: float = 1.0/60.0) -> dict[str, Any]:
    """运行时模式：跑 N 帧 _update(dt)，返回跨帧状态轨迹。
    source/path 二选一；source 优先（AI 直接传代码）。
    """
    if not AGXC.exists():
        return {"ok": False, "error": f"编译器不存在: {AGXC}",
                "next": "cd 项目根 && cargo build --release --bin agxc"}
    if source:
        p = Path(tempfile.mkstemp(suffix=".agx")[1])
        p.write_text(source, encoding="utf-8")
    elif path:
        p = Path(path)
    else:
        return {"ok": False, "error": "run_vm 需要 source 或 path",
                "next": "传 source 字符串或 path 文件路径"}
    try:
        proc = subprocess.run([str(AGXC), "--vm", str(p), "--frames", str(frames),
                               "--dt", repr(dt)], capture_output=True, text=True,
                              cwd=str(ROOT), timeout=30)
        try:
            r = json.loads(proc.stdout.strip())
        except json.JSONDecodeError:
            return {"ok": False, "error": "VM 输出不是 JSON",
                    "stderr": proc.stderr.strip()[:400]}
        if proc.returncode != 0 and r.get("ok"):
            r["ok"] = False
        return r
    except Exception as exc:
        return {"ok": False, "error": f"VM 运行失败: {exc}"}
    finally:
        if source:
            p.unlink(missing_ok=True)


def capabilities() -> dict[str, Any]:
    """引擎真实能力清单——从 Rust 编译器单一数据源读，AI 不用猜/读文档。"""
    if not AGXC.exists():
        return {"ok": False, "error": f"编译器不存在: {AGXC}",
                "next": "cd 项目根 && cargo build --release --bin agxc"}
    try:
        proc = subprocess.run([str(AGXC), "--capabilities"], capture_output=True,
                              text=True, cwd=str(ROOT), timeout=10)
        r = json.loads(proc.stdout.strip())
        r["ok"] = True
        return r
    except Exception as exc:
        return {"ok": False, "error": f"能力查询失败: {exc}",
                "next": "cargo build --release --bin agxc"}


def compile(path: str | Path, registry: str | Path | None = None) -> dict[str, Any]:
    """编译 .agx 文件 → {ok, scene, scripts, warnings}。"""
    p = Path(path)
    if not p.exists():
        return {"ok": False, "error": f"找不到 .agx 文件: {p}",
                "next": "检查路径；示例在 agx/examples/"}
    return _run_compiler(p, registry or REGISTRY)


def load(path: str | Path) -> dict[str, Any]:
    """加载 .agx 并返回编译结果（别名，语义更直观）。"""
    return compile(path)


def _load_py_module(path: str | Path):
    """按路径加载 Python 模块（相对项目根）。"""
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    if not p.exists():
        raise FileNotFoundError(f"Python 脚本不存在: {p}")
    spec = importlib.util.spec_from_file_location(p.stem, p)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载 Python 脚本: {p}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_scripts(scripts: list[dict[str, Any]], at_time: float | None = None,
                scene: dict[str, Any] | None = None, **kwargs) -> list[dict[str, Any]]:
    """执行 .agx 编译输出里的 Python 脚本绑定。

    at_time=None 执行全部；否则只执行 t<=at_time 的（按时间轴推进）。
    每个脚本函数签名：func(scene, **kwargs) -> 任意（返回值记进结果）。
    """
    out = []
    for binding in scripts:
        t = float(binding.get("t", 0.0))
        if at_time is not None and t > at_time:
            continue
        path, func = binding.get("path"), binding.get("func")
        try:
            mod = _load_py_module(path)
            fn = getattr(mod, func, None)
            if fn is None:
                out.append({"t": t, "path": path, "func": func,
                            "ok": False, "error": f"脚本里没有函数 {func}()"})
                continue
            result = fn(scene=scene, **kwargs) if scene is not None else fn(**kwargs)
            out.append({"t": t, "path": path, "func": func, "ok": True, "result": result})
        except Exception as exc:
            out.append({"t": t, "path": path, "func": func,
                        "ok": False, "error": str(exc)[:200]})
    return out


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "error": "用法: agx.py <file.agx> | --scripts <file.agx>"},
                         ensure_ascii=False))
        sys.exit(1)
    if sys.argv[1] == "--scripts" and len(sys.argv) > 2:
        r = compile(sys.argv[2])
        print(json.dumps(run_scripts(r.get("scripts", []), scene=r.get("scene")),
                         ensure_ascii=False, indent=2))
    else:
        print(json.dumps(compile(sys.argv[1]), ensure_ascii=False, indent=2))
