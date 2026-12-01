# 幻觉注入测试（实测）

> 目的：验证 `.agx` 的**封闭词汇表 + 未绑定标识符拦截**是否真能压住 AI 常见幻觉。
> 方法：写 3 个故意注入错误的 `.agx`，逐个实际运行
> `./target/release/agxc <file> -o /tmp/hallucination_out.json`，记录 stdout 的完整 JSON、退出码、是否写出 scene。
> 结果：3/3 全部拦截，`ok=false`、退出码 1、**未写出任何 scene 文件**（不会出现"编译成功但场景是错的"）。

---

## 测试 1 · 属性名写错（`fog.densit`）

- **样本**：`cases/hallucination/h1_wrong_property.agx`
- **注入方式**：把合法属性 `fog.density` 写成 `fog.densit`（漏一个字母），这是 AI 生成代码时最常见的笔误之一。
- **实际编译器输出**（原文）：

```json
{"code":"E_UNKNOWN_PROP","error":"fog 没有属性 'densit'","line":10,"next":"你是不是想写 'fog.density'？","ok":false,"stage":"semantic"}
```

- **是否拦截**：✅ 拦截（`stage=semantic`, `code=E_UNKNOWN_PROP`, 行号 10 真实指向 `fog.densit` 那一行）。
- **next 建议质量**：**优**。不是泛泛的"检查拼写"，而是用编辑距离从封闭属性表里精确给出唯一正确属性 `fog.density`；AI 可直接按建议自修复重试。

## 测试 2 · if 条件里用拼错的变量（`if modd == night`）

- **样本**：`cases/hallucination/h2_unbound_condition.agx`
- **注入方式**：把 `mood` 拼成 `modd`。这是**最危险的一类幻觉**：若把未绑定标识符静默当 false，编译器会选 else 分支并返回 `ok=true`，AI 拿到一个"成功但错误"的场景。
- **实际编译器输出**（原文）：

```json
{"error":"条件里有未定义的标识符: modd","line":8,"next":"用 scene 头定义的常量（如 mood）、带引号字面量（如 'night'）或已定义变量","ok":false,"stage":"expand"}
```

- **是否拦截**：✅ 拦截（`stage=expand`，在编译期展开阶段就拦下，行号 8 指向 `if` 行）。
- **next 建议质量**：**良**。点名了错误标识符 `modd`，并给出三种合法修复路径（scene 头常量 `mood` / 带引号字面量 `'night'` / 已定义变量）。美中不足是没有直接说"你是不是想写 mood？"，但信息足够 AI 自修复。

## 测试 3 · 引用未定义实体（`camera.target = ghost`）

- **样本**：`cases/hallucination/h3_undefined_entity.agx`
- **注入方式**：把没有通过 `var ... = add_model(...)` 定义的 `ghost` 写进属性赋值。
- **实际编译器输出**（原文）：

```json
{"code":"E_REF","error":"引用了未定义实体 'ghost'","line":9,"next":"先用 var x = add_model(...) 定义实体","ok":false,"stage":"semantic"}
```

- **是否拦截**：✅ 拦截（`stage=semantic`, `code=E_REF`，行号 9 精确指向赋值行）。
- **next 建议质量**：**优**。给出可执行的修复样例 `var x = add_model(...)`，AI 能直接照着改。

---

## 汇总

| # | 幻觉类型 | 拦截 | stage / code | 行号 | next 建议质量 |
|---|---|---|---|---|---|
| 1 | 属性名写错 `fog.densit` | ✅ | semantic / E_UNKNOWN_PROP | 10（准确） | 优：精确建议 `fog.density` |
| 2 | 条件变量拼错 `modd` | ✅ | expand / 未绑定标识符 | 8（准确） | 良：点名错误 + 三种修复路径 |
| 3 | 未定义实体 `ghost` | ✅ | semantic / E_REF | 9（准确） | 优：给出 `var x = add_model(...)` 范例 |

- 三个样本退出码均为 **1**（失败），且 `-o` 指定的 scene 文件**均未生成**，杜绝了"带着错误静默出图"。
- 结论：封闭词汇表对**属性名、方法名、实体引用、条件变量**这四类高频幻觉是有效的；错误定位到真实源码行且不恒为 0，`next` 建议具备可操作性。

---

## 补充发现（非注入测试，实测顺带记录）

这些是题库编写过程中实际踩到的语言边界，不属于 3 个注入样本，但同样值得记录：

1. **数组写了也会解析，但用不了**：`fog.color = [1, 2, 3]` 解析成 `__array` 调用，语义阶段报
   `E_EXPR: 这个表达式还不能用于属性赋值`（next: `用数字/字符串/Vector3/已定义实体名`）。
   即：数组是"语法上认识、语义上不可用"，不能当作 L2 的数据结构。
2. **一元 `not` 不能直接套比较式**：`if not 1 > 2:` 报 `expand: 条件求不出真假`；
   必须写成 `if not (1 > 2):` 才通过（实测 `ok=true`）。原因是 `not` 在 `atom()` 里只作用于紧跟的原子。
   这是解析/求值优先级坑，不是幻觉拦截，但 AI 很容易踩。
3. **`add_model` 不能指定位置**：实体位置恒为 `[0,0,0]`，只有 `add_particles` / `add_light` 接受 `Vector3` 位置。
   因此 L2 的几何布局主要靠粒子发射器与点光源承载，模型只能靠 `target_height` 参与取景。
