# 考题 10：无缝星球大世界（流式加载 + LOD + 精度）— 输出 planet_streaming.agx

## 考点：大世界架构的三个真问题——预算、卸载、浮点精度

前面 9 题考"会不会写逻辑"。这题考**懂不懂为什么**：
- **预算**：世界无限大，显存有限——常驻块必须有上限，超了要拒绝而不是崩
- **卸载**：玩家移动后，远处块必须释放，否则预算很快被旧块占满
- **LOD**：近处高精度、远处低精度，层级由距离算出来（不是写死）
- **精度**：真实星球半径百万级时 float32 绝对坐标会丢精度；本题用 `R=1000` 做可验证代理，考点仍是原点重定位（判据 `local_err < 0.1`），不是纠结半径数值

## 需求

用 AGX v0.4 实现一个星球表面的流式加载器：

- `_ready()` 搭场景：`player`（青色 cube，原点）+ 地面 1 个
- `_update(dt)` 每帧：
  1. **玩家沿球面移动**：`persist lon`，每帧 `lon += dt * 0.02`；
     半径 `R = 1000`，`px = R * cos(lon)`、`pz = R * sin(lon)`，写入 `player.position.x/z`
  2. **原点重定位**：取 `origin_x = R * cos(lon - 0.01)`，`local_x = px - origin_x`，
     暴露 `local_err = abs(local_x - f32(local_x))`（评分器检查它远小于绝对坐标误差）
  3. **预算**：每帧 `stream_capacity(3 * 4096)`（3 块 × 4096 字节）
  4. **4 个 chunk**（`i` in `range(4)`）：
     - 位置 `tile_lon = (i - 1.5) * 0.01`，`tx = R*cos(tile_lon)`、`tz = R*sin(tile_lon)`
     - 距离 `d = distance(Vector3(px,0,pz), Vector3(tx,0,tz))`
     - **LOD** = `clamp(floor(log2(max(d,1)/4)), 0, 5)`（距离越远层级越高；
       基准 4 使 40 帧/d0≈17→95 的距离跨到 LOD 2~4，能验证层级真的随距离变）
     - id = `"chunk_" + str(i)`
     - 若 `d < 60` → `stream_load(id, lod, 4096)`
     - 否则若 `stream_has(id) == 1` → `stream_unload(id)`
  5. **暴露 vars**：`resident`、`used`、`rejects`、`local_err`、`lon`、`lod0`
     （`lod0` = 第 0 块本帧算出的 LOD，用 `var lod0 = ...` 在循环外记一次）

## 验收标准（评分器会检查）

1. 静态编译通过，实体 ≥ 2（player + 地面）
2. 用了 persist 存 lon（玩家状态跨帧）
3. VM 跑 40 帧无错误，trace 每帧带 `stream` 快照
4. **预算生效**：`trace.stream.resident` 所有帧 ≤ 3；`used` ≤ 12288
5. **真的加载了**：至少一帧 resident ≥ 1，累计 loads > 0
6. **LOD 随距离算**：`lod0` 序列里出现 > 0 的值（不是写死 0），且与距离对数关系一致
7. **精度策略正确**：`local_err` 明显小于同量级绝对坐标的 f32 误差（< 0.1）
8. **移动 + 卸载**：`lon` 单调增加，且 40 帧内 `stream_unloads()` 累计 > 0
   （玩家走远后旧块被释放）

## 提示与已知语言边界

- AGX v0.4 新增（详见 `agx/AGX_LANG.md` 第 7 节）：
  - 运行时可变容器 `persist cache = {}` / `cache[k] = v`
  - 球面数学 `atan2/log2/clamp/floor`、`f32(x)` 精度量化
  - 向量 `distance(a,b)`、`Vector3(x,y,z)` 运行时运算
  - 字符串拼接 `"chunk_" + str(i)`（**数字加法仍是数字**，别写错）
  - 虚拟流送账本 `stream_*`：`stream_capacity/load/unload/has/lod/resident/used/rejects/loads/unloads`
- `stream_load` 既可当语句，也可 `var ok = stream_load(...)` 取返回值（1 成功 / 0 拒绝）
- **本题（v0.4）用户函数只在编译期内联**：`_update` 里不能直接调用 `func lod_for(...)`，LOD 公式写内联表达式。v0.5 起 `_update` 才能调用用户函数——那是第 11 题的考点，本题按 v0.4 写法即可
- `stream_*` 是逻辑账本，不真实加载 tile——考的是加载策略算法，不是渲染管线
- 不需要随机数；一切用 `lon` 的确定性公式
