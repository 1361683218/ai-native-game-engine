#!/usr/bin/env python3
"""CI 门禁：公开仓库无 assets/ 时也能跑的核心检查。

与 verify_all.py 的区别：
  verify_all  本地全量（8 道门禁，需要 assets + release 二进制）
  ci_check    CI 子集（不依赖二进制资产，clone 下来即可跑）

CI 子集覆盖：AGX 编译器/VM、场景模型、考试评分、文档门禁、模块边界、
隐私守卫、考试 CLI、无资产渲染逻辑。依赖 CC0 资产的测试（test_assets、
依赖模型的 MCP 工具、渲染基线）留给本地全量。

用法：python3 tools/ci_check.py [--json]
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 无 assets/ 也能通过的测试（2026-12-01 实测分类）
ASSET_FREE_TESTS = [
    "test_agix_format", "test_agx", "test_camera_path", "test_decal",
    "test_docs", "test_engine_health_freshness", "test_exam_cli",
    "test_game_collector", "test_game_exam", "test_mcp_contract",
    "test_module_boundaries", "test_no_personal_paths", "test_particles_sky", "test_pipeline",
    "test_rt", "test_studio", "test_verify_all",
]


def run(cmd: list[str]) -> tuple[int, str]:
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=600)
    return r.returncode, r.stdout + r.stderr


def main() -> int:
    checks: list[dict] = []

    # 0. 编译 release 二进制：全新 clone 没有 target/release/{agxc,native-engine}，
    #    AGX/考试/文档测试直接引用 agxc；渲染测试靠 native-engine 存在才不 skip。
    #    workflow 里已分步编译时传 --skip-build 避免重复。
    if "--skip-build" not in sys.argv:
        rc1, out1 = run(["cargo", "build", "--release", "-p", "agxc"])
        rc2, out2 = run(["cargo", "build", "--release", "--bin", "native-engine"])
        rc = 0 if (rc1 == 0 and rc2 == 0) else 1
        checks.append({"name": "编译 release 二进制", "ok": rc == 0,
                       "detail": "agxc + native-engine" if rc == 0 else (out1 + out2)[-300:]})

    # 1. Rust 全 workspace 单测（资产依赖测试已内置优雅跳过）
    rc, out = run(["cargo", "test", "--workspace"])
    passed = sum(int(a) for a, _ in
                 __import__("re").findall(r"test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed", out))
    checks.append({"name": "Rust workspace 单测", "ok": rc == 0,
                   "detail": f"{passed} passed", "raw": out[-300:]})

    # 2. 无资产 Python 测试
    failed_files = []
    for name in ASSET_FREE_TESTS:
        rc, out = run([sys.executable, str(ROOT / "tests" / f"{name}.py")])
        if rc != 0:
            # 打印完整输出：CI runner 上没有本地环境，需要看到具体 traceback 才能定位
            print(f"\n--- FAILED: {name} (exit {rc}) ---")
            print(out[-2500:])
            print(f"--- END {name} ---\n", flush=True)
            failed_files.append(f"{name}: {out.strip().splitlines()[-1][:100]}")
    checks.append({"name": f"Python 无资产测试（{len(ASSET_FREE_TESTS)} 文件）",
                   "ok": not failed_files, "detail": "; ".join(failed_files) if failed_files else "全部通过"})

    ok = all(c["ok"] for c in checks)
    result = {"ok": ok, "checks": checks}
    if "--json" in sys.argv:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for c in checks:
            print(f"  [{'PASS' if c['ok'] else 'FAIL'}] {c['name']:40s} {c['detail']}")
        print(f"\n  {'✓ CI 门禁通过' if ok else '✗ CI 门禁失败'}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
