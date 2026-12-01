# 考题 8：3D 追逐 AI（Seek + Arrival）— 输出 chase_ai.agx

## 考点：Steering Behavior 的向量数学（游戏 AI 经典算法）

敌人在 3D 空间追玩家是游戏 AI 的"Hello World"：从经典 Seek（朝目标全速移动）
到 Arrival（接近目标时减速，避免抖动过冲）。核心是向量归一化与距离衰减。

## 需求

用 AGX 实现：

- `_ready()` 搭场景：地面 + 玩家（蓝色，固定在 (6, 0.6, 0)）+ 敌人（红色，
  从 (-6, 0.6, 0) 出发追玩家）
- `_update(dt)` 每帧：
  - 算敌人到玩家的向量 `dx, dz`，距离 `dist = sqrt(dx*dx + dz*dz)`
  - **归一化方向**：`nx = dx/dist`, `nz = dz/dist`（dist>0 时）
  - **Arrival 减速**：最大速度 `maxSpeed = 4.0`；
    `slowRadius = 3.0`；当 `dist < slowRadius` 时
    `speed = maxSpeed * dist / slowRadius`（近了按比例减速），否则 `speed = maxSpeed`
  - 敌人位置 += 归一化方向 × speed × dt
  - 用 `dist < 1.0` 判定"追到"，persist 一个 `caught` 标志
  - 暴露 vars：`dist`、`speed`、`nx`、`nz`、`caught`

## 验收标准（评分器会检查）

1. 静态编译通过，实体 ≥ 3（地面+玩家+敌人）
2. 敌人从 -6 出发，空闲若干帧后 x 明显增加（朝玩家移动）
3. trace vars 有 `dist` 且随帧递减（真的在靠近）
4. trace vars 有 `nx` 约等于 1（正 X 方向归一化，不是未归一化的 12）
5. trace vars 有 `speed`：远距离时 = 4.0，接近时 < 4.0（Arrival 生效）
6. 足够多帧后 `caught=1`（真的追到了）
7. persist 用了 caught（跨帧状态）

## 提示

- 玩家固定不动，所以方向恒为 +X，nx 应恒为 1.0——这能验证归一化正确
- 距离 12、速度 4，但 Arrival 在 dist<3 后按比例减速，实际约 31 帧才追到；**跑 40 帧足够**。评分器 dt=0.1
- dist 可能为 0 导致除零，用 `if dist > 0.01` 保护
