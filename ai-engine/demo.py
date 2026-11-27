"""L0 闭环演示：生成 -> 运行 -> 验证 -> 反馈。

运行: python3 demo.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from engine.engine import Engine  # noqa: E402
from engine.tools import TOOL_SCHEMAS, call_tool  # noqa: E402
from engine.verify import run_assertions, scripted_bot, verify_golden  # noqa: E402

ROOT = Path(__file__).resolve().parent
GOLDEN = ROOT / "tests" / "golden.json"


def section(title: str) -> None:
    print(f"\n{'=' * 60}\n{title}\n{'=' * 60}")


def main() -> None:
    section("1. 工具层：AI 看到的全部接口")
    for spec in TOOL_SCHEMAS:
        print(f"  - {spec['name']}: {spec['description']}")

    section("2. 生成：用工具重置世界")
    engine = Engine(seed=1)
    print(json.dumps(call_tool(engine, "reset", {"seed": 42}), ensure_ascii=False, indent=2))

    section("3. 运行 + 验证：bot 通关")
    result = scripted_bot(engine)
    print(json.dumps(result, ensure_ascii=False, indent=2))

    section("4. 断言：不变量检查")
    for item in run_assertions(engine):
        mark = "PASS" if item["passed"] else "FAIL"
        print(f"  [{mark}] {item['name']}: {item['detail']}")

    section("5. 快照：与黄金基线对比")
    print(json.dumps(verify_golden(engine, GOLDEN), ensure_ascii=False, indent=2))

    section("6. 自举验证：同种子重跑，哈希必须一致")
    a, b = Engine(seed=42), Engine(seed=42)
    scripted_bot(a)
    scripted_bot(b)
    print(f"  A: {a.state_hash}")
    print(f"  B: {b.state_hash}")
    print(f"  一致: {a.state_hash == b.state_hash}")

    all_ok = result["ok"] and all(r["passed"] for r in run_assertions(engine))
    print(f"\n闭环结果: {'全部通过' if all_ok else '存在失败'}")
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
