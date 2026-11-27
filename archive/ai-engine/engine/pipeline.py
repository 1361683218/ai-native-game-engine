"""关卡优化管线 —— 生成 → 评估 → 判定 → 换种子重试的闭环。

这是"AI 生成 → 机器验证 → 反馈闭环"的具体落地。AI 给一个目标，
管线自动迭代直到达标，返回完整轨迹供 AI 复盘。

确定性：种子派生走独立 xorshift32，同样参数必得同样轨迹。
因此 Python/Rust 两端可以逐轮对比，验证的是"整条管线"而非单点。

参数：
- seed: 起始种子
- difficulty: easy / medium / hard
- target_ticks: 期望通关步数（关卡"长度"目标）
- tolerance: 允许偏差比例
- max_iterations: 最多迭代几轮

判定：score == 100 且 |ticks - target| <= target * tolerance
每轮若未达标，用 xorshift32 派生下一个种子继续。
"""
from __future__ import annotations

from . import rng
from .levelgen import generate
from .playability import evaluate_level


def optimize_level(
    seed: int,
    difficulty: str = "medium",
    target_ticks: int = 150,
    tolerance: float = 0.15,
    max_iterations: int = 8,
) -> dict:
    """运行优化管线，返回最佳关卡与完整迭代历史。"""
    if max_iterations < 1:
        raise ValueError("max_iterations 必须 >= 1")
    if target_ticks < 1:
        raise ValueError("target_ticks 必须 >= 1")

    state = seed & rng.MASK
    history = []
    best = None
    reached = False

    for iteration in range(1, max_iterations + 1):
        # 当前种子：第一轮用起始种子，后续由 RNG 派生
        if iteration > 1:
            _, state = rng.next_int(state, 1, (1 << 30))

        current_seed = state & rng.MASK
        level = generate(current_seed, difficulty)
        outcome = evaluate_level(level)

        ticks = outcome.get("ticks") if outcome.get("playable") else None
        score = 100.0 if outcome.get("playable") else 0.0
        within = ticks is not None and abs(ticks - target_ticks) <= target_ticks * tolerance
        accepted = outcome.get("playable", False) and within

        record = {
            "iteration": iteration,
            "seed": current_seed,
            "playable": outcome.get("playable", False),
            "ticks": ticks,
            "score": score,
            "within_target": within,
            "accepted": accepted,
        }
        history.append(record)

        if accepted:
            reached = True
            best = record
            break

        # 记录"当前最好"（可通关且离目标最近）
        if outcome.get("playable") and ticks is not None:
            if best is None or abs(ticks - target_ticks) < abs(best["ticks"] - target_ticks):
                best = record

    return {
        "seed": seed,
        "difficulty": difficulty,
        "target_ticks": target_ticks,
        "tolerance": tolerance,
        "max_iterations": max_iterations,
        "reached": reached,
        "iterations": len(history),
        "best": best,
        "history": history,
        # 达标时附上最佳关卡实体，可直接 load_level
        "level": generate(best["seed"], difficulty)["entities"] if best and reached else None,
    }
