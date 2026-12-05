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
| ③ 表达式自有 | lambda / 一等函数值 + 高阶函数（本次完成）；解构赋值 v10.5 已补完 | ✅ 已完成 |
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

### 后续补完（v10.4，本文第七节）

- ~~语句块 lambda~~：`func(x):` 后换行缩进 → 局部绑定 + if/return 块体，闭包 JSON 承载语句 AST
- ~~递归 lambda~~：命名 lambda 把自身（depth+1）在调用时注入局部表，24 层有界递归
- ~~解构赋值~~：`var a, b = arr` 已在 v10.5 用降糖路线兑现，见第八节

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

- ~~解构赋值~~ —— v10.5 已补完（第八节）；语句块/递归 lambda 已在 v10.4 补完（第七节）
- ~~胶囊加载时校验 dialect~~ —— 已兑现：`capsule.verify(player={...})` 按
  `supported_dialects` / `supported_tiers` 协商，不兼容拒收（见 `docs/capsule_and_lineage.md`）
- 当前无明确待办；新能力按需挂入 `EXTENDED_FUNCS` 单一数据源

### 验证

- engine-agx 133 单测（新增 4 条方言测试：禁止 hack / 默认 extended / 显式收窄 core / compatible 零回归）
- 端到端 agxc：native+裸赋值 → E_DIALECT 行号 3；native+contract+lambda → 通过且记录方言；
  compatible 旧游戏 → 零回归
- 考试 235 检查点、渲染基线、文档代码块自检、dev_loop 全绿

## 七、v10.4 补完：有界递归 + 语句块 lambda（迁移后第一轮能力）

四步迁移收官后，lambda 仍是"单次表达式闭包"——能传参、能捕获，但写不了算法。
本轮把缺的两块补上，同时不破坏第③步定下的零侵入原则。

### 设计取舍

- **不改 `Value` 类型**：闭包仍是 JSON `{"__lambda": {name, depth, params, body, captured}}`。
  块体也序列化进 `body`（`LambdaBody::Expr | Block(Vec<Stmt>)`），`step`/Runtime 字段仍零改动。
- **自引用不在定义时捕获**：命名 lambda 的名字在 `make_lambda` 里排除，调用时把自身
  （`depth + 1`）注入临时 vars。这样 `func fact(n): ... fact(n-1)` 可以写，又不会让捕获快照成环。
- **递归做深度不做时间**：深度计数写在闭包里，24 层到顶带行号拒绝。
  这是运行时契约，不是给 AI 的提示词——长驻进程不能被一次无限展开卡死。
  24 是实测值：debug 栈下 128 层会先栈溢出，24 层既安全又够小游戏算法用。
- **块体是纯计算**：parser 只放行 `var/const`、局部赋值、`if/else`、`return`、`assert`、纯调用；
  场景属性/容器写入、循环、持久状态当场 `parse` 拒绝。效果系统复用语句扫描器，
  块体里的 `add_entity` 照旧 `E_EFFECT`——递归和块体不是解锁模式。

### 端到端结果

```
persist fact = func fact(n):
    if n <= 1:
        return 1
    return n * fact(n - 1)
persist result = apply(fact, 5)   # 120
```

- 命名递归 `fact(5)=120`；块体局部绑定 + if 分支 `f(3)=7 / f(8)=16` 真跑通
- `apply(fact, 40)` 在 24 层处 `E_VM` 拒绝，带"改成循环/尾递归"的可执行建议
- 块体写 `camera.distance = x` → `parse` 拒绝；块体 `add_entity` → `E_EFFECT`
- `agx_capabilities().lambda` 暴露语法、递归上限、块体规则，AI 写之前就知道边界

### 验证

- engine-agx 139 单测（新增 6 条：递归/块体/上限/写场景拒绝/alloc 拒绝/能力清单）
- 考试 235 检查点、渲染基线零回归；dev_loop 精准自检全绿

## 八、v10.5 补完：解构赋值（迁移后第二轮能力）

第四节把解构列为"碰 VM 核心、风险高于收益"的暂缓项。这次找到不碰核心的降糖路径，
把最后一处"规划中"的常用语法也兑现了。

### 关键判断：parser 产出语法节点，desugar 提前降糖

- parser 只新增两个节点：`Destructure(Vec<String>, Expr)` 和
  `ForEachDestructure(Vec<String>, Expr, Vec<Stmt>)`。
- `parser::lower_destructuring` 在 `compile_source` 里紧跟 parse 调用，
  在 effects / tiers / expand **之前**把节点换成普通 `Var` / `ForEach`。
  `vm::prepare` 取 raw AST 时也调用同一函数。
- 下游 codegen / expand / `Runtime::step` 完全不认识解构语法，零侵入、零回归。

### 降糖规则

```
var a, b = expr
  → var __ds_0 = expr
    var a = __ds_get(__ds_0, 0, "a")
    var b = __ds_get(__ds_0, 1, "b")

for k, v in pairs
  → var __ds_src_0 = pairs
    for __ds_item_0 in __ds_src_0:
        var k = __ds_pair(__ds_item_0, __ds_src_0, 0, "k")
        var v = __ds_pair(__ds_item_0, __ds_src_0, 1, "v")
        ...原 body
```

- `__ds_get` / `__ds_pair` 是 VM 里的两个纯查询内建：数组按下标、字典按变量名/键取。
  `for` 遇到字典时第 0 个变量拿 key，第 1 个拿 value。
- 右侧只求值一次：存临时变量后再取，不会因变量个数重复执行副作用表达式。
- 越界/缺键带变量名和行号；类型注解混用、`persist` 解构、`range` 解构当场 `parse` 拒绝。

### 端到端结果

- `var a, b = [10,20]` → 10/20；`var x, y = {"x":3,"y":4}` → 3/4
- `for k, v in [[1,10],[2,20]]` → ks=[1,2], vs=[10,20]
- `for k, v in dict` → 两个 key、两个 value（sum=300）
- 降糖结构实测：3 条普通语句，右侧 Call 只出现一次
- `agx_capabilities().destructuring` 暴露语法、规则和限制

### 验证

- engine-agx 145 单测（新增 6 条：数组/字典/for 对/for 字典/一次求值/拒绝与越界）
- 考试 235 检查点、文档代码块全绿；dev_loop 精准自检全绿
