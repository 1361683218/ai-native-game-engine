# AGX 原生语法迁移：从 GDScript 基底到自有语言

> 2026-12-04。用户方向："语法基底也可以改，但要一步一步换成自己的实现。
> GD 的 API 不能完整实现 AGX 的设想，这里需要更加完善的语言。"

## 一、为什么语法基底要换

上一轮定位翻转发现：AGX 的保证层（效果/预算/生命周期/能力分层/可验证契约）是 GDScript 没有的超集。
但查证代码发现一个刺眼的事实——**这些 AGX 独有的设想，在语法层全是 hack**：

- `budget_entities 64` / `capability_tier extended` / `subject eiffel-tower` / `mood night`
  都是塞进 `scene` 块的"裸赋值"——GDScript 里根本没有这种语法，是我们硬塞的。
- 效果系统（alloc 只能在 `_ready`）、生命周期（kill/reset）靠**单独扫描 AST**实现，
  语法层没有它们的位置，AI 只能靠 `capabilities()` 文档"记住"规则。

这就是用户说的"GD 的 API 不能完整实现 AGX 的设想"：**不是语法长得像不像，而是语言能不能原生表达保证层契约。**
一门更完善的语言，必须让这些契约成为一等公民，而不是寄人篱下的字符串 hack。

## 二、迁移铁律：一步一步，双轨兼容

一次性推翻会毁掉所有已有游戏 + 20 题考试 + 胶囊样例。所以迁移分四步，每步守同一条铁律：

**新语法优先 · 旧写法继续编译 · 考试与旧游戏零回归。迁移不是推翻。**

| 步骤 | 内容 | 状态 |
|---|---|---|
| ① 契约显性化 | 保证层从隐藏变成显式：效果系统、预算、生命周期、capability_tier 分层 | ✅ 已完成 |
| ② 契约一等语法 | `contract:` 顶层块，把 budget/tier/effects 从 scene 字符串 hack 升级为原生声明 | 🔧 本次 |
| ③ 表达式自有 | lambda / 一等函数值 + 高阶函数（本次完成）；解构赋值仍规划 | 🔧 本次 |
| ④ 完整 AGX | `dialect agx-native` 方言，GDScript 兼容层变可选（本次完成） | ✅ 已完成 |

## 三、第②步设计：contract 块

### 新语法（AGX 原生，GDScript 里不存在）

```
scene "game":
    quality draft

contract:
    tier extended
    budget entities 64
    budget particles 512

func _ready():
    add_entity("player", "cube", Vector3(0, 1, 0))
```

### 设计要点

1. **一等顶层块**：`contract:` 和 `scene:` / `func` 平级，是 AGX 自己的声明结构，
   不再伪装成 scene 块里的属性赋值。语义清晰：这是"契约"，不是"场景属性"。
2. **与旧写法等价、可共存**：
   - 旧写法 `scene { budget_entities 64 / capability_tier extended }` 继续编译。
   - 新写法 `contract { budget entities 64 / tier extended }` 生成**完全相同**的 scene JSON。
   - 两者并存时**新写法优先**（contract 声明覆盖 scene 裸赋值），并给 warning 提示统一写法。
3. **零侵入实现**：parser 把 contract 块内的子声明**归一化成和 scene 裸赋值相同的 `Assign` 节点**
   （`contract.tier` → `capability_tier`，`contract.budget entities` → `budget_entities`）。
   codegen / tiers 只需多认一个入口，执行路径不变。
4. **为第③步铺路**：contract 块是 AGX 自有语法的第一个"非 GDScript 结构"，
   证明编译器能承载 AGX 原生声明——后续 `effect` / `resource` / `invariant` 块都往这里加。

### 安全底线不变

contract 块只能声明**契约**（预算/分层/效果规则），不能声明破坏能力。
任何写法下都没有删文件 / shell / 任意网络动词。

## 四、验证

- 新写法与旧写法编译出的 scene JSON 等价
- 新写法优先（冲突时 contract 覆盖 scene，带 warning）
- 旧写法零回归（考试 20 题、旧游戏、胶囊样例）
- 文档代码块自检、dev_loop、考试门禁全绿

## 五、第③步实现：一等函数值 lambda + 高阶函数（v10.2，已完成）

### 关键架构判断

上一轮暂缓 lambda 的理由是"用户函数编译期内联、VM 无函数值类型"。这次真正的破局点：
**不改 `Value` 类型（保持 `serde_json::Value`），把闭包编码成 JSON 结构**：

```
{"__lambda": {"params": ["x"], "body": <Expr 序列化>, "captured": {"base": 10}}}
```

带来的好处：
- `eval_expr` / `eval_call` 的**纯函数签名不变**（不需要把整个 `&mut Runtime` 传进去）
- `step` / Runtime 字段零改动
- 闭包值可以存进数组、字典、persist 变量——真正的一等公民

### 落地清单

- `Expr::Lambda(Vec<String>, Box<Expr>)`：表达式体（非语句块）是关键——让 VM 纯函数层就能求值
- Expr 加 serde derive（只在 engine-agx 加 serde 依赖，不引入新 crate）
- `make_lambda`：捕获 body 引用的自由变量（定义时快照，排除参数绑定）
- `call_lambda`：captured + 参数进临时 vars，递归求值表达式体，不污染全局
- 高阶函数 `apply` / `map` / `filter` / `reduce`，含容器方法形式 `arr.map(f)`
- 直接调用 lambda 变量 `f(3)`（遮蔽同名内置函数）
- 分层：lambda + 高阶函数归 extended，`tiers::check` 编译期拒绝 core 层使用
- 安全：效果系统递归扫描 lambda body，禁止其中 alloc
  （`map(arr, func(x): add_entity(...))` 一帧分配 N 个实体 = 单调增长）

### 仍规划（未做）

- 解构赋值 `var a, b = arr`：要改 parser/expand/vm/codegen 四处 Var/ForEach，碰 VM 核心
- 真正的语句块 lambda（多语句、可变捕获）：需要 VM 支持闭包内的变量写入，架构升级
- 递归 lambda：表达式体 lambda 无法引用自己（名字不在 captured 里），天然不支持，属刻意设计

### 验证

- engine-agx 129 单测（新增 4 条：高阶函数全跑通 / 闭包捕获 / core 拒绝 / effect 拦 alloc）
- 端到端 `agxc --vm`：map → [2,4,6,8]，reduce → 10
- 考试 235 检查点、渲染基线零回归、文档代码块自检全绿

## 六、第④步：方言系统（v10.3，已完成——迁移收官）

### 为什么不重写 parser

四步走完的标志不是"把 func/var 全换成自创关键字"——那会推高幻觉（GDScript 是 AI 的肌肉记忆），
是自毁优势。真正的标志是**AGX 有自己的身份边界**：能声明"我写的是纯 AGX"，
编译器据此给比兼容模式更强的保证。GDScript 从"默认底座"退为"可选兼容层"。

### 落地（详见 docs/dialect_system.md）

- `dialect agx-native` / `dialect compatible` 顶层声明（StmtKind::Dialect）
- native：**强制 contract 块**（scene 契约裸赋值 → E_DIALECT 带行号）、**默认 extended 层**、
  scene JSON 记录 dialect + 有效 capability_tier；外观元数据（quality/mood 等）两种方言都可用
- compatible（默认）：旧写法全部照常，零回归
- 编译顺序要点：native 纯净性检查必须在 contract 归一化**之前**（归一化会把 contract 子声明
  合并进 scene，之后无法区分来源）
- 安全底线两种方言相同：native 不是解锁模式

### 最终状态

四步迁移全部完成：①契约显性化 → ②contract 一等语法 → ③lambda 一等函数值 → ④方言系统。
AGX 现在是：GDScript 语法作为可选基底之一，保证层（效果/预算/生命周期/证书）是超集，
自有语法（contract/lambda/dialect）是一等公民，安全底线始终不变。

### 仍规划（不属于迁移四步）

- 解构赋值、语句块 lambda、递归 lambda —— 见第五节
- 胶囊加载时校验 dialect（胶囊已记录 capability_tier 血缘，下一步可接 dialect 协商）

### 验证

- engine-agx 133 单测（新增 4 条方言测试：禁止 hack / 默认 extended / 显式收窄 core / compatible 零回归）
- 端到端 agxc：native+裸赋值 → E_DIALECT 行号 3；native+contract+lambda → 通过且记录方言；
  compatible 旧游戏 → 零回归
- 考试 235 检查点、渲染基线、文档代码块自检、dev_loop 全绿
