#!/usr/bin/env python3
"""渲染回归基线：固定场景 + 固定参数渲染，记录 PNG 哈希与 STATS_JSON。

用法：
  python3 tools/render_baseline.py --save     # 生成/更新基线
  python3 tools/render_baseline.py --check    # 对比当前渲染与基线

用途：重构渲染管线（pass 顺序、纹理复用）时保证像素输出不变。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "target" / "release" / "native-engine"
BASELINE = ROOT / "tests" / "render_baseline.json"

# 覆盖不同 pass 链的代表场景
CASES = [
    ("demo", 1.5),                    # 全关：剪枝路径
    ("ssgi-room", 1.2),               # 只 SSGI 开
    ("ssr_showcase", 1.0),            # 只 SSR 开
    ("particle-showcase", 2.0),       # SSR + SSGI 都开
    ("glass-orbit", 0.8),             # Glass 路径
    ("celestial-demo", 1.5),          # 复杂场景
    ("stress_all_passes", 1.5),       # 全 pass 开启：重构前需 6 个 TAA bind group 变体
    ("cinematic_grade", 1.5),         # Color Grading + FXAA 演示
    ("agx_cinematic", 1.5),           # UE5 AgX tonemapper (Punchy) 演示
    ("contact_shadow_demo", 1.5),     # UE5 Contact Shadows 演示
    ("lut_cinematic", 1.5),           # 3D LUT Color Grading 演示
    ("hzb_debug", 1.5),               # HZB 深度金字塔可视化
    ("cull_stress", 1.5),             # 视锥剔除压力测试（301 实体）
    ("csm-near-showcase", 1.5),       # CSM 两级级联阴影展示（近景高精度）
    ("ao-disabled-demo", 1.5),        # ao_intensity=0：SSAO pass 跳过路径
]


def render(scene: str, time: float, out: Path) -> tuple[str, dict]:
    scene_path = ROOT / "scenes" / f"{scene}.json"
    if not scene_path.exists():
        raise FileNotFoundError(scene_path)
    r = subprocess.run([str(ENGINE), str(out), str(scene_path), str(time)],
                       cwd=ROOT, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"渲染失败 {scene}: {r.stdout[-300:]} {r.stderr[-300:]}")
    stats = {}
    for line in r.stdout.splitlines():
        if line.startswith("STATS_JSON:"):
            stats = json.loads(line.split("STATS_JSON:", 1)[1])
            break
    digest = hashlib.sha256(out.read_bytes()).hexdigest()
    return digest, stats


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    if not args.save and not args.check:
        ap.error("指定 --save 或 --check")

    results = {}
    with tempfile.TemporaryDirectory() as td:
        for name, time in CASES:
            digest, stats = render(name, time, Path(td) / f"{name}.png")
            results[name] = {"time": time, "sha256": digest, "stats": stats}
            print(f"{name:20s} sha256={digest[:16]}... luma={stats.get('avg_luma')}")

    if args.save:
        BASELINE.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\n基线已保存: {BASELINE}")
        return 0

    if not BASELINE.exists():
        print(f"\n基线不存在，先跑 --save")
        return 2
    base = json.loads(BASELINE.read_text(encoding="utf-8"))
    mismatches = []
    for name, cur in results.items():
        if name not in base:
            mismatches.append(f"{name}: 基线缺失")
            continue
        if cur["sha256"] != base[name]["sha256"]:
            mismatches.append(f"{name}: PNG 哈希变化 {base[name]['sha256'][:12]} → {cur['sha256'][:12]}")
    # v2.4: 反向检查——从 CASES 里悄悄删掉一个场景，旧基线条目留着，
    # 原来的"只遍历 results"会假装一切正常。
    for name in base:
        if name not in results:
            mismatches.append(f"{name}: 场景已从 CASES 移除（基线仍保留）")
    if mismatches:
        print("\n✗ 渲染回归失败:")
        for m in mismatches: print("  " + m)
        return 1
    print("\n✓ 全部渲染结果与基线一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
