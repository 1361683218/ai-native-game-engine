# AI 原生游戏引擎 · Rust 内核

Python 参考实现 `ai-engine/` 的 Rust 版本。共享同一状态协议，通过状态哈希做跨语言一致性验证。

## 快速开始

```bash
cargo build --release
./target/release/ai-engine-rs   # 跨语言校验 + bot 通关 + 断言 + 性能基准
cargo test                      # 单元测试
```

依赖：`serde_json`、`sha2`。两者都是成熟稳定的库。

### MCP server（AI 直接驱动引擎）

```bash
cargo build --release --bin mcp_server
python3 tests/mcp_smoke.py                # 17 项协议冒烟测试
cd ../ai-engine && python3 tests/mcp_parity.py   # 25 项两端协议对比
```

stdio JSON-RPC 2.0 协议，无外部 SDK。引擎状态在 server 生命周期内保持，AI 可连续调用 reset/step/query。

三类能力全部就位：

- **tools（12 个）**：reset / step / query / spawn / get_state / get_status / render / render_ansi / generate_level / load_level / evaluate_levels / optimize_level，每个带 JSON Schema
- **resources（5 个）**：`engine://protocol`（状态协议）、`engine://tools`（工具清单）、`engine://state`（当前状态）、`engine://view`（ASCII 画面）、`engine://verification`（验收规则）
- **prompts（4 个）**：`play_level`（带 seed 参数）、`verify_change`（改动验收）、`read_state`（状态读取）、`generate_level`（带 theme/difficulty 参数，用 spawn 搭关卡并验证可通关）

resources 让 AI 读到引擎说明书和运行时状态，不用猜；prompts 给 AI 开箱即用的工作流。诊断信息走 stderr，stdout 只输出协议消息。

**Python 版也有等价 MCP server**（`../ai-engine/mcp_server.py`）。`tests/mcp_parity.py` 发同一批 25 个请求给两端，逐条对比响应——这个对比抓出过两处 Rust schema 漏写的 description，是防止协议漂移的护栏。

接入 WorkBuddy / Claude Desktop 的配置：

```json
{
  "mcpServers": {
    "ai-engine": {
      "command": "/绝对路径/ai-engine-rs/target/release/mcp_server",
      "args": []
    }
  }
}
```


### ASCII 渲染层

`src/render.rs` 把世界渲染成 80×24 字符网格：`@` 玩家 / `#` 平台 / `G` 终点 / `.` 空地。

纯函数、只读状态、不进入状态哈希。通过 `render` 工具或 `engine://view` 资源访问。
`render_ansi` 是彩色版本（玩家青 / 平台蓝 / 终点黄 / 空地灰），按连续段批量上色避免逐字符切换。两端逐字符一致。

```bash
cd ../ai-engine && python3 -c "
from engine.engine import Engine
from engine.render import render
print(render(Engine(seed=1).world))
"
```

Python 与 Rust 渲染逐字符一致：工具向量里有 `render_fresh` 和 `render_after_step` 两组验证。

## 为什么用 Rust

**跨平台**：单一代码库可编译到 macOS / Linux / Windows / WebAssembly，无运行时依赖，产物是单个二进制。C++ 也能跨平台但工具链碎片化，构建脚本复杂。

**提速**：实测约 100 万 steps/s，是 Python 参考实现的 4.5 倍（同样物理逻辑，无渲染）。

**内存安全**：AI 生成的代码将来要直接改引擎自身。Rust 的类型系统和借用检查器能在编译期挡住整类内存错误——这是 C++ 给不了的保障，对"AI 自举改引擎"这个目标尤其关键。

## 跨语言一致性验证

这是本项目的核心验证手段，比单元测试更硬：

```
Python 实现  --导出-->  tests/parity_vectors.json  <--重放--  Rust 实现
                              8 组场景
```

`main.rs` 读取向量文件，逐条重放，对比：
- 状态哈希（SHA256 规范化 JSON）
- 完整状态对象（逐字段）

当前 8 条全部 `hash=OK state=OK`：3 个种子的初始态、右行 100 帧、跳跃周期 240 帧、混合输入 300 帧、bot 通关。

**任何一边改了物理或状态协议，必须重新导出向量并确认两边仍一致。** 这是防止实现漂移的护栏。

```bash
cd ../ai-engine && python3 tools/export_vectors.py   # Python 端重新导出
cd ../ai-engine-rs && ./target/release/ai-engine-rs  # Rust 端验证
```

## 模块结构

| 文件 | 职责 |
|---|---|
| `src/rng.rs` | xorshift32，与 Python `rng.py` 逐位一致 |
| `src/state.rs` | ECS + 规范化导出 + SHA256 哈希 |
| `src/platformer.rs` | 定点数物理（SCALE=256），零实体克隆 |
| `src/engine.rs` | 固定时间步循环 |
| `src/verify.rs` | 跨语言重放、工具一致性、不变量断言、bot 通关 |
| `src/tools.rs` | 12 个带 JSON Schema 的工具，AI 唯一操作入口 |
| `src/render.rs` | ASCII 渲染层（可选，不进状态哈希） |
| `src/mcp.rs` | MCP resources / prompts 定义与内容生成 |
| `src/levelgen.rs` | 随机关卡生成（基于物理能力约束） |
| `src/playability.rs` | 可玩性度量（通关率/步数/分数） |
| `src/pipeline.rs` | 关卡优化管线（生成→评估→判定→迭代） |
| `src/bin/mcp_server.rs` | stdio JSON-RPC MCP 协议层 |

## 踩过的坑

**实体克隆导致性能倒退**：初版为绕开借用检查器，每帧克隆所有实体和 `serde_json::Map`，性能跌到 0.2M steps/s，比 Python 还慢。改成轻量 `Geom`（4 个 i64）后恢复到 1.0M。**跨语言哈希验证保证了优化没有改变行为**——8 条向量在优化前后都一致。

**Python floor 除法**：`jitter // 2` 在负数时 Python 向下取整、Rust 向零截断。用 `floor_div()` 显式复现，否则种子不同时状态会分叉。

## 双层一致性验证

除了状态哈希向量，现在还有**工具层向量**：`../ai-engine/tests/tool_vectors.json`。

Python 导出 13 组工具调用序列（重置、推进、查询、渲染、关卡生成、可玩性评估、错误路径）的返回结果，
Rust 逐条重放并对比结果 JSON。两个独立实现的"AI 接口"必须完全一致。

运行主程序会同时验证两层：状态哈希 8 条 + 工具调用 13 组。

## 跨平台验证

```bash
bash tests/cross_platform.sh   # aarch64 原生 + wasm32 运行时完整验证
```

已验证的平台：

| 平台 | 编译 | 运行 | 状态哈希 |
|---|---|---|---|
| aarch64-apple-darwin（本机原生） | ✓ Mach-O arm64 | ✓ | 8 条状态 + 5 组工具全过 |
| wasm32-unknown-unknown | ✓ 标准 wasm MVP | ✓ Node 加载运行 | 5 场景与 Python 基准逐字节一致 |
| aarch64-unknown-linux-musl | ✓ ELF aarch64 静态链接 551K | ELF 结构验证通过；运行时需 qemu/Linux 环境 | — |
| aarch64-unknown-linux-gnu | ✓ 库产物 | 需 glibc sysroot | — |

**WebAssembly 验证是最强的跨平台证据**：Python → 原生 Rust → WebAssembly，三种执行环境对同一输入算出相同哈希，包括 bot 通关 757 帧的 `dbb7b764...`。

aarch64-linux 静态二进制的链接方式（macOS host 上）：

```bash
RUST_LLD=$(find ~/.rustup -name rust-lld -type f | head -1)
mkdir -p /tmp/aarch64-lld-bin && ln -sf "$RUST_LLD" /tmp/aarch64-lld-bin/ld.lld
RUSTFLAGS="-C linker=clang -C link-arg=--target=aarch64-linux-musl \
  -C link-arg=-B/tmp/aarch64-lld-bin -C link-arg=-fuse-ld=lld" \
  cargo build --release --target aarch64-unknown-linux-musl
```

关键点：musl 自带静态 sysroot 不需要外部 libc；rust-lld 必须命名为 `ld.lld` 并用 `-B` 指定目录，否则报 "lld is a generic driver"。`tests/cross_platform.sh` 已固化这套流程。

`python3 tests/verify_elf.py` 静态验证产物结构（magic / 64-bit / EXEC / AArch64 machine=183 / 无 PT_INTERP 静态链接），5/5 通过。

**运行时验证未在本环境完成**：brew 安装 qemu 被 `sandbox-exec` 策略挡住（含沙箱外尝试），Android AVD 系统镜像不完整。在有 qemu-user 或 aarch64 Linux 的环境里运行：

```bash
qemu-aarch64 target/aarch64-unknown-linux-musl/release/ai-engine-rs
```

跨平台行为一致性已由 wasm32 运行时验证兜底（Python → 原生 Rust → WebAssembly 同哈希）。

`wasm-bridge/` 是纯 C ABI 桥接（不用 wasm-bindgen），Node 通过 `WebAssembly.instantiate` 直接调用：
- `engine_init(seed)` / `engine_step(input_mask)` / `engine_hash(out_ptr)` / `engine_tick()` / `engine_status()`
- `tests/wasm_parity.mjs` 加载 wasm 跑 5 个场景，对比 Python 导出的向量

## 随机关卡与可玩性度量

`src/levelgen.rs` / `../ai-engine/engine/levelgen.py` 按种子生成关卡。

关键教训：初版按理论跳高 5.25px 设计平台高差，bot 通关率 **0/10**。实测发现物理里每帧先加重力，真实跳高只有 **4.77px**，平台侧面把玩家卡住。按真实能力收紧约束（高差 ≤3px、间距 ≤5px）后通关率 **10/10**。

`src/playability.rs` / `../ai-engine/engine/playability.py` 批量评估关卡：通关率、平均步数、死亡率、超时率、综合分数。通过 `evaluate_levels` 工具暴露给 AI。

这是"可验证闭环"的第一层质量信号：它证明关卡**可玩**，不证明**好玩**。

## 关卡优化管线

`src/pipeline.rs` / `../ai-engine/engine/pipeline.py` 实现闭合的反馈循环：

```
给定 seed + difficulty + target_ticks
    ↓
生成关卡 → bot 评估 → 达标？ ─是→ 返回最佳关卡 + 迭代历史
    ↑                  │
    └── 否 ← 派生新种子 ┘
```

`optimize_level` 工具暴露给 AI。`generate_level` prompt 已改为优先走管线，手工 spawn 只作兜底。
两端逐轮对比轨迹（含 6 轮未达标的完整历史），验证的是整条管线而非单点。

实测：目标可达时 1 轮收敛；不可达时迭代满上限并选出最接近目标的可通关关卡。

## 下一步

1. 在 Linux 环境用 `cross` 验证 aarch64-linux 二进制运行
2. 渲染层扩展：雪碧图 / 2D 像素
3. L1：用真 AI 策略替换 scripted_bot，验证层接口不变
