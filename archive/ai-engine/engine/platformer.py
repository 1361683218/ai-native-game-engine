"""2D 平台跳跃 —— L0 的验证载体。

选它做载体的原因：小到几周能跑通，又完整覆盖引擎核心机制
（输入、物理、碰撞、状态机、胜负判定、随机数）。

全部物理量用整数定点数，SCALE=256。例如 x=2560 表示 10.0 像素。
这样同一个种子在任何机器上跑出的状态哈希都完全一致。
"""
from __future__ import annotations

from .state import World

SCALE = 256
WORLD_W = 320 * SCALE
WORLD_H = 180 * SCALE

GRAVITY = 18          # 每帧速度增量（定点单位）
MAX_FALL = 300        # 终端速度
JUMP_VY = -220        # 跳跃初速度
MOVE_VX = 90          # 水平移动速度
COYOTE_FRAMES = 4     # 离开平台后仍可跳的宽限帧数
JUMP_BUFFER = 4       # 落地前提前按跳的缓冲帧数

PLAYER_W = 10 * SCALE
PLAYER_H = 14 * SCALE


def build_level(world: World) -> None:
    """根据种子生成一个固定的平台跳跃关卡。所有随机性都走 world.random_int。"""
    ground_y = 156 * SCALE

    # 地面
    world.spawn(kind="platform", x=0, y=ground_y, w=WORLD_W, h=24 * SCALE, solid=True)

    # 三段悬空平台，高度随种子微调 —— 验证"随机数参与状态且可复现"
    for i, base_x in enumerate((60, 130, 205)):
        jitter = world.random_int(-8, 9) * SCALE // 4
        world.spawn(
            kind="platform",
            x=(base_x * SCALE) + jitter,
            y=(120 - i * 6) * SCALE + jitter // 2,
            w=42 * SCALE,
            h=4 * SCALE,
            solid=True,
        )

    # 终点：放在地面右端。bot 只需向右走到头即可通关，
    # "可通关性"的证明不依赖跳跃精度 —— 跳跃是可选路径，不是唯一路径。
    goal_x = 288 * SCALE
    world.spawn(
        kind="goal",
        x=goal_x,
        y=ground_y - 18 * SCALE,
        w=16 * SCALE,
        h=18 * SCALE,
    )

    # 玩家出生点
    world.spawn(
        kind="player",
        x=12 * SCALE,
        y=ground_y - PLAYER_H,
        w=PLAYER_W,
        h=PLAYER_H,
        vx=0,
        vy=0,
        on_ground=True,
        coyote=COYOTE_FRAMES,
        jump_buffer=0,
        facing=1,
    )

    world.status = "running"
    world.tick = 0


def _overlap(a, b) -> bool:
    return (
        a.get("x", 0) < b.get("x", 0) + b.get("w", 0)
        and a.get("x", 0) + a.get("w", 0) > b.get("x", 0)
        and a.get("y", 0) < b.get("y", 0) + b.get("h", 0)
        and a.get("y", 0) + a.get("h", 0) > b.get("y", 0)
    )


def _move_axis(player, solids: list, axis: str, delta: int) -> None:
    """单轴移动 + 碰撞解算。分轴处理避免斜向穿墙。"""
    key = "x" if axis == "x" else "y"
    player.set(key, player.get(key, 0) + delta)

    for solid in solids:
        if not _overlap(player, solid):
            continue
        if axis == "x":
            if delta > 0:
                player.set("x", solid.get("x") - player.get("w"))
            elif delta < 0:
                player.set("x", solid.get("x") + solid.get("w"))
            player.set("vx", 0)
        else:
            if delta > 0:  # 下落，撞到顶面
                player.set("y", solid.get("y") - player.get("h"))
                player.set("vy", 0)
                player.set("on_ground", True)
                player.set("coyote", COYOTE_FRAMES)
            elif delta < 0:  # 上升，撞到底面
                player.set("y", solid.get("y") + solid.get("h"))
                player.set("vy", 0)


def step(world: World, inputs: dict) -> None:
    """推进一帧。inputs: left/right/jump 布尔值。"""
    if world.status != "running":
        return

    player = world.first("player")
    if player is None:
        world.status = "dead"
        return

    solids = [e for e in world.all("platform") if e.get("solid")]

    # --- 输入 ---
    left = bool(inputs.get("left", False))
    right = bool(inputs.get("right", False))
    jump = bool(inputs.get("jump", False))

    if right and not left:
        player.set("vx", MOVE_VX)
        player.set("facing", 1)
    elif left and not right:
        player.set("vx", -MOVE_VX)
        player.set("facing", -1)
    else:
        player.set("vx", 0)

    if jump:
        player.set("jump_buffer", JUMP_BUFFER)
    else:
        player.set("jump_buffer", max(0, player.get("jump_buffer", 0) - 1))

    # --- 跳跃判定（土狼时间 + 输入缓冲）---
    can_jump = player.get("on_ground", False) or player.get("coyote", 0) > 0
    if player.get("jump_buffer", 0) > 0 and can_jump:
        player.set("vy", JUMP_VY)
        player.set("jump_buffer", 0)
        player.set("coyote", 0)
        player.set("on_ground", False)

    # --- 物理 ---
    player.set("on_ground", False)  # 每帧重新判定，碰撞时再置回
    player.set("coyote", max(0, player.get("coyote", 0) - 1))

    vy = min(player.get("vy", 0) + GRAVITY, MAX_FALL)
    player.set("vy", vy)

    _move_axis(player, solids, "x", player.get("vx", 0))
    _move_axis(player, solids, "y", player.get("vy", 0))

    # --- 边界与胜负 ---
    if player.get("y", 0) > WORLD_H + 8 * SCALE:
        world.status = "dead"
        return

    goal = world.first("goal")
    if goal is not None and _overlap(player, goal):
        world.status = "won"

    world.tick += 1
