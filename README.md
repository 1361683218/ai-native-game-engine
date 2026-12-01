# AI 原生游戏引擎 · 验证优先

**这个项目真正做的事：不是再造一个游戏引擎，而是回答"AI 说它做出来了，怎么证明它真的做出来了"。**

引擎是回答这个问题的载体——要客观验收 AI 写的游戏，你得先有一个能跑、能看、能逐像素比对的底座。于是有了下面这套东西。

**渲染能力实拍**（Khronos Sponza，19 万顶点 / 26 万三角形，自研 glTF 解析器 + 16 pass 延迟管线）：

![Sponza 拱廊渲染](native-engine/docs/screenshots/sponza_hero.png)

**20 道考题的画面证据总览**（评分器逐像素比对的真实输出）：

![20 道考题的画面证据总览](native-engine/docs/screenshots/exam_contact_sheet.png)

## 核心：一套不哄人的验收体系

大部分 AI 代码项目的"测试通过"是自我安慰——自己出题、自己答题、自己判分，全绿但什么都没证明。这里不这么玩：

- **20 道由浅入深的考题**：贪吃蛇 / 打砖块 / Flappy Bird / 俄罗斯方块 → FPS 移动 / 追踪 AI / 包围战 → 粒子流送 / 网格邻居 / LRU → 视觉构图 / 动作捕捉 / 布料模拟 / SDF 光线步进。AI 考生用自定义 AGX 语言写答案，不碰 Rust 源码。
- **235 个检查点**，评分不只看 trace 变量——**渲染出画面逐像素比对**。第 18 题甚至渲染 4 个时刻的像素指纹，静态画面必挂。
- **防作弊是独立防线**：发现 AI 可以"只在公开采样帧动、其它帧静止"后，加了隐藏帧 2/5/12/19 验真；源码正则拦笨作弊、隐藏帧拦聪明作弊，两层独立。
- **裸考生实测**：去掉所有提示，让隔离子代理只凭文档答题。不是走过场——首轮 PASS 之后还揪出 8 条文档缺陷（最严重的是 `mood` 假功能：AI 以为调了色调，实际什么都不改），修掉再测。
- **画面证据审计**：trace 全绿≠画面语义对。曾发现评分满分但画面是根绿柱，于是把"一条命令给全部 20 题出图 + 拼图总览"做成工具（`exam_gallery.py`），让画面和评分必须同源。
- **8 道门禁一键验收**：Rust 单测 / Python 套件 / 正式考试 / 裸考生答案 / 考生答案回归 / 渲染基线 / 文档代码块 / 全量样例，一条命令出 JSON + HTML 报告，退出码可接 CI。
- **诚实记录负面结果**：README 里明写"软阴影试两次关掉""动画 mesh 进 AS 不成立""软粒子因 depth 互斥回退""`scene.subject` 是死元数据"。AI 生成的项目极少往 README 里写"这条路走不通"——但那恰恰是最该留下的信息。

验收报告见 [`native-engine/tests/game_exam/REPORT.md`](native-engine/tests/game_exam/REPORT.md)，一键复现见下方命令。

## 载体：从零写的引擎

`native-engine/` 是 Rust + wgpu 从零实现的 3D 引擎底座——16 pass 渲染管线（参考 UE5.6 结构，不提取代码）、自研 glTF 2.0 解析器（含骨骼动画）、Cook-Torrance BRDF、ACES、程序化天空、粒子、SSR/SSGI/玻璃折射、TAA、自动曝光。另有 AGX 声明式语言 + VM，让 AI 不写 Rust 就能搭场景、运镜、驱动逐帧逻辑。

**诚实状态**：技术底子扎实，但画面质感离 UE 差得远——CC0 资产偏摆件级，无草地/水面；硬件 RT 已接入主管线（真实 ray query），但当前是二值阴影、动画 mesh 不进加速结构。这些边界都写在 `native-engine/README.md` 的「诚实状态」里，不假装达标。

## 仓库导航

按时间线保留了几代技术路线，主线是 `native-engine/`，其余是历史：

| 目录 | 定位 | 状态 |
|---|---|---|
| [`native-engine/`](native-engine/) | **当前主线**：引擎 + AGX 语言 + MCP 工具层 + 20 题验收体系 | 持续推进 |
| `engine-study/`（仅本地） | UE 5.6 / Filament / Bevy 源码笔记，管线与公式依据 | 不入库 |
| [`archive/ai-engine/`](archive/ai-engine/) | 第一代 Python 逻辑内核，验证"生成→运行→验证→反馈"闭环 | 已归档 |
| [`archive/ai-engine-rs/`](archive/ai-engine-rs/) | 第一代 Rust 内核，与 Python 版做状态哈希跨语言一致性验证 | 已归档 |
| [`archive/web-engine/`](archive/web-engine/) | 第二代 Web 3D 引擎，AI 通过工具搭网页游戏 | 已归档 |

## 快速开始

```bash
cd native-engine
cargo build --release
cargo run --release -- output/render.png scenes/demo.json 1.5   # 离屏渲染
cargo run --release -- --window scenes/demo.json                # 原生窗口
python3 tools/verify_all.py --html                               # 8 道门禁 + HTML 验收报告
```

验收体系的完整入口见 [`tests/game_exam/REPORT.md`](native-engine/tests/game_exam/REPORT.md)，引擎细节见 [`native-engine/README.md`](native-engine/README.md)。

> 仓库只放代码与文档，不含模型贴图（`assets/` 本地保留）。要实际运行渲染，需自备对应 CC0 素材。
