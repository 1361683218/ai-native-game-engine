#!/usr/bin/env python3
"""材质视觉契约体检（可独立运行，也可被 dev_loop 调用）。

渲染 tests/fixtures/material_contract.json（四种材质预设，程序化无外部资产），
再用 verify_visuals 比对每种材质的视觉指纹——AI 不用写 expect。

用法：
  python3 tools/check_material_contract.py            # 体检，退出码 0=PASS 1=FAIL
  python3 tools/check_material_contract.py --json ...  # 指定 JSON 输出

只在改了 shader/材质代码时需要跑；不跑全量渲染基线。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from visual_contract import verify_visuals  # noqa: E402

FIXTURE = ROOT / "tests" / "fixtures" / "material_contract.json"
ENGINE = ROOT / "target" / "release" / "native-engine"
DEFAULT_JSON = ROOT / "tests" / "game_exam" / "results" / "material_contract.json"


def main() -> int:
    ap = argparse.ArgumentParser(description="材质视觉契约体检")
    ap.add_argument("--json", default=str(DEFAULT_JSON))
    args = ap.parse_args()

    t0 = time.time()
    # 新鲜度：源比二进制新时渲染的是旧代码，体检结果不可信——SKIP 不算 FAIL，
    # 但必须明确提示重编（与 engine_health 的 release_fresh 同源检查）。
    stale = []
    if ENGINE.exists():
        bin_mtime = ENGINE.stat().st_mtime
        for pattern in ("crates/**/*.rs", "crates/**/*.wgsl", "src/**/*.rs", "src/**/*.wgsl"):
            for p in ROOT.glob(pattern):
                if p.is_file() and p.stat().st_mtime > bin_mtime + 1.0:
                    stale.append(str(p.relative_to(ROOT)))
    if not ENGINE.exists():
        report = {"ok": False, "error": f"渲染器未编译: {ENGINE}",
                  "next": "cargo build --release --bin native-engine"}
    elif stale:
        report = {"ok": True, "skipped": True,
                  "error": f"源码比二进制新({len(stale)}个)，跳过体检避免误判",
                  "next": "先 cargo build --release --bin native-engine，再重跑本脚本"}
    elif not FIXTURE.exists():
        report = {"ok": False, "error": f"fixture 丢失: {FIXTURE}", "next": "检查 tests/fixtures/"}
    else:
        scene = json.loads(FIXTURE.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as td:
            png = Path(td) / "material.png"
            try:
                proc = subprocess.run([str(ENGINE), str(png), str(FIXTURE), "1.0"],
                                      cwd=str(ROOT), capture_output=True,
                                      text=True, timeout=120)
            except subprocess.TimeoutExpired:
                report = {"ok": False, "error": "渲染超时(120s)", "next": "检查渲染器状态"}
            else:
                if proc.returncode != 0:
                    report = {"ok": False, "error": f"渲染失败: {(proc.stderr or proc.stdout)[-400:]}",
                              "next": "检查 shader 编译/引擎日志"}
                else:
                    report = verify_visuals(scene, png)
    report["seconds"] = round(time.time() - t0, 2)

    jp = Path(args.json)
    jp.parent.mkdir(parents=True, exist_ok=True)
    jp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    if report.get("skipped"):
        print(f"  [SKIP] 材质视觉契约  {report['error']}  {report['seconds']}s")
    elif report["ok"]:
        print(f"  [PASS] 材质视觉契约  {report.get('passed', 0)}/{report.get('checked', 0)}  "
              f"{report['seconds']}s")
    else:
        print(f"  [FAIL] 材质视觉契约  {report.get('error', '')}")
        for f in report.get("failures", []):
            print(f"    - {f['entity_id']}/{f['material']}: {' '.join(f['why'])}")
    try:
        shown = jp.relative_to(ROOT)
    except ValueError:
        shown = jp
    print(f"  JSON: {shown}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
