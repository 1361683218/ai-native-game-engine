# AI 主导架构：把安全与性能从提示词搬进语言

> 2026-12-03。用户核心指正：
> "一般引擎把这些工作交给玩家，顶多让 AI 参与，没有让 AI 主导的。
> 安全、性能 AI 自己也要考虑，就像写代码要考虑内存释放、资源释放。
> 用提示词约束本质上不稳。架构还要更新，我们是在创造一个新的东西。"
>
> 这是 `distribution_architecture.md` 与 `performance_and_runtime_budget.md` 的架构总纲。

## 零、范式定位：什么是"AI 主导"

| | 传统引擎 | 本项目的目标 |
|---|---|---|
| 主要作者 | 人 | AI |
| 安全/性能谁负责 | 开发者自觉 + 运行时检测 | **语言与编译器保证** |
| 约束载体 | 文档 / 提示词 / code review | **类型 / 效果系统 / 预算** |
| 犯错后果 | 上线后内存泄漏、崩溃 | 编译期拒绝或准入期拒载 |

类比：C 语言"记得 free"靠人自觉，AI 写 C 照样忘；Rust 用所有权把它变成编译期保证。
**我们要做的是游戏领域的 Rust 所有权——让"忘记释放资源"在语法层不可能。**

提示词为什么不够：它是建议，不是机制。端到端验收实测过——prompt 里写了
"不要在 _update 里 add_entity"，LLM 照样写，编译过、90 帧过、350 帧崩 `__kw`。
只有编译器拒绝是确定性的。

## 一、三层契约（架构总图）

### ① 语法契约（已强）
封闭词汇表 + 编译期校验 + 拼写建议。写错当场拒绝，带真实行号。
AI 不需要"记得别写错"——语言里就没有错的词。

### ② 资源契约（本次新建，已落地第一版）
每个内置方法有 **effect 标签**，每个函数有**分配作用域**：

| 作用域 | 含义 | 允许 |
|---|---|---|
| `_ready` | 分配期 | alloc + transient + io |
| `_update` | 稳态期 | transient + io，**禁止 alloc** |

- `alloc`（结构性分配）：`add_model` / `add_entity` / `add_light` / `add_particles`
  / `add_component` / `frame_subject`
- `io`（受控副作用）：`audio_play` / `net_send` / `save_set` / `emit` / `print`
- `transient`（每帧瞬态）：其余全部（写变量、移动实体、HUD、状态机）

实现：`crates/engine-agx/src/effects.rs`，在 `compile_source_with_registry` 的
expand 之前扫描原始 AST，递归进 if/for/while/try/match。
**必须在 expand 之前**——expand 只保留 `_ready` 入口，`_update` 会被丢掉。

违规输出和封闭词汇表报错同源：
```
stage: "effects", code: "E_EFFECT", line: 9
error: add_entity() 是结构性分配(alloc)，写在 _update 里会在长跑时产生单调增长
next:  把 add_entity() 移到 _ready；_update 里用实体池现有 id 改位置/颜色/显隐，
       或把实体移到 y=-100 隐藏，或用 pool_spawn 从预分配池取
```
`next` 指向已有原语，不是空话。

### ③ 行为契约（已强）
fitness / 长跑 / 对抗 regret / 资源斜率——客观可复算，不靠 AI 自评。
AI 不需要"觉得能玩"，引擎给数字。

**关键转变：安全与性能是引擎给的反馈，不是提示词里的祈祷。**

## 二、AI 如何"主导"而不是"被防"

三层契约不是围墙，是**AI 的仪表盘**：

1. **写之前**：`agx_capabilities()` 现在返回 `effect_scopes`——
   AI 查能力就看到 `alloc_only_in_ready` 和 `io_allowed_in_update`，
   不用等编译错误才知道规则。单一数据源（和编译器共用 `effect_of`）。
2. **写之中**：编译器即时拒绝，给行号 + 可执行修复建议。
3. **写之后**：fitness / 长跑 / 资源斜率给客观分数，进下一轮 prompt。

这就是"让 AI 考虑内存释放"的正确实现：**不是告诉它要考虑，是让它写下的每一行
都自动带上资源语义，并由编译器结算。** 像 Rust 的 borrow checker，
程序员不用"记得"借用完没有——编译器替你记得。

## 三、本次落地清单（可验收）

- `crates/engine-agx/src/effects.rs`（新）：Effect 标签 / Scope 规则 / `check_source`。
- `codegen.rs`：`capabilities()` 增加 `effect_scopes`，AI 可发现。
- `lib.rs`：编译管线在 expand 前接效果检查。
- 4 条新单测：拒绝 `_update` 里 alloc / 嵌套 if 也抓 / 合法瞬态 IO 不误伤 /
  `_ready` 里 alloc 合法。**engine-agx 110 测试全过**。
- 端到端：`/tmp/leak_game.agx`（历史 bug 复现）当场拒绝，行号 9；
  基因组合出的合法游戏照常编译。
- 回归：考试 20 题 235 检查点全过（零误伤）。

## 四、架构还需更新什么（诚实：未实现）

1. ~~**预算类型**~~（已落地 2026-12-03）：`scene` 块声明 `budget_entities N` /
   `budget_particles N`，编译器静态数实体数（`for` 按展开后计），超预算或超硬上限
   （实体 96 / 粒子 4096）当场 `E_BUDGET`；不声明也用硬上限兜底。
   `agx_capabilities().budget` 暴露语法和上限，`AGX_LANG.md` 写进文档。
   4 条单测 + 考试 235 检查点零误伤。
2. ~~**实体生命周期绑定**~~（已落地 2026-12-03）：`entity.active` 作为一等存活状态，
   `kill_entity(id)` / `revive_entity(id)` / `reset_scene()` / `is_active(id)` 四个动词。
   旧的 pool_*/hide_all 写入时同步 active（混用不矛盾），判定时 active 缺失才回退 y>=-50。
   `reset_scene()` 恢复编译后场景快照 → 关卡切换零残留（Rust drop 的 AGX 等价）。
   实体数仍编译期固定、渲染层零改动。4 条单测（含 10 万次 kill/revive 长跑）+
   考试 235 检查点 + 渲染基线零回归。
3. **效果系统的 VM 侧执行**：现在只校验 `_update` 不 alloc；
   运行时的 `resource_signature` 已有，但还没和效果表联动做动态预算。
4. **工位状态机**：工具按创作态/验证态/封印态注入（TOOL_GROUPS 是原型）。
5. **预编译 IR + pipeline cache**（见 performance_and_runtime_budget.md P0a）。

## 五、设计原则（写进架构 DNA）

- **机制 > 提示词**：任何"AI 应该记得 X"的规则，都要问"能不能变成编译器/运行时检查"。
- **反馈 > 禁令**：错误信息必须带可执行 `next`，指向已有原语；单纯说"不行"是坏设计。
- **单一数据源**：能力发现、编译器、文档共用一份 `effect_of`，不许各写各的。
- **不误伤**：新约束上线必须有零回归证据（考试 235 检查点）。
- **可选模板延续**：效果系统是安全底线，不强迫任何玩法结构；小巧思照样能写。

## 六、与已有文档的关系

- `distribution_architecture.md`：双峰 / 胶囊 / 信任层 / 工位（产品形态）
- `performance_and_runtime_budget.md`：启动与每帧预算 / 持续运行资源（性能数字）
- `gene_protocol.md`：模板 = 基因（社区协议）
- **本文**：AI 主导的架构总纲——前三篇是"做什么"，这篇是"为什么这样才稳"
