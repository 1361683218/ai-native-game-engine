# 考题 7：FPS 移动 + 重力跳跃 + AABB 碰撞 — 输出 fps_move.agx

## 考点：第一人称射击游戏的运动学（kinematic character controller）

FPS 角色控制是经典 3D 算法：水平 WASD 移动、垂直方向重力积分与跳跃、
以及与场景障碍物的轴对齐包围盒（AABB）碰撞检测与滑动响应。

## 需求

用 AGX 实现：

- `_ready()` 搭场景：地面 + 玩家（青色方块）+ **一个障碍物**（红色方块，
  放在 `Vector3(5, 0.6, 0)` 作碰撞测试用的墙。**本题"前进方向" = +X**：
  验收按 D 让玩家沿 +X 移动并撞上这堵墙，不是 -Z）
- `_update(dt)` 每帧：
  - **水平移动**：WASD 产生方向，玩家 XZ 位置按 `速度 × dt` 积分（速度用 persist）
  - **重力与跳跃**：`persist vy`（垂直速度），每帧 `vy = vy - g*dt`（g≈18），
    `player.position.y = y + vy*dt`；按空格且 `grounded` 时 `vy = 跳跃初速`（≈7）
  - **落地**：y 降到地面高度（0.6）时钳制，vy=0，grounded=1
  - **AABB 碰撞**：玩家半宽 0.5、障碍半宽 1.0。若玩家与障碍在 XZ 两轴
    都重叠（`|px-ox| < 1.5 且 |pz-oz| < 1.5`），则**阻止本帧水平移动**
    （回退到移动前的位置），实现"撞墙停下"
  - 暴露 vars：`vy`、`grounded`、`speed`、`blocked`（本帧是否被墙挡住）

## 验收标准（评分器会检查）

1. 静态编译通过，实体 ≥ 3（地面+玩家+障碍）
2. persist 存 vy 和 grounded（跨帧重力/跳跃状态）
3. 按 D 能让玩家 x 增加（水平移动生效）
4. 空闲时玩家 y 稳定在地面高度（不穿地、不悬空）
5. 按空格后 y 上升、vy>0（跳跃生效）；松开后 y 回落（重力生效）
6. 一直按 D 撞到障碍后 x 停在障碍前（blocked=1 且 x 不再增长）
7. vars 有 vy / grounded / speed / blocked

## 提示

- 障碍放 x=5 处，玩家从 x=0 出发，速度约 4/s，1 秒多能撞到
- 空格用 `input_space`（按住=1）；用 persist grounded 防连跳
- AABB 重叠阈值：玩家半宽 0.5 + 障碍半宽 1.0 = 1.5
