# 考题 19：Verlet 布料模拟（CS184 HW4 改编）— 输出 cloth_simulation.agx

## 考点：前面所有题都在"摆位置"，这题第一次要**积分物理状态**

来源：UC Berkeley CS184 HW4 Cloth Simulation（公开课程作业，改制为 AGX 可表达的规模）。
核心不是画图，是三个真问题：
- **Verlet 积分**：不维护速度，用 `new = 2*cur - prev + a*dt²`——位置里藏着速度
- **约束松弛**：弹簧/距离约束一次不满足就多迭代几轮，过冲要收敛
- **碰撞与耗散**：撞球后沿法线推出、加摩擦；能量必须单调衰减，不能永动

## 需求

用 AGX 实现一个 4×4 质点的布料（16 个质点，索引 `i = row*4 + col`），
`_ready()` 搭场景：`ground`（plane）+ `obstacle`（sphere，球心 `Vector3(0, 2.2, 0)`、
**`radius=1.2` 用 add_entity 的 radius 参数写**——`scale` 只改视觉缩放不改物理半径，
默认 radius=0.8 会让布悬空、画面和物理对不上）
+ 16 个 `p0`~`p15` 的 cube（青色，**`scale=Vector3(0.25,0.25,0.25)`**——间距只有 0.5，
默认 scale=1.0 会让 16 块挤成一整块板子）。

`_update(dt)` 每帧（`dt=0.1`）：

1. **persist 位置数组**：`persist pos = [...]`（长度 16 的 Vector3 数组，初值按
   `x=(col-1.5)*0.5, y=5.0, z=(row-1.5)*0.5` 摆成水平布），
   `persist prev = [...]`（上一帧位置，初值同 pos）。
   **第 0 行（row=0，i=0..3）钉住不动**（top pin）。

2. **Verlet 积分**（未被钉住的 12 个点）：
   `next = 2*pos[i] - prev[i] + Vector3(0, -9.8*dt*dt, 0)`，
   然后 `prev[i] = pos[i]`、`pos[i] = next`。

3. **结构约束松弛 4 轮**：对每条水平/竖直相邻边（`(r,c)-(r,c+1)` 与 `(r,c)-(r+1,c)`，
   静止长度 0.5），每轮把两端沿差值各拉回一半：
   `delta = pos[b] - pos[a]`，`diff = (length(delta) - 0.5) / length(delta)`，
   `pos[a] = pos[a] + delta*diff*0.5`、`pos[b] = pos[b] - delta*diff*0.5`。
   钉住的点不移动（只移动另一端）。

4. **球碰撞**：每个点若 `distance(pos[i], Vector3(0,2.2,0)) < 1.2 + 0.1`，
   沿法线推出到球面 `n = normalize(pos[i] - center)`，`pos[i] = center + n*1.3`；
   切向速度乘 0.7 摩擦（把 `prev[i]` 向 `pos[i]` 拉近 30%）。

5. **地面**：`pos[i].y` 低于 0.1 时钳到 0.1。

6. **写到实体**：`p<i>.position = pos[i]`（运行时实体属性可整体写 Vector3）。

7. **暴露 vars**（评分器只读这些，名字必须一致）：
   - `cloth_energy` = 本帧所有未钉点的 `length(pos[i] - prev[i])` 之和（越小越收敛）
   - `lowest_y` = 所有点的最小 y
   - `max_stretch` = 所有结构边里 `length(pos[b]-pos[a])` 的最大值
   - `pinned_y` = `pos[0].y`（钉住点应恒 5.0）
   - `steps` = 已模拟帧数（persist 自增）

## 验收标准（评分器会检查）

1. 静态编译通过，实体 ≥ 18（地面+球+16 质点）
2. 用了 persist 存位置（数组容器）+ prev
3. VM 跑 40 帧无错误
4. **钉住点不动**：`pinned_y` 全程恒为 5.0（±0.01）
5. **布料真的下落**：`lowest_y` 从 5.0 降到 < 3.5（40 帧内；球顶约 y=3.5，布搭在球上就停在这个高度）
6. **收敛不永动**：`cloth_energy` 末段（最后 10 帧）均值 < 首段（前 10 帧）均值的 0.5
7. **约束生效**：`max_stretch` 所有帧 < 1.2（无约束会拉到 >2）
8. **球碰撞生效**：评分器读 VM 最终 scene 的实体位置（不是 trace.vars——它不携带实体位置），要求：至少 6 个质点已从初始 y=5 落下（证明写回真发生）、**至少 2 个质点距球心 < 1.6（真的贴近球面，不是悬空）**、且没有质点穿进球心 1.2 范围内。质点 id 任意，评分器按 shape=cube 识别。
9. **地面不穿透**：`lowest_y` 所有帧 ≥ 0.09

## 提示与已知语言边界

- 运行时数组必须**预分配**再写：`var a = [Vector3(0,0,0)] * 16` 不合法（不支持乘法复制），
  用 `var a = [Vector3(0,0,0), ...]` 逐项列出 16 个，或 `persist pos = [...]` 直接写全 16 项。
  **数组字面量必须写单行**——跨行的 `[...]` 会报 `E_PARSE: 期望表达式，实际 Newline`（AGX 不支持续行）。
- 数组索引写入支持变量（`pos[i] = next`），**越界明确报错**，不会静默扩展。
- 向量加减、标量乘、`length/distance/normalize` 都是运行时函数（v0.4+）。
- `vector.x/y/z` 单一分量可写；整体赋值 `p.position = pos[i]` 也支持（v1.3 白名单）。
- **函数边界**：v0.5 起 `_update` 能调用"单条 `return expr`"的用户函数，但**带循环、多次赋值的
  约束松弛不能用函数表达**——这部分必须在 `_update` 里用 `for` 直接展开。
  纯表达式（如 `distance`/`length` 的封装）写成函数则可以。
- `for i in range(16)` 运行时可用（≤512/帧），4 轮约束 + 16 点也就 64 次迭代。
- v3.1 起 `pos[i].y` / `v.x` 这些数组元素分量读写已支持（原先会误判成实体索引）。
