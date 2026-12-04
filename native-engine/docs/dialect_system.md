# AGX 方言系统：让 GDScript 兼容层变可选

> 2026-12-04。语法迁移第④步（最后一步）。用户："语法基底也可以改，一步一步换成自己的实现。"

## 一、这一步解决什么

前面三步把 AGX 独有的东西做成了语法：
- ① 保证层显性化（效果/预算/生命周期/能力分层）
- ② `contract:` 契约一等块
- ③ lambda 一等函数值 + 高阶函数

但这些能力一直**寄生在 GDScript 语法基底上**——默认还是 `func _ready()` / `var x =` 那套，
AGX 自有语法只是"加在旁边的扩展"。第④步要回答用户那句话的后半段："换成自己的实现"。

**关键判断：不是重写 parser 把 `func`/`var` 全换掉。**
理由：GDScript 语法是 AI 训练语料里的肌肉记忆，换掉会直接推高幻觉——那是自毁优势。
真正该做的是让 **AGX 有自己的身份边界**：能声明"我写的是纯 AGX"，
编译器据此给出比兼容模式更强的保证。GDScript 写法从"默认底座"退为"可选兼容层"。

## 二、方言定义

顶层声明（AGX 自有语法，GDScript 里没有）：

```
dialect agx-native

scene "game":
    quality draft
contract:
    budget entities 32
func _ready():
    add_entity("player", "cube", Vector3(0, 1, 0))
```

| 方言 | 默认 | 契约写法 | 能力层 | scene JSON |
|---|---|---|---|---|
| `compatible` | ✅ 默认 | scene 裸赋值 + contract 都可 | core（需显式声明 extended） | 不记录 dialect |
| `agx-native` | 需声明 | **强制 contract 块**（scene 裸赋值 → E_DIALECT） | **默认 extended** | 记录 `dialect: "agx-native"` |

## 三、为什么这样设计

1. **native 强制 contract 块**：既然声明了"纯 AGX"，就不该再用 GDScript 基底上的字符串 hack
   （`budget_entities 64`）。编译器拒绝旧写法、给可执行修复建议——这让"自有语法成为主体"
   成为可验证的事实，不是文档承诺。
2. **native 默认 extended**：AGX 原生模式面向的是"要用 AGX 全部表达力"的场景，
   lambda / 高阶函数 / 扩展数学函数默认可用，不必每次写 `tier extended`。
   （core 层仍可用——写 `tier core` 显式收窄。）
3. **compatible 零回归**：不声明就是兼容模式，20 题考试、所有旧游戏、胶囊样例全部照常编译。
   迁移不是推翻——这是全程铁律。
4. **scene JSON 记录 dialect**：胶囊/血缘/玩家端能据此知道游戏用的哪套方言，
   和 capability_tier 一样成为可验证元数据。

## 四、安全底线

方言切换只改变**契约写法**和**能力层默认值**，不改变安全边界：
- 两种方言下都没有删文件 / shell / 任意网络动词
- native 模式下效果系统照样禁止 `_update` 里 alloc、禁止 lambda body 里 alloc
- 方言不是"解锁模式"，是"表达力与约束的预设组合"

## 五、验证

- native 模式：scene 裸赋值 → E_DIALECT；contract 块通过；默认 extended 可用 lambda
- compatible 模式：旧写法零回归；core 默认仍拒绝 extended 函数
- scene JSON 记录/不记录 dialect 正确
- 考试 235 检查点、渲染基线零回归、文档代码块自检、dev_loop 全绿
