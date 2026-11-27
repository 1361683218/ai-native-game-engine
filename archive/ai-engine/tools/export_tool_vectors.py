"""导出工具调用向量：Python 端工具层的返回结果基线。

Rust 端必须对同样的工具调用序列返回结构完全一致的结果。
这验证了"AI 看到的接口"在两种语言里也是同一个。

运行: python3 tools/export_tool_vectors.py
输出: tests/tool_vectors.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.engine import Engine  # noqa: E402
from engine.tools import call_tool  # noqa: E402

# 每条向量是一个独立的工具调用序列，从新引擎开始
SEQUENCES = [
    {
        "name": "reset_and_status",
        "seed": 1,
        "calls": [
            {"tool": "reset", "args": {"seed": 42}},
            {"tool": "get_status", "args": {}},
        ],
    },
    {
        "name": "step_right",
        "seed": 7,
        "calls": [
            {"tool": "step", "args": {"ticks": 100, "inputs": {"right": True}}},
            {"tool": "get_status", "args": {}},
        ],
    },
    {
        "name": "query_all",
        "seed": 3,
        "calls": [
            {"tool": "query", "args": {"kind": "platform"}},
            {"tool": "query", "args": {"kind": "player", "fields": ["kind", "x", "y"]}},
        ],
    },
    {
        "name": "spawn_and_query",
        "seed": 5,
        "calls": [
            {"tool": "spawn", "args": {"kind": "coin", "components": {"x": 100, "y": 200}}},
            {"tool": "query", "args": {"kind": "coin"}},
            {"tool": "get_state", "args": {}},
        ],
    },
    {
        "name": "render_fresh",
        "seed": 1,
        "calls": [
            {"tool": "render", "args": {}},
        ],
    },
    {
        "name": "render_ansi_fresh",
        "seed": 1,
        "calls": [
            {"tool": "render_ansi", "args": {}},
        ],
    },
    {
        "name": "render_after_step",
        "seed": 42,
        "calls": [
            {"tool": "step", "args": {"ticks": 50, "inputs": {"right": True, "jump": True}}},
            {"tool": "render", "args": {}},
            {"tool": "get_state", "args": {}},
        ],
    },
    {
        "name": "generate_level",
        "seed": 1,
        "calls": [
            {"tool": "generate_level", "args": {"seed": 42, "difficulty": "medium"}},
            {"tool": "generate_level", "args": {"seed": 42, "difficulty": "hard"}},
            {"tool": "generate_level", "args": {"seed": 7, "difficulty": "easy"}},
        ],
    },
    {
        "name": "load_and_step",
        "seed": 1,
        "calls": [
            {"tool": "generate_level", "args": {"seed": 42, "difficulty": "easy"}},
            {"tool": "load_level", "args": {"entities": "__PREVIOUS_LEVEL__"}},
            {"tool": "get_status", "args": {}},
            {"tool": "get_state", "args": {}},
        ],
    },
    {
        "name": "evaluate_levels",
        "seed": 1,
        "calls": [
            {"tool": "evaluate_levels", "args": {"seeds": [0, 1, 2], "difficulty": "easy"}},
        ],
    },
    {
        "name": "pipeline_converged",
        "seed": 1,
        "calls": [
            {"tool": "optimize_level", "args": {"seed": 1, "difficulty": "easy", "target_ticks": 130, "tolerance": 0.05, "max_iterations": 6}},
        ],
    },
    {
        "name": "pipeline_exhausted",
        "seed": 1,
        "calls": [
            {"tool": "optimize_level", "args": {"seed": 1, "difficulty": "easy", "target_ticks": 200, "tolerance": 0.05, "max_iterations": 6}},
        ],
    },
    {
        "name": "error_paths",
        "seed": 1,
        "calls": [
            {"tool": "no_such_tool", "args": {}},
            {"tool": "spawn", "args": {"kind": 123, "components": "bad"}},
        ],
    },
]


def main() -> None:
    vectors = []
    for seq in SEQUENCES:
        engine = Engine(seed=seq["seed"])
        results = []
        last_level = None
        for call in seq["calls"]:
            args = dict(call["args"])
            # 允许后续调用引用上一步生成的关卡
            if args.get("entities") == "__PREVIOUS_LEVEL__":
                args["entities"] = last_level
            result = call_tool(engine, call["tool"], args)
            if call["tool"] == "generate_level" and result.get("ok"):
                last_level = result["level"]["entities"]
            results.append({"tool": call["tool"], "args": args, "result": result})
        vectors.append({"name": seq["name"], "seed": seq["seed"], "calls": results})

    out = ROOT / "tests" / "tool_vectors.json"
    out.write_text(
        json.dumps(vectors, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"导出 {len(vectors)} 组工具向量 -> {out}")
    for v in vectors:
        print(f"  {v['name']:20} {len(v['calls'])} calls")


if __name__ == "__main__":
    main()
