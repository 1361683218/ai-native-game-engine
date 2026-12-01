# 考题 9：波次围城（长测试：大场面 + 长流程）— 输出 siege.agx

## 考点：大规模实体编排 + 长时状态机稳定性

这是**长测试**（long test），与前面的短题不同：
- **大场面**：十几个实体同时运动，考察你能否用数学关系批量驱动，而不是堆重复代码
- **长流程**：跑 600 帧以上、跨 3 个阶段，考察 persist 长时状态不出错

## 需求

用 AGX 实现一场 3 波围城：

- `_ready()` 搭场景：
  - 地面 1 个
  - **12 个敌人**：id 用 `add_entity("enemy" + str(i), ...)` 在 `for` 里动态生成（等价于手写 enemy0~enemy11），排成一列，绿色立方体。运行时用 `enemy[i]` 索引，名字必须严格是 `enemy0`~`enemy11`
  - 1 个核心炮塔（`core`）：蓝色球，放在原点
- `_update(dt)` 每帧：
  - **长流程状态机**：`persist wave`（当前波次 0/1/2）、`persist phase_timer`（本波计时）、
    `persist total_kills`（总击杀）
    - 每波按**帧计数** 200 帧（评分器跑 600 帧、`dt=0.1`；旧稿写"3.2 秒/200×0.016"是按 60fps 估的，别按秒数推进）：
      波内 core 随时间变色（充能）；波结束时 `total_kills += 敌人存活数`、
      `wave += 1`、`phase_timer = 0`
    - 3 波全部结束后 `wave` 停在 3（终局），不再变化
  - **大场面群体行为**：用 `for i in range(12): enemy[i].position.y = ...`
    （运行时实体索引，v0.3 新增）批量驱动 12 敌的 `sin(time + i*0.5)` 波浪运动，
    每个敌人相位不同——一行替代 12 行重复代码
  - 暴露 vars：`wave`、`total_kills`、`phase_timer`、`enemy0_y`、`enemy11_y`

## 验收标准（评分器会检查）

1. 静态编译通过，实体 ≥ 14（12 敌 + core + ground）
2. 用了 persist 存 wave / total_kills / phase_timer（长时状态）
3. 600 帧 trace 里 `wave` 出现过 1、2（真的跨波了），最终到 3 或停在某波
4. `total_kills` 随波次递增（不是每帧重置）
5. 敌人群体在动：`enemy0_y` 与 `enemy11_y` 在 trace 里**不同且都在变化**
   （验证相位差 + 批量驱动）
6. 状态机稳定：600 帧无 VM 错误，wave 单调不倒退

## 提示与已知语言边界

- **AGX 已支持 `elif`**（v0.2 新增）：多分支可直接写 `elif`，也可用嵌套 `else: if`
- **AGX 已支持动态 id**（v0.2）：`add_entity("enemy" + str(i), ...)` 生成唯一 id
- **AGX 已支持运行时实体索引**（v0.3）：`enemy[i].position.y = ...` 在 `_update` 里
  用变量索引读写实体——大场面批量驱动终于不用逐行写
- 敌人 id 必须唯一，否则评分器找不到
- 不用随机数；相位差用 `i * 0.5` 的确定性公式
- 600 帧 VM 跑起来很快（<0.1 秒），不用担心性能
