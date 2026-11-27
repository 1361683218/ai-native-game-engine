"""随机关卡生成器 —— 基于物理能力约束，保证生成的关卡可通关。

设计要点：
- 纯函数：generate(seed, difficulty) -> dict，无副作用。
- 所有随机性走一个独立的 xorshift32（不复用世界 RNG，避免状态污染）。
- 平台高度差和水平间距都限制在跳跃能力内：
    最大跳高 = JUMP_VY^2 / (2*GRAVITY) = 5.25 像素
    一跳水平距离 ≈ 8.4 像素
  生成器保守取 高差≤4px、间距≤7px，留余量。
- 输出是"实体列表"，AI 可以用 spawn 工具逐个落地，也可以直接 build。
- 双实现（Python/Rust）必须对同 seed 产出相同布局。
"""
from __future__ import annotations

from . import rng
from .platformer import SCALE

# 实际最大跳高 = 4.77 像素（每帧先加重力，理论公式 5.25 偏大）
# 难度 -> (平台数, 最大高差像素, 最大水平间距像素)
# 高差保守取 <=3px（低于 4.77），间距 <=5px（跳跃上升期水平移动约 4.6px）
DIFFICULTY = {
    "easy": (3, 1, 3),
    "medium": (5, 2, 4),
    "hard": (7, 3, 5),
}


def generate(seed: int, difficulty: str = "medium") -> dict:
    """生成关卡描述。返回实体列表和元信息，均为 JSON 可序列化。"""
    if difficulty not in DIFFICULTY:
        raise ValueError(f"未知难度: {difficulty}，可选 {list(DIFFICULTY)}")
    count, max_dy, max_dx = DIFFICULTY[difficulty]

    state = seed & rng.MASK
    entities = []

    # 地面（固定）
    entities.append({"kind": "platform", "x": 0, "y": 156 * SCALE, "w": 320 * SCALE, "h": 24 * SCALE, "solid": True})

    # 阶梯式平台：每块比前一块高一点，水平间距受控
    x = 16 * SCALE
    y = 156 * SCALE  # 与地面顶面齐平，第一块平台从地面高度起步
    for _ in range(count):
        dx, state = rng.next_int(state, 2 * SCALE, max_dx * SCALE)
        dy, state = rng.next_int(state, 0, max_dy * SCALE)
        x += dx
        y -= dy
        w, state = rng.next_int(state, 20 * SCALE, 32 * SCALE)
        entities.append({"kind": "platform", "x": x, "y": y, "w": w, "h": 4 * SCALE, "solid": True})
        x += w // 2

    # 终点放在最后一块平台上方（保证可达）
    goal_x = x
    goal_y = y - 16 * SCALE
    entities.append({"kind": "goal", "x": goal_x, "y": goal_y, "w": 16 * SCALE, "h": 18 * SCALE})

    # 玩家出生点：在地面上方，靠左
    entities.append({
        "kind": "player",
        "x": 12 * SCALE,
        "y": 156 * SCALE - 14 * SCALE,
        "w": 10 * SCALE,
        "h": 14 * SCALE,
        "vx": 0, "vy": 0, "on_ground": True,
        "coyote": 4, "jump_buffer": 0, "facing": 1,
    })

    return {
        "seed": seed,
        "difficulty": difficulty,
        "platform_count": count + 1,  # 含地面
        "entities": entities,
        "bounds": {"max_dy": max_dy, "max_dx": max_dx},
    }


def summary(level: dict) -> str:
    """人类可读的关卡摘要。"""
    platforms = [e for e in level["entities"] if e["kind"] == "platform"]
    goal = next(e for e in level["entities"] if e["kind"] == "goal")
    return (
        f"关卡(seed={level['seed']}, {level['difficulty']}): "
        f"{len(platforms)} 块平台, "
        f"终点 ({goal['x'] // SCALE}, {goal['y'] // SCALE})"
    )
