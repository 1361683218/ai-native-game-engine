# AI 原生游戏引擎 · 仓库导航

这是一个探索性仓库，里面按时间线保留了几代技术路线。**当前主线是 [`native-engine/`](native-engine/)**，其余目录是历史路线或参考资料。

## 目录说明

| 目录 | 定位 | 状态 |
|---|---|---|
| [`native-engine/`](native-engine/) | **当前主线**：Rust + wgpu 从零写的 3D 引擎，16 pass 渲染、glTF PBR 模型、macOS 原生窗口、MCP 工具层，内含 AGX 语言 VM 与 18 题验收体系 | 持续推进 |
| `engine-study/`（仅本地） | 读 UE 5.6 / Filament / Bevy 源码的笔记，是 `native-engine` 的 ACES 常量、pass 顺序、PBR 公式依据；纯参考，不入库 | 本地保留，GitHub 上不可见 |
| [`archive/ai-engine/`](archive/ai-engine/) | 第一代：L0 逻辑内核（Python），只做"生成→运行→验证→反馈"机器闭环，不追求画面 | 已归档 |
| [`archive/ai-engine-rs/`](archive/ai-engine-rs/) | 第一代：同一内核的 Rust 实现，与 Python 版用状态哈希做跨语言一致性验证 | 已归档 |
| [`archive/web-engine/`](archive/web-engine/) | 第二代：Web 3D 引擎，AI 通过工具搭网页游戏 | 已归档 |

## 为什么要归档

这几代路线是同一天里逐步试出来的：先做纯逻辑内核（验证 AI 闭环能不能跑通），再上 Web 渲染（验证工具驱动画面），最后发现要达到目标质感只能自己写原生渲染管线，于是有了 `native-engine`。

`archive/` 里的代码**没有删除**——它们记录了每一步的思路和验证方法（跨语言 parity、MCP 协议、场景工具链），这些经验后来都用在了 `native-engine` 上。归档只是为了让人进仓库第一眼就看到主线，不在几个平级目录里找。

## 快速开始

主线引擎的构建、运行、MCP 接入方式见 [`native-engine/README.md`](native-engine/README.md)。

```bash
cd native-engine
cargo build --release
cargo run --release -- output/render.png scenes/demo.json 1.5   # 离屏渲染
cargo run --release -- --window scenes/demo.json                # 原生窗口
bash tools/package_mac.sh                                       # 打 dmg
python3 tools/verify_all.py --html                               # AGX 7 道门禁 + HTML 验收报告
```
