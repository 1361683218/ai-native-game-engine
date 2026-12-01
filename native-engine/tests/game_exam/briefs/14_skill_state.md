# 考题 14：技能状态机（v0.8 GDScript 对齐）— 输出 skill_state.agx

## 考点：状态机分发 + 群体遍历 + 不变量断言——UE 技能系统/AI 行为树的简化内核

UE 的 Ability System 和 Godot 的行为树，本质都是"状态 → 行为"的分发。
这题用 AGX v0.8 的 `match` 写状态机、`for-in` 遍历目标、`assert` 守住不变量。

## 需求

用 AGX v0.8 实现一个技能状态机：

- `_ready()` 搭场景：`player`（青色 cube）+ 3 个敌人 `enemy0/enemy1/enemy2`（红色 cube）
- **const**：`const MAX_ENERGY = 10`
- `_update(dt)` 每帧：
  1. `persist phase = 0`（状态 0=充能 / 1=释放 / 2=冷却）、`persist energy = 0`、`persist frame = 0`
  2. `frame += 1`；充能阶段 `energy += 1`，并显式钳制 `if energy > MAX_ENERGY: energy = MAX_ENERGY`（否则第 12 帧的守恒 assert 会失败）
  3. **状态机用 match**：
     ```
     match phase:
         0:
             if energy >= MAX_ENERGY:
                 phase = 1
         1:
             # 释放：for-in 遍历敌人数组，每个敌人 y 抬升 2.0
             ...
             phase = 2
         2:
             if frame > 12:
                 phase = 0
                 energy = 0
         _:
             phase = 0
     ```
  4. **for-in 遍历**：`for i in range(3): enemy[i].position.y = ...`
     改成 v0.8 写法：`var targets = [0, 1, 2]` + `for i in targets:`
     释放阶段遍历 targets，把 `enemy[i].position.y` 加 2.0
  5. **assert**：`assert(energy <= MAX_ENERGY)` 守不变量
  6. **print**：每帧 `print("phase", phase, "energy", energy)`（进 trace）
  7. **暴露 vars**：`phase`、`energy`、`frame`、`max_energy`

## 验收标准（评分器会检查）

1. 静态编译通过，实体 ≥ 4（player + 3 敌）
2. 用了 const / persist / match / for-in / assert / print（源码检查）
3. VM 跑 20 帧无错误（assert 从没失败）
4. **状态机真的转**：phase 序列出现 0、1、2（不是卡在一个状态）
5. **能量守恒**：energy 所有帧 ≤ MAX_ENERGY（assert 保证 + 行为正确）
6. **释放真的发生**：至少一帧 3 个敌人的 y 都 > 0（遍历生效）
7. **print 有输出**：trace.prints 里出现 "phase" 且随帧变化
8. **状态循环**：20 帧内 phase 出现从 2 回到 0（循环完成）

## 提示与已知语言边界

- v0.8 match：`match x:` 后缩进块，`1:` / `2, 3:` 多模式 / `_:` 兜底；
  只执行第一个匹配分支；**不支持**数组/字典解构模式和 `when` 守卫
- v0.8 for-in：`for i in [0,1,2]:` 或 `for k in {"a":1}:`（遍历 key）或 `for c in "abc":`
- v0.8 const：`const MAX_ENERGY = 10`，编译期常量
- v0.8 assert：`assert(cond)`，条件为假立即报错带行号
- v0.8 print：`print("a", x)`，输出进 trace 的 `prints` 数组（不是 stdout）
- 运行时实体索引 `enemy[i].position.y` 是 v0.3 能力，配合 for-in 一起用
- 不需要随机数；frame 驱动的确定性状态机
