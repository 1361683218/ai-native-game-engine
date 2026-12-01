# 考题 13：Tile 数据解析与安全查表（v0.7 表达式层）— 输出 tile_parser.agx

## 考点：字符串解析 + 守卫式访问——真实数据流里 key 经常不存在

前面 12 题的字典访问都是"确定存在"。这题考**不确定数据**：
从字符串记录里解析 tile id，再查一张不完整的表——直接 `d[k]` 会崩，
必须用短路守卫 `has(d,k) and ...` 或安全读取 `d.get(k, default)`。

## 需求

用 AGX v0.7 实现一个 tile 记录解析器：

- `_ready()` 搭场景：`player`（青色 cube）
- **预置数据**（在 `_update` 里用 `var` 定义，每帧同样）：
  - `var records = ["tile:1", "tile:2", "tile:1", "tile:9"]`（4 条记录）
  - `var lod_table = {"1": 2, "2": 4}`（只有 tile 1 和 2 有 LOD，tile 9 没有）
- `_update(dt)` 每帧：
  1. `persist idx = 0`，每帧 `idx += 1`；本帧记录 `rec = records[(idx - 1) % 4]`
  2. **字符串解析**（v0.7）：
     - `var pos = rec.find(":")`（冒号位置）
     - `var tid = rec.substr(pos + 1, 8)`（冒号后面的 id，如 "1"/"2"/"9"）
     - `var is_tile = "tile" in rec`（v0.7 in；恒真，但要写）
  3. **安全查表**（v0.7 短路 + get 二选一）：
     - `var lod = lod_table.get(tid, -1)`（安全读取，key 不存在返回 -1）
     - `var valid = has(lod_table, tid) and lod_table[tid] > 0`（短路守卫；tid="9" 时右侧不该求值）
  4. **累计**：
     - `persist hits = 0`；若 `valid == 1` → `hits += 1`（AGX 里布尔 `true` 等于 1、`false` 等于 0，`valid` 写成布尔或 0/1 数字都能过验收）
     - `persist miss_sum = 0`；若 `valid == 0` → `miss_sum += lod`（此时 lod=-1，累加成负数）
  5. **三元**（v0.7）：`var tag = "HIT" if valid == 1 else "MISS"`
  6. **暴露 vars**：`tid`、`lod`、`valid`、`tag`、`hits`、`miss_sum`、`idx`

## 验收标准（评分器会检查）

1. 静态编译通过，实体 ≥ 1
2. 用了 persist 存 idx / hits / miss_sum
3. VM 跑 8 帧无错误（覆盖两轮 4 条记录）
4. **字符串解析正确**：`tid` 序列为 `1,2,1,9,1,2,1,9`
5. **get 安全读取**：`lod` 在 tid=9 时为 -1（没崩），tid=1 时为 2，tid=2 时为 4
6. **短路守卫**：tid=9 时 `valid=0` 且 VM 不报错（直接 `lod_table[tid] > 0` 会崩）
7. **三元正确**：`tag` 与 `valid` 一致（HIT/MISS）
8. **累计正确**：8 帧内 hits=6（tile 1/2 各 3 次），miss_sum=-2（tile 9 两次 × -1）
9. **源码用到了**：`find`、`substr`、`in`、`get`、`and` 短路、三元（检查关键 token）

## 提示与已知语言边界

- v0.7 字符串方法：`s.find(sub)` 返回位置（找不到 -1）、`s.substr(start, len)` 取子串
- v0.7 `in`：`"tile" in rec` 判断子串；`"1" in lod_table` 判断 key
- v0.7 `d.get(k, default)`：key 不存在返回 default，**不报错**
- v0.7 短路 `and`：`has(d,k) and d[k] > 0` 在 key 不存在时右侧不求值——这是守卫写法的核心
- 三元：`"HIT" if valid == 1 else "MISS"`（条件在中间）
- `records[(idx - 1) % 4]`：数组下标用算式（v0.3 已支持）
- 不需要随机数；4 条记录循环两轮足以验证全部语义
