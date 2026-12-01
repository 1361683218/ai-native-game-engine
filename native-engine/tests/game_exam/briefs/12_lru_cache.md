# 考题 12：LRU 缓存淘汰（v0.6 语法综合）— 输出 lru_cache.agx

## 考点：有限容量下"命中前移、未命中淘汰最旧"——大世界流式加载的真实内核

前面 11 题的 `stream_*` 只考预算约束。这题考**淘汰策略**：
缓存容量固定，未满时新 id 追加到尾部，满了踢掉最旧的。注意：**本题按下方步骤实现的是"命中计数 + 未命中追加 + 超容淘汰最旧"的简化策略，命中时只计分、不做前移**——严格教科书 LRU 的"命中前移"在这里不需要，照步骤写即可。

## 需求

用 AGX v0.6 实现一个 LRU tile 缓存：

- `_ready()` 搭场景：`player`（青色 cube）
- `_update(dt)` 每帧：
  1. `persist recent = []`（访问历史数组，**最近访问的在尾部**，容量上限 3）
  2. `persist hits = 0`（命中次数，用**复合赋值** `hits += 1` 累加）
  3. `persist gx = 0`，每帧 `gx += 1`；本帧访问 `id = (gx * gx) % 7`
     （序列 1,4,2,2,4,1,0,... —— 有重访可命中，也涉及 4 个不同 tile，
       容量只有 3 → 必然发生淘汰。12 帧应命中 ≥3 次、淘汰 ≥2 次）
  4. **查找 + break**：
     ```
     for i in range(len(recent)):
         if recent[i] == id:
             hits += 1
             break        # 命中就提前退出，别继续找
     ```
     （v0.6：`break` 在 for 里可用；用 `continue` 也可以但别改变语义）
  5. **未命中处理**：若没命中（`hits` 没增加），`recent.append(id)`；
     若 `len(recent) > 3` → `recent.erase(0)` 淘汰最旧
     （v0.6：容器方法 append/erase）
  6. **配合账本**：`stream_capacity(3 * 1024)`；未命中时 `stream_load("t"+str(id), 0, 1024)`，
     淘汰时 `stream_unload("t"+str(oldest))`
  7. **暴露 vars**：`hits`（累计命中）、`recent_len`（当前缓存长度）、
     `last_evicted`（本帧淘汰的 id，没淘汰则 -1）、`gx`

## 验收标准（评分器会检查）

1. 静态编译通过，实体 ≥ 1
2. 用了 persist 存 recent / hits / gx
3. VM 跑 12 帧无错误（覆盖 3 轮 0,1,2,3 访问）
4. **复合赋值生效**：源码用 `+=`；hits 随帧递增（12 帧应命中 ≥3 次）
5. **break 生效**：源码在命中分支用 `break`；hits 不超过每帧 1 次（`max - min ≤ 1`）
6. **LRU 淘汰生效**：`recent_len` 所有帧 ≤ 3；`last_evicted` 至少出现一次 ≥ 0
7. **容器方法生效**：源码用 `append` 与 `erase`
8. **账本配合**：`trace.stream.resident` 所有帧 ≤ 3，累计 loads > 0

## 提示与已知语言边界

- v0.6 容器方法：`arr.append(x)` / `arr.erase(i)` / `arr.pop_back()` / `arr.clear()`
- v0.6 复合赋值：`x += 1`（支持 persist 变量）；容器索引 `arr[i] += 1` 不支持，用 `arr[i] = arr[i] + 1`
- v0.6 `break` 在 for/while 里可用，裸 break 会报错
- `len(recent)` 是数组长度；`range(len(recent))` 在 `_update` 里是运行时循环
- 判断"没命中"：可用 `var before = hits`，循环后比较 `hits == before`
- 字符串拼接 `"t" + str(id)` 是运行时拼接
- 需要 `oldest` 时：`recent[0]` 读第一个元素
- 不需要随机数；gx² % 7 的确定性访问序列同时覆盖命中与淘汰
