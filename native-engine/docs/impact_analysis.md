# 影响分析层：从一句 grep 到依赖图查询

## 起点：dev_loop 里的 grep

用户观察到代码里有个 grep 机制——`dev_loop.py` 用
`grep -rlE "import {tool}" tests/` 找"哪个测试 import 了改动的工具"，
从而只跑相关测试、不做全量。这正是"能不要全量就不要全量"纪律的实现。

## 三个局限

1. **只查一层**：`test_x` import `tool_a`、`tool_a` import `tool_b`，
   改 `tool_b` 时 grep 找不到 `test_x`。
2. **子串误报**：`grep "import gene"` 会匹配 `import impact`（gene 是 impact 的子串），
   选中根本无关的测试。
3. **硬编码映射**：crate / 文档 / AGX / 材质各靠一组 `if/elif` 前缀判断，
   新增文件类型要改多处，改一处漏一处。

## 推广：一张图 + 一次查询

`tools/impact.py` 建依赖图（AST 精确解析 Python import，不靠正则子串）：

- 节点：`tool:xxx` / `test:xxx` / `crate:xxx` / `doc:xxx` / `agx:xxx`
- 边：A 依赖 B
- 查询：`impacted(changed)` = B 的反向可达闭包（谁依赖我）

**枢纽剪枝**是关键设计：`mcp_server` 这类被几十个测试 import 的聚合器入度极高，
若让它继续传播，改任何一个工具都会波及全部测试，dev_loop 退化成事实全量。
所以枢纽本身算受影响，但不再向下扩散；枢纽自身改动时则完整覆盖它的测试。

实测影响面（本机图：129 节点 / 186 边）：

| 改动 | 受影响测试 | 说明 |
|---|---|---|
| `tools/gene.py` | 1 | mcp_server 被剪枝 |
| `tools/playability.py` | 6 | 旧 grep 只找到 3 |
| `tools/mcp_server.py` | 26 | 枢纽自身改动，全覆盖 |

## 三个消费者，单一数据源

1. **dev_loop**：`classify()` 用 `impact.impacted()` 替代 grep；被改的测试文件
   本身也纳入（它是 seed，不在 affected 里）。
2. **AI 自查**：MCP `impact_query(changed=[...])`，改代码前先问影响面。
   和 dev_loop 查同一张图——不会出现"AI 以为只改一处、实际漏测一片"。
3. **等价回归**：`tests/test_impact.py` 8 条测试锁死
   - 直接依赖等价旧 grep（playability 3 个测试）
   - 不再有子串误报（gene ≠ impact）
   - 传递闭包 > 直接依赖（合成图精确验证）
   - 枢纽剪枝不退化成全量（≤8 个测试）

## 使用

```bash
python3 tools/impact.py --changed tools/gene.py          # 人读
python3 tools/impact.py --graph                          # 调试整张图
```

MCP：`impact_query(changed=["tools/gene.py"])`，加 `direct_only: true` 等价旧 grep。

## 边界

- 只建项目内依赖（标准库/第三方不建边，否则入度爆炸）。
- Rust 跨 crate 边目前只识别 `use crate::`；`mod` 声明的细粒度文件级依赖未建，
  crate 级测试仍由 dev_loop 的 `cargo test -p <crate>` 覆盖。
- 图是每次查询时现建的（毫秒级），不落盘——避免缓存过期导致漏测。
