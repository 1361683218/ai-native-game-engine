# 考题 11：网格邻域流式加载（模块化：用户函数复用）— 输出 grid_neighbors.agx

## 考点：把重复逻辑抽成函数——大世界代码可维护性的核心

第 10 题的辅助函数只能写在 `_ready`；**v0.5 起 `_update` 里也能调用用户函数了**。
这题考你能不能用函数消除重复：同一个 LOD 公式、同一个 tile id 格式，会在 9 个邻格上各用一次。

## 需求

用 AGX v0.5 实现一个 2D 网格的邻域流式加载器（星球局部切平面的简化模型）：

- `_ready()` 搭场景：`player`（青色 cube）
- **定义两个纯表达式用户函数**（v0.5 运行时可调用）：
  - `func cell_id(x, y): return ...` → 字符串 `"c" + str(x) + "_" + str(y)`
    （例如 `cell_id(2, -3)` → `"c2_-3"`）
  - `func lod_for(d): return ...` → `clamp(floor(log2(max(d,1)/4)), 0, 5)`
- `_update(dt)` 每帧：
  1. **玩家在网格上移动**：`persist gx = 0`、`persist gy = 0`；
     每帧 `gx = gx + 1`（沿 x 前进，模拟移动）
  2. `stream_capacity(4 * 4096)`
  3. **3×3 邻域**：`for dx in range(3): for dy in range(3):`
     - 邻格坐标 `nx = gx + dx - 1`、`ny = gy + dy - 1`
     - `d = hypot(nx - gx, ny - gy)`（**注意用 hypot，不是 sqrt**）
     - `id = cell_id(nx, ny)` ← **必须调用函数**，不能手写拼接
     - `lod = lod_for(d * 16)` ← **必须调用函数**
     - 若 `d < 1.5` → `stream_load(id, lod, 4096)`
       （成本 4096，预算只有 4 块，所以 9 格里近的会被拒一部分）
  4. **暴露 vars**：`center_id`（`cell_id(gx, gy)`）、`loaded`（`stream_resident()`）、
     `max_lod`（本帧 9 格里最大的 lod）、`gx`

## 验收标准（评分器会检查）

1. 静态编译通过，实体 ≥ 1
2. 用了 persist 存 gx（玩家位置跨帧）
3. VM 跑 6 帧无错误
4. **函数确实存在且被调用**：源码定义 `cell_id` 与 `lod_for`，且 `_update` 里用 `cell_id(...)` /
   `lod_for(...)` 形式调用（不是手写内联拼接）
5. `center_id` 格式正确：`c1_0` / `c2_0` / ...（因步骤 1 先 `gx = gx + 1` 再取 id，首帧为 `c1_0`）
6. max_lod 随距离变化：出现 > 0 的值（d*16 让远邻格跨到 LOD 2+）
7. 预算生效：`trace.stream.resident` 所有帧 ≤ 4
8. 真的加载了：至少一帧 resident ≥ 1，累计 loads > 0

## 提示与已知语言边界

- v0.5 用户函数：**函数体只能有一条 `return expr`**；多语句/while 会明确报错
- 支持嵌套调用（`a` 调 `b` 调 `c`），深度上限 16
- `hypot(x, y)` 计算 √(x²+y²)，比 `sqrt(x*x+y*y)` 可读
- 字符串拼接 `"c" + str(x) + "_" + str(y)`：数字 `str(-3)` 会得到 `"-3"`
- `for dx in range(3): for dy in range(3):` 嵌套循环在 `_update` 里是运行时循环（≤512/帧）
- 不需要随机数；gx 递增是确定性模拟
