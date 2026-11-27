"""ASCII 渲染层 —— 可选，不进入状态哈希。

设计原则：
- 纯函数：render(world) -> str，无副作用，不修改状态。
- 只读取实体组件的 x/y/w/h/kind，不碰物理。
- 世界 320x180 逻辑单位 → 80x24 字符网格（每字符 4x7.5 单位）。
- 字符约定（AI 能读懂）：
    @ 玩家    # 平台    G 终点    . 空地
- 渲染层可以随时代换（ASCII → 2D → 3D），内核和验证层不受影响。
"""
from __future__ import annotations

from .state import World

GRID_W = 80
GRID_H = 24
WORLD_W = 320
WORLD_H = 180

CHAR_PLAYER = "@"
CHAR_PLATFORM = "#"
CHAR_GOAL = "G"
CHAR_EMPTY = "."

# 绘制优先级：数字大的覆盖小的
PRIORITY = {
    CHAR_EMPTY: 0,
    CHAR_PLATFORM: 1,
    CHAR_GOAL: 2,
    CHAR_PLAYER: 3,
}


def _cell(x: int, y: int) -> tuple[int, int]:
    """定点数坐标 → 网格坐标。"""
    col = int(x * GRID_W // (WORLD_W * 256))
    row = int(y * GRID_H // (WORLD_H * 256))
    return col, row


def render(world: World, grid_w: int = GRID_W, grid_h: int = GRID_H) -> str:
    """把世界渲染成 ASCII 字符串，每行 grid_w 字符，共 grid_h 行。"""
    cells = [[CHAR_EMPTY] * grid_w for _ in range(grid_h)]

    def draw(char: str, x: int, y: int, w: int, h: int) -> None:
        col0, row0 = _cell(x, y)
        col1, row1 = _cell(x + w, y + h)
        col0 = max(0, min(grid_w - 1, col0))
        col1 = max(col0 + 1, min(grid_w, col1))
        row0 = max(0, min(grid_h - 1, row0))
        row1 = max(row0 + 1, min(grid_h, row1))
        for row in range(row0, row1):
            for col in range(col0, col1):
                if PRIORITY[char] >= PRIORITY[cells[row][col]]:
                    cells[row][col] = char

    # 先画静态物体，最后画玩家（保证玩家总是可见）
    for entity in world.all("platform"):
        draw(CHAR_PLATFORM, entity.get("x", 0), entity.get("y", 0), entity.get("w", 0), entity.get("h", 0))
    for entity in world.all("goal"):
        draw(CHAR_GOAL, entity.get("x", 0), entity.get("y", 0), entity.get("w", 0), entity.get("h", 0))
    for entity in world.all("player"):
        draw(CHAR_PLAYER, entity.get("x", 0), entity.get("y", 0), entity.get("w", 0), entity.get("h", 0))

    return "\n".join("".join(row) for row in cells)
