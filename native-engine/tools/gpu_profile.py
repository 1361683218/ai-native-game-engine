#!/usr/bin/env python3
"""GPU Pass Profiling 聚合工具。

用法：
  python3 tools/gpu_profile.py scenes/demo.json              # 跑 5 次取中位数
  python3 tools/gpu_profile.py --compare a.json b.json       # 对比两个场景的 pass 耗时

输出每个 pass 的中位耗时与占比，用于定位瓶颈 / 验证优化收益。
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "target" / "release" / "native-engine"


def run_once(scene: Path, time: float) -> dict[str, float]:
    r = subprocess.run([str(ENGINE), "/tmp/_gpu_prof.png", str(scene), str(time)],
                       cwd=ROOT, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"渲染失败: {r.stdout[-200:]} {r.stderr[-200:]}")
    m = re.search(r"GPU_STATS_JSON:(\[.*?\])", r.stdout)
    if not m:
        return {}
    return {x["pass"]: x["ms"] for x in json.loads(m.group(1))}


def profile(scene: Path, runs: int, time: float) -> dict[str, float]:
    samples: dict[str, list[float]] = {}
    for _ in range(runs):
        for k, v in run_once(scene, time).items():
            samples.setdefault(k, []).append(v)
    med = {k: statistics.median(v) for k, v in samples.items()}
    total = sum(med.values())
    print(f"\n{scene.name} — {runs} 次 median, total {total:.3f} ms")
    for k, v in sorted(med.items(), key=lambda x: -x[1]):
        print(f"  {k:26s} {v:7.3f} ms  {v/total*100:5.1f}%  (n={len(samples[k])})")
    return med


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("scene", nargs="?", help="场景 JSON 路径")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--time", type=float, default=1.5)
    ap.add_argument("--compare", nargs=2, metavar=("A", "B"))
    args = ap.parse_args()

    if args.compare:
        a = profile(Path(args.compare[0]), args.runs, args.time)
        b = profile(Path(args.compare[1]), args.runs, args.time)
        print("\n对比 (A → B，负值为变快):")
        for k in sorted(set(a) | set(b), key=lambda k: -(b.get(k, 0) - a.get(k, 0))):
            va, vb = a.get(k, 0), b.get(k, 0)
            d = vb - va
            print(f"  {k:26s} {va:7.3f} → {vb:7.3f} ms  {d:+7.3f}")
        return 0

    if not args.scene:
        ap.error("指定场景路径或 --compare")
    profile(Path(args.scene), args.runs, args.time)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
