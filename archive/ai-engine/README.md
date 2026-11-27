# AI 原生游戏引擎 · L0 内核

一个"天生给 AI 调用"的游戏引擎最小内核。目标不是画面，而是把**生成 → 运行 → 验证 → 反馈**做成机器闭环，让每一轮迭代都能被自动验收。

**现在有双实现**：Python 参考实现（`ai-engine/`）+ Rust 性能实现（`../ai-engine-rs/`）。两者共享同一状态协议，用 SHA256 状态哈希做跨语言一致性验证。

## 快速开始

```bash
# Python 参考实现
python3 -m unittest discover -s tests -v   # 15 项回归测试
python3 demo.py                             # 端到端闭环演示
python3 tools/export_vectors.py             # 导出状态哈希向量
python3 tools/export_tool_vectors.py        # 导出工具调用向量
python3 mcp_server.py                        # Python 版 MCP server (stdio)
python3 tests/mcp_parity.py                  # 与 Rust 版做 21 项协议对比

# Rust 实现（含跨语言校验 + 性能基准）
cd ../ai-engine-rs
cargo build --release && ./target/release/ai-engine-rs
cargo test
```

Python 无第三方依赖，3.10+（实测 3.13）。Rust 需要 cargo（实测 1.100.0）。

## 为什么是双实现

用户提出 Rust 的初衷是"提速 + 跨平台"。这里把它变成了一次更硬的验证：

- **跨语言哈希一致性**是最强的确定性证明。两个独立实现、两种语言、两套数据结构，对同一输入必须算出逐字节相同的状态哈希。对不上就说明状态协议有漏洞。
- **Rust 是性能实现**：修掉实体克隆后达到约 100 万 steps/s，是 Python 参考实现的 4.5 倍。
- **Python 是参考实现**：可读性强，作为协议权威和快速迭代的沙盒。

向量文件 `tests/parity_vectors.json` 是两边的契约，包含 8 组场景（3 个种子初始态、右行、跳跃周期、混合输入、bot 通关）。

`tests/tool_vectors.json` 是第二层契约：5 组工具调用序列的返回结果，确保 AI 看到的接口在两种语言里也一致。

**Rust 版已补齐工具层并做成 MCP server**（`../ai-engine-rs/src/bin/mcp_server.rs`），AI 现在可以直接驱动高性能内核，不用绕道 Python。

## 四层结构

| 层 | 文件 | 职责 |
|---|---|---|
| 状态层 | `engine/state.py` | ECS 容器、规范化导出、SHA256 状态哈希。**可信根** |
| 运行层 | `engine/platformer.py` `engine/engine.py` | 固定时间步、定点数物理、碰撞、胜负判定 |
| 工具层 | `engine/tools.py` | 6 个带 JSON Schema 的工具，AI 唯一操作入口 |
| 验证层 | `engine/verify.py` | 断言、黄金快照、bot 通关、汇总报告 |
| 渲染层 | `engine/render.py` | ASCII / 彩色 ANSI 渲染（可选，不进状态哈希） |
| 关卡生成 | `engine/levelgen.py` | 基于物理约束的随机关卡生成 |
| 可玩性 | `engine/playability.py` | 批量评估通关率、步数、综合分数 |
| 优化管线 | `engine/pipeline.py` | 生成→评估→判定→迭代闭环 |
| MCP 内容 | `engine/mcp_content.py` | resources / prompts 定义，与 Rust 版严格对应 |
| MCP 服务 | `mcp_server.py` | stdio JSON-RPC server，与 Rust 版协议一致 |

辅助：`engine/rng.py` 是确定性随机数（xorshift32），RNG 状态参与哈希。

## 三条设计原则

**1. 确定性优先。** 所有物理量是整数定点数（`SCALE=256`），不用浮点。固定时间步，`step()` 不接受真实时间。同样种子 + 同样输入 = 同样状态哈希，逐帧可复现。

**2. 一切皆工具。** AI 不接触 Python 对象，只调用 `call_tool(name, arguments)`。工具带 JSON Schema，将来直接映射成 MCP / function calling，不用改架构。

**3. 验证机器判定。** 断言（不越界、不穿墙、无 NaN）、黄金快照（哈希对比）、bot 通关（可通关性证明）。全部通过才允许合并；失败原因直接回传 AI 形成闭环。

## 关于"自举"

当前是 **L0 → L1 之前**。自举的完整含义是"AI 改引擎源码 → 跑全套回归 → 绿了才落地"，这需要 L2。现在打好的地基是：

- 状态可导出、可哈希 → AI 能确切知道"改完变成什么样"
- 工具层带 schema → AI 能操作世界，不靠猜
- 验证层自动化 → AI 能自己判定对错，不靠人眼

## 下一阶段（L1）

1. 把 `scripted_bot` 换成真正的 AI 策略生成器，验证层接口不变
2. 给 Rust 版补上工具层（`call_tool` 等价物），让它也能被 AI 直接驱动
3. 增加随机关卡生成 + 自动通关率作为"可玩性"指标
4. 加渲染层（可选，不进入状态哈希）—— 先文本/ASCII，再 2D
5. 把工具层暴露成 MCP server，让外部 Agent 直接调（Rust 版更适合做这件事）

## 已知边界

- 能自动验证的是"正确性"，不是"好玩"。美术观感、趣味性短期仍需人或奖励模型。
- 当前 `scripted_bot` 是可通关性的可执行证明，不是 AI 玩家。
- 黄金快照 `tests/golden.json` 由 demo 首次生成，之后作为回归基线纳入版本管理。
- Rust 版目前只有内核 + 验证，工具层尚未移植；AI 驱动仍走 Python 版。
- 跨平台指"源码可编译到各平台"，尚未实测交叉编译产物。下一步用 `cross` 验证 aarch64/wasm32。
