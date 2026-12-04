#!/usr/bin/env python3
"""玩家路径启动耗时探针（P0a 验收工具）。

为什么单独做这个：出片路径 render_to_png 会跑 TAA/自动曝光 1~32 帧累积，
测出来的"首帧"其实是出片时间，跟玩家启动无关。本探针只测 daemon 到
DAEMON_READY 为止——即 GPU adapter + device + Renderer 构造完成、
玩家能开始操作的那一刻。

用法：
  python3 tools/startup_probe.py                       # 跑 5 次，报 p50/p95 + 预算判定
  python3 tools/startup_probe.py --runs 10 --scene games/collector.agx
  python3 tools/startup_probe.py --json                # 机器可读输出

预算（docs/performance_and_runtime_budget.md）：
  renderer_ms < 80   （shader + pipeline + layout 构造）
  ready_ms    < 300  （到可操作的完整启动）
"""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "target" / "release" / "native-engine"
DEFAULT_SCENE = ROOT / "games" / "collector.agx"

BUDGET_RENDERER_MS = 80.0
BUDGET_READY_MS = 300.0


def run_once(scene: Path, out_dir: Path) -> dict[str, float]:
    """启动一次 daemon，喂一帧后退出，解析启动分段 JSON。"""
    env = dict(os.environ)
    env["AGX_STARTUP_PROFILE"] = "1"
    env["AGX_WIDTH"] = "640"
    env["AGX_HEIGHT"] = "360"
    r = subprocess.run(
        [str(ENGINE), str(scene), "--daemon", "--out", str(out_dir)],
        cwd=ROOT, env=env,
        input='{"held":[],"dt":0.016}\n',
        capture_output=True, text=True, timeout=60,
    )
    m = re.search(r"DAEMON_STARTUP_JSON:(\{.*?\})", r.stdout)
    if not m:
        raise RuntimeError(
            f"daemon 未输出启动数据 (rc={r.returncode}): "
            f"{r.stdout[-300:]} {r.stderr[-300:]}"
        )
    return json.loads(m.group(1))


def p95(values: list[float]) -> float:
    """最近秩法 p95，样本少时取最大值（保守）。"""
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, int(0.95 * len(s)))
    return s[idx]


def main() -> int:
    ap = argparse.ArgumentParser(description="玩家路径启动耗时探针")
    ap.add_argument("--runs", type=int, default=5, help="采样次数（默认 5）")
    ap.add_argument("--scene", default=str(DEFAULT_SCENE), help=".agx 场景路径")
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = ap.parse_args()

    if not ENGINE.exists():
        print(f"引擎不存在: {ENGINE} —— 先 cargo build --release -p native-engine", file=sys.stderr)
        return 2
    scene = Path(args.scene)
    if not scene.is_absolute():
        scene = ROOT / scene
    if not scene.exists():
        print(f"场景不存在: {scene}", file=sys.stderr)
        return 2

    samples: list[dict[str, float]] = []
    with tempfile.TemporaryDirectory(prefix="agx_startup_") as tmp:
        for _ in range(args.runs):
            samples.append(run_once(scene, Path(tmp)))

    keys = ("adapter_ms", "device_ms", "renderer_ms", "renderer_self_ms", "ready_ms")
    stats = {k: {"p50": statistics.median([s[k] for s in samples]),
                 "p95": p95([s[k] for s in samples])} for k in keys}

    renderer_p95 = stats["renderer_ms"]["p95"]
    ready_p95 = stats["ready_ms"]["p95"]
    checks = {
        "renderer_p95_lt_80": renderer_p95 < BUDGET_RENDERER_MS,
        "ready_p95_lt_300": ready_p95 < BUDGET_READY_MS,
    }
    ok = all(checks.values())

    if args.json:
        print(json.dumps({"ok": ok, "runs": args.runs, "stats": stats,
                          "checks": checks,
                          "budget": {"renderer_ms": BUDGET_RENDERER_MS,
                                     "ready_ms": BUDGET_READY_MS}}, ensure_ascii=False))
    else:
        print(f"玩家路径启动探针 · {args.runs} 次 · {scene.name}")
        print("=" * 52)
        for k in keys:
            print(f"  {k:18s} p50={stats[k]['p50']:7.2f}ms  p95={stats[k]['p95']:7.2f}ms")
        print("-" * 52)
        print(f"  renderer_ms p95 < {BUDGET_RENDERER_MS:.0f}ms  "
              f"{'PASS' if checks['renderer_p95_lt_80'] else 'FAIL'}  ({renderer_p95:.2f}ms)")
        print(f"  ready_ms    p95 < {BUDGET_READY_MS:.0f}ms  "
              f"{'PASS' if checks['ready_p95_lt_300'] else 'FAIL'}  ({ready_p95:.2f}ms)")
        print("=" * 52)
        print(f"  {'✓ 全部通过' if ok else '✗ 有项未达标'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
