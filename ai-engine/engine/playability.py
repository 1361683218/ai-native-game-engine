"""可玩性度量：批量生成关卡，bot 自动游玩，输出结构化指标。

这是"正确性"之外的第一层质量信号。它不能证明"好玩"，
但能证明"可玩"——关卡确实能被通关，且难度分布合理。

指标：
- win_rate: 通关率
- avg_ticks: 平均通关步数（越少越简单）
- death_rate: 死亡率
- timeout_rate: 超时率（bot 跑满上限仍未通关）
- score: 综合可玩性分数 0-100
"""
from __future__ import annotations

from .engine import Engine
from .levelgen import generate
from .tools import call_tool
from .verify import scripted_bot


def evaluate_level(level: dict, max_ticks: int = 1200) -> dict:
    """评估单个关卡。"""
    engine = Engine(seed=1)
    load = call_tool(engine, "load_level", {"entities": level["entities"]})
    if not load.get("ok"):
        return {"ok": False, "error": load.get("error"), "playable": False}

    result = scripted_bot(engine, max_ticks)
    won = result["ok"]
    death = result["status"] == "dead"
    timeout = result["status"] == "running"

    return {
        "ok": True,
        "playable": won,
        "status": result["status"],
        "ticks": result["ticks"],
        "death": death,
        "timeout": timeout,
        "state_hash": result["state_hash"],
    }


def evaluate_batch(
    seeds: list[int], difficulty: str = "medium", max_ticks: int = 1200
) -> dict:
    """批量评估多个种子，汇总指标。"""
    results = []
    for seed in seeds:
        level = generate(seed, difficulty)
        outcome = evaluate_level(level, max_ticks)
        results.append({"seed": seed, **outcome})

    total = len(results)
    wins = sum(1 for r in results if r.get("playable"))
    deaths = sum(1 for r in results if r.get("death"))
    timeouts = sum(1 for r in results if r.get("timeout"))
    win_ticks = [r["ticks"] for r in results if r.get("playable")]
    avg_ticks = sum(win_ticks) / len(win_ticks) if win_ticks else float("inf")

    win_rate = wins / total if total else 0.0
    # 综合分：通关率占大头，死亡/超时扣分，步数效率小幅加权
    score = max(0.0, min(100.0, win_rate * 100 - deaths * 2 - timeouts * 2))

    return {
        "difficulty": difficulty,
        "total": total,
        "wins": wins,
        "deaths": deaths,
        "timeouts": timeouts,
        "win_rate": round(win_rate, 4),
        "avg_ticks": round(avg_ticks, 2) if win_ticks else None,
        "score": round(score, 2),
        "results": results,
    }
