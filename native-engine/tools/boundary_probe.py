#!/usr/bin/env python3
"""能力边界探测——找出引擎/AGX 的真实天花板，不是猜。

维度：实体规模 / 帧数长度 / 状态复杂度 / 实体池容量 / 循环深度 / 数组索引。
每项实测：能跑就报上限，跑不动就报第一处失败点（带错误）。
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
AGXC = ROOT / "target/release/agxc"


def run(source: str, frames: int, held: str = "", timeout: int = 60) -> dict[str, Any]:
    with tempfile.NamedTemporaryFile("w", suffix=".agx", delete=False) as f:
        f.write(source); path = f.name
    cmd = [str(AGXC), "--vm", path, "--frames", str(frames), "--dt", "0.033"]
    if held: cmd += ["--input", held]
    t = time.time()
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), timeout=timeout)
        d = json.loads(r.stdout)
        d["elapsed"] = round(time.time() - t, 2)
        return d
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"超时 {timeout}s", "elapsed": timeout}
    except json.JSONDecodeError:
        return {"ok": False, "error": "非 JSON 输出"}


def probe_entities() -> dict:
    """实体规模上限。"""
    out = {}
    for n in (100, 500, 1000, 2000):
        lines = [f'    add_entity("e{i}", "cube", Vector3({i%20},1,{i//20}))'
                 for i in range(n)]
        src = 'scene "scale":\n    quality draft\nfunc _ready():\n' + "\n".join(lines) + \
              '\nfunc _update(dt):\n    persist t=0\n    t=t+dt\n'
        r = run(src, 5, timeout=90)
        out[str(n)] = {"ok": r.get("ok", False), "elapsed": r.get("elapsed"),
                       "error": str(r.get("error", ""))[:120]}
    return out


def probe_frames() -> dict:
    """长流程上限。"""
    src = '''scene "long":
    quality draft
func _ready():
    add_entity("p","cube",Vector3(0,1,0))
func _update(dt):
    persist t=0
    t=t+dt
'''
    out = {}
    for n in (300, 1000, 3000, 10000):
        r = run(src, n, timeout=90)
        out[str(n)] = {"ok": r.get("ok", False), "elapsed": r.get("elapsed"),
                       "frames": len(r.get("trace", [])),
                       "error": str(r.get("error", ""))[:120]}
    return out


def probe_pool() -> dict:
    """实体池容量（运行时激活规模）。"""
    out = {}
    for n in (50, 200, 500, 1000):
        src = f'''scene "pool":
    quality draft
func _ready():
    for i in range({n}):
        add_entity("obj"+str(i), "cube", Vector3(0,-100,0))
func _update(dt):
    persist spawned=0
    if spawned < {n}:
        pool_spawn("obj", spawned%20, 1, floor(spawned/20))
        spawned=spawned+1
'''
        r = run(src, 20, timeout=90)
        out[str(n)] = {"ok": r.get("ok", False), "elapsed": r.get("elapsed"),
                       "error": str(r.get("error", ""))[:120]}
    return out


def probe_state() -> dict:
    """复杂持久状态：数组/字典规模与索引。"""
    out = {}
    for n in (50, 200, 1000):
        src = f'''scene "state":
    quality draft
func _ready():
    add_entity("p","cube",Vector3(0,1,0))
func _update(dt):
    persist grid=[0,0,0,0,0]
    persist cache={{}}
    var idx = frame % {n}
    var key = str(idx)
    cache[key]=frame
'''
        r = run(src, 100, timeout=90)
        final = r.get("trace", [{}])[-1].get("vars", {}) if r.get("trace") else {}
        out[str(n)] = {"ok": r.get("ok", False), "elapsed": r.get("elapsed"),
                       "cache_keys": len(final.get("cache", {})) if isinstance(final.get("cache"), dict) else 0,
                       "error": str(r.get("error", ""))[:120]}
    return out


def probe_recursion() -> dict:
    """用户函数递归深度上限。"""
    src = '''scene "rec":
    quality draft
func countdown(n):
    if n <= 0:
        return 0
    return countdown(n-1)
func _ready():
    add_entity("p","cube",Vector3(0,1,0))
func _update(dt):
    persist v=0
    v=countdown(10)
'''
    r = run(src, 3, timeout=60)
    return {"depth10": {"ok": r.get("ok", False), "error": str(r.get("error", ""))[:150]}}


def probe_physics_events() -> dict:
    """每帧事件吞吐上限。"""
    out = {}
    for n in (5, 20, 50):
        body = "\n".join("    audio_play(\"coin\")" for _ in range(n))
        src = ('scene "events":\n    quality draft\n'
               'func _ready():\n    add_entity("p","cube",Vector3(0,1,0))\n'
               'func _update(dt):\n    persist t=0\n    t=t+1\n' + body + "\n")
        r = run(src, 10, timeout=60)
        out[str(n)] = {"ok": r.get("ok", False), "error": str(r.get("error", ""))[:120]}
    return out


def main() -> int:
    print("=== AGX 能力边界探测 ===")
    results = {}
    for name, fn in [("实体规模", probe_entities), ("帧数长度", probe_frames),
                     ("实体池容量", probe_pool), ("持久状态", probe_state),
                     ("递归深度", probe_recursion), ("事件吞吐", probe_physics_events)]:
        print(f"\n[{name}]")
        r = fn()
        results[name] = r
        for k, v in r.items():
            status = "OK" if v.get("ok") else "FAIL"
            print(f"  {k:>6s}: {status:4s} {v.get('elapsed','')}s "
                  f"{str(v.get('error',''))[:60]}")
    out = ROOT / "projects/.evolution/boundary.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
