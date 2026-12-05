# AGX 语言定位：从 GDScript 子集到超集

> 2026-12-04。用户方向："AGX 不想做成 GD 语言的子集，想做成超集，在它的基础上优化。"

## 一、为什么"子集"这个定位要翻

旧定位写在 `agx/AGX_LANG.md` 第 31 行："不是完整 GDScript：是封闭子集……这正是压幻觉的核心。"
这句话把三件不同的事混成了一个词，导致 AGX 看起来永远比 GDScript"少"：

| 维度 | AGX 相对 GDScript | 说明 |
|---|---|---|
| 语法层 | ≈ 持平 | `func`/`var`/`Vector3`/`for`/`match`/`const`/`try`/类型注解早已对齐 |
| 保证层 | **⊃ 超集** | 效果系统、预算类型、实体生命周期、行为证书——GDScript 完全没有 |
| 能力层 | 封闭子集 → **分层** | 本次翻转：core 默认 + extended 显式解锁 |

**关键判断**：用户说的"子集"，真正指向的是能力层；而 AGX 真正的护城河（保证层）本来就是超集，
只是被"子集"叙事盖住了。定位翻转 = 把保证层的超集地位显性化 + 把能力层从"封闭"改成"分层"。

## 二、三层重构（已实现）

1. **语法基底**：对齐 GDScript，AI 训练语料里 GDScript 极多，肌肉记忆零成本迁移。不变。
2. **保证层（超集，护城河）**：把"什么时候能分配资源 / 能分多少 / 何时回收"从提示词变成编译期契约
   （Rust 所有权思想）——效果系统（alloc 只能在 `_ready`）、预算类型（静态计数 + 硬上限）、
   生命周期（active 状态 + reset_scene 快照）。这是 GDScript 没有的，是 AGX 对 GDScript 的真正超越。
3. **能力层（本次翻转：封闭 → 分层）**：
   - `core`（默认）：最小能力面，压幻觉最强，旧语法零回归。
   - `extended`（scene 块写 `capability_tier extended` 显式开启）：更多表达力，按需承担幻觉风险。
   - 首批 extended 能力：`fract` / `fmod` / `step` / `smoothstep` / `pingpong`（纯计算、无状态、VM 零副作用）。
   - 机制：`tiers.rs` 与 `effects.rs` 同构——扫原始 AST，core 层用了 extended 函数就 `E_TIER` 拒绝，
     带行号和可执行修复建议（加声明 / 等价改写）。capabilities 暴露分层规则，AI 写之前就知道。

这和之前"屋子里的书按需翻""工位状态机按需发工具"是同一条线：
**分层能力就是工具书的分级发放——不是把书搬出屋子，是按工位发不同的书。**

## 三、安全底线不因超集改变（最关键）

用户前面亲手定下的语言式安全："把 AI 关进屋子，屋子里工具书齐全，但删文件 / 网络 / shell 这些动词根本不存在。"

**超集是表达力和保证的超集，不是破坏能力的超集。**
无论 core 还是 extended 层，AGX 都没有文件删除、shell 执行、任意网络动词。
分层不是围栏式沙箱回归，是同一间屋子里把书按安全等级分架——破坏动词依然不在书架上。

`tests` 里钉死了这点：capabilities 的**可执行方法清单**里不含 `shell`/`exec`/`remove`/`delete`。

## 四、暂缓与后续兑现（不是遗漏）

用户要"在 GDScript 基础上优化"，自然会想到 lambda、解构赋值、类继承等 GDScript 特性。
当时的判断写在这里，后来哪些兑现了也标清楚：

- **lambda / 真闭包（已兑现，v10.2 + v10.4）**：原判断是"VM 的 `Value = serde_json::Value`
  没有函数值类型，真闭包要伤筋动骨"。后来破局点是**不改 Value 类型**，
  把闭包编码成 JSON `{"__lambda": {name, depth, params, body, captured}}`：
  `eval_expr`/`eval_call` 纯函数签名不变，Runtime/step 零改动。
  v10.4 再补命名递归（24 层有界）+ 块体（局部绑定/if/return），详见
  `docs/native_syntax_migration.md` 第七节。
- **数组/字典解构（已兑现，v10.5）**：原判断是"要改四处 `Var`/`ForEach`，碰 VM 核心"。
  后来改成 parser 产出两个语法节点、`lower_destructuring` 在校验前降糖成普通
  `Var`/`ForEach` + 两个纯查询内建，expand/vm/codegen 零改动。详见
  `docs/native_syntax_migration.md` 第八节。
- **类继承 / signal 完整语义**：和封闭词汇表、效果系统的作用域模型冲突，属于
  "能力全放开"那条路线（用户已明确不选）。

## 五、验证

- engine-agx 122 单测全过（新增 4 条分层测试：core 拒绝 / extended 放行 / 嵌套捕获 / 安全底线）
- 端到端 agxc：core 用 extended 函数 → `E_TIER` 带行号；声明 extended → 放行且 scene JSON 记录层
- 考试门禁 20 题 235 检查点零误伤
- 旧游戏零回归（core 是默认层，全部既有语法不变）

## 六、后续

1. ~~lambda / 一等函数值~~（v10.2 已兑现，v10.4 补完有界递归 + 块体）
2. ~~解构赋值~~（v10.5 已兑现，降糖路线零侵入）
3. 更多 extended 能力按需挂入 `EXTENDED_FUNCS` 单一数据源
4. ~~胶囊加载时校验 dialect~~（已兑现：capsule.verify(player=...) 按 supported_dialects/supported_tiers 协商，不兼容拒收）
