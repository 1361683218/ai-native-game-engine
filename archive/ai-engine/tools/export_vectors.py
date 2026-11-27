"""导出跨语言验证向量：Python 端的状态哈希基线。

Rust 端必须对这些向量逐条复现出完全相同的状态哈希。
这是最硬的确定性证明 —— 两个独立实现、两种语言、两套数据结构，
如果哈希能一致，说明状态协议是真正确定的，而不是碰巧。

运行: python3 tools/export_vectors.py
输出: tests/parity_vectors.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.engine import Engine  # noqa: E402

VECTORS = [
    {"name": "fresh_seed_1", "seed": 1, "frames": 0, "pattern": "idle"},
    {"name": "fresh_seed_42", "seed": 42, "frames": 0, "pattern": "idle"},
    {"name": "fresh_seed_7", "seed": 7, "frames": 0, "pattern": "idle"},
    {"name": "right_100_s1", "seed": 1, "frames": 100, "pattern": "right"},
    {"name": "right_100_s42", "seed": 42, "frames": 100, "pattern": "right"},
    {"name": "jump_cycle_s1", "seed": 1, "frames": 240, "pattern": "jump_cycle"},
    {"name": "mixed_s42", "seed": 42, "frames": 300, "pattern": "mixed"},
    {"name": "bot_win_s1", "seed": 1, "frames": -1, "pattern": "bot"},
]


def inputs_for(pattern: str, tick: int) -> dict:
    if pattern == "idle":
        return {}
    if pattern == "right":
        return {"right": True}
    if pattern == "jump_cycle":
        return {"right": True, "jump": (tick % 48) < 4}
    if pattern == "mixed":
        cycle = tick % 6
        return {
            "right": cycle in (0, 1, 2),
            "left": cycle == 4,
            "jump": cycle in (2, 5),
        }
    return {}


def main() -> None:
    vectors = []
    for spec in VECTORS:
        engine = Engine(seed=spec["seed"])
        if spec["pattern"] == "bot":
            from engine.verify import scripted_bot

            scripted_bot(engine)
        else:
            for tick in range(spec["frames"]):
                if engine.world.status != "running":
                    break
                engine.step(inputs_for(spec["pattern"], tick))

        vectors.append(
            {
                "name": spec["name"],
                "seed": spec["seed"],
                "pattern": spec["pattern"],
                "frames": spec["frames"],
                "status": engine.world.status,
                "tick": engine.world.tick,
                "state_hash": engine.state_hash,
                "state": engine.export(),
            }
        )

    out = ROOT / "tests" / "parity_vectors.json"
    out.write_text(
        json.dumps(vectors, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
        encoding="utf-8",
    )
    print(f"导出 {len(vectors)} 条向量 -> {out}")
    for v in vectors:
        print(f"  {v['name']:16} {v['status']:8} tick={v['tick']:4} {v['state_hash'][:16]}...")


if __name__ == "__main__":
    main()
