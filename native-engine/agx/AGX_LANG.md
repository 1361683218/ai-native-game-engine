# AGX 语言规范 v3.4

> v0.4（2026-11-30）：新增「无缝大世界」考题所需能力——运行时可变容器、球面/LOD 数学、
> 运行时向量与字符串、虚拟流送账本 `stream_*`。全部保持封闭词汇表 + 旧语法零回归。
> v0.5：用户函数进入 `_update`（纯表达式函数）。
> v0.6：break/continue、复合赋值、容器方法、range(a,b,step)——解锁 LRU/搜索类算法题。
> v0.7：短路求值、三元表达式、`in`、字符串/数组/字典查询方法——补齐表达式层缺口。
> v0.8：对齐 GDScript 核心语法——for-in 遍历、match、const、assert、print。
> v0.9：运算符补齐（幂/位运算/切片式方法）、默认参数、when 守卫、类型注解容忍、UE 事件驱动（signal/emit/定时器）、容器方法大补全。
> v1.0：真正的类型系统（注解生效并校验）+ 错误恢复（try/except）——补上最后两块核心架构。
> v1.2：运行时自由相机（VM 逐帧写 camera.position/look_at）+ add_model scale 真缩放——让考试答案直接出穿越视频。
> v1.3：运行时赋值也严格校验属性名/轴名（压幻觉补洞）+ 文档代码块门禁升级。
> v1.4：`yield_wait(sec)` 协程——挂起函数体，到期从下一句继续；一次性脚本跑完不再重跑。
> v2.3：`add_component()` 挂组件 + `post.pass_order` 编排后处理链——AI 写 .agx 就能用，不必跳出语言调 MCP 工具。
> v5.5：`add_entity(..., pattern="checker"|"stripe"|"noise", pattern_scale=2)` 程序化材质图案——不用外部贴图资产。
> v1.4~v1.9：视觉评分 / 像素指纹 / 防作弊隐藏帧 / 阈值泛化 / mood 真生效 / 方法签名可发现性。
> v3.0：考场统一入口（`tools/exam_cli.py`）——题单与评分器同源，考生不会再漏看题目。
> v3.1：压轴题（布料模拟 / SDF 步进）逼出的真语言补洞——**数组变量的分量读写**
> `v[i].x` / `v.y` 现在能正确解析（原来只会当实体索引，报"找不到实体 v0"）。
> 一元负号早期只能在数字层解析，Vector3 参数里要写 `0 - x`；现已支持直接写 `-x`。
> 向量除法早期不支持，要写 `d * (1/l)`；v3.2 起 `/` 做逐元素除（向量/标量、向量/向量、
> 标量/向量均可），除零带行号明确拒绝。旧绕路写法仍能用，不必改历史答案。
> 下方所有带版本标记的小节都是当前有效能力，标题版本号只是整体迭代计数。

`.agx` 是 **AGI 引擎脚本**（AGI Game eXpression）——给 AI 写、由 Rust 编译器编译成 scene JSON 的代码格式。

**它和 `.agix` 的分工**：
- `.agix` = **数据**（声明式意图：我要什么场景）→ 编译器展开
- `.agx` = **代码**（过程式逻辑：第几秒做什么、实体怎么摆）→ 编译器执行成场景

**为什么是 GDScript 语法**：AI 训练语料里 GDScript 极多，写 `func _ready():` / `Vector3(...)` / `# 注释` 是肌肉记忆，幻觉天然少。但**我们不跑 Godot**——自己写 Rust 编译器，把熟悉语法翻译成自己的引擎场景。借 AI 的手感，接自己的引擎。

**AGX 是 GDScript 的超集，不是子集**（v10.0 定位翻转分三层看）：
- **语法基底**：`func`/`var`/`Vector3`/`for`/`match`/`try`/类型注解全部对齐 GDScript——熟悉的手感零成本迁移。
- **保证层是真正的超集**：效果系统、预算类型、实体生命周期、行为证书——GDScript 没有，AGX 把"什么时候能分配、能分多少、何时回收"变成编译期契约（Rust 所有权思想），这是 AGX 独有的护城河。
- **能力层分级发放**（core / extended）：不是"封闭到只剩几个方法"，而是按风险分层——默认 core 最小面压幻觉最强；需要更多表达力时，在 scene 块显式写 `capability_tier extended` 开启扩展层。详见下方「能力层分层」节。

**安全底线不因超集改变**：无论哪一层，AGX 都没有删文件 / shell / 任意网络这类破坏动词——语言式安全的根基原样保留。"超集"是表达力和保证的超集，不是破坏能力的超集。

**方言（v10.3）**：GDScript 兼容层现在是**可选**的。顶层写 `dialect agx-native` 声明纯 AGX——
强制用 `contract:` 块、默认 extended 能力层；不声明则是 `compatible` 模式（旧写法全部照常）。
详见下方「方言」节与 `docs/dialect_system.md`。

---

## 1. 一个完整例子

```gdscript
# 夜景铁塔 · 单镜头
scene "night-tower":
    subject eiffel-tower
    mood night
    quality draft

func _ready():
    var tower = add_model("tower", "eiffel-tower", target_height=33)
    frame_subject(tower)

    camera.distance = 9.0
    camera.height = 4.0
    camera.target_y = 16.5

    sky.procedural = true
    sky.time_of_day = 22.0
    fog.density = 0.012

    at 0.0:
        call "scripts/reveal.py"::on_start
    at 3.0:
        sky.time_of_day = 8.0
```

编译输出：`scenes/night-tower.json` + 时间轴脚本绑定（交给 Python 运行时）。

---

## 2. 语法元素（GDScript 子集）

| 元素 | 写法 | 说明 |
|---|---|---|
| 注释 | `# ...` | 忽略 |
| 场景头 | `scene "name":` + 缩进块 | 顶层元数据 |
| 函数 | `func _ready():` + 缩进块 | 目前只执行 `_ready`；其余函数保留待VM |
| 变量 | `var x = expr` | 局部符号 |
| 赋值 | `obj.prop = expr` | 属性写入 |
| 缩进 | 4 空格 | 块结构，和 GDScript 一致 |
| 条件 | `if cond:` / `elif cond:` / `else:` | 编译期求值，只展开成立的分支；`elif` 可连写（v0.2 新增） |
| 运行时实体索引 | `enemy[i].position.y = ...` / `var x = enemy[i].position.x` | `_update` 里用变量索引读写实体（v0.3 新增）；与数组下标 `spots[i]` 靠 `]` 后是否跟 `.` 区分 |
| 循环 | `for i in range(n):` | 编译期展开 n 次，`i` 可在表达式里用 |

**字面量**：数字 `33` / `0.012`、字符串 `"night"`、布尔 `true/false`、向量 `Vector3(0, 1, 2)`、数组 `[1, 2]`、字典 `{"plain": 1, "hill": 3}`。

**表达式**：字面量、变量引用、向量、算术 `+ - * / %`、比较 `> < >= <= == !=`、逻辑 `and or not`、下标 `a[i]` / `d["k"]`、数学函数（见下）。

**数学函数全集**：
- 基础：`sin/cos/tan/sqrt/abs/floor/ceil/round/rad/deg/min/max/pow/pi`
- v0.4 球面/LOD：`atan2(y,x)`、`asin`、`acos`、`log2`、`log10`、`ln`、`exp`、`clamp(x,lo,hi)`、`lerp(a,b,t)`、`sign`、`hypot(x,y)`
- v0.4 精度：`f32(x)` 把数量化到 float32 再返回——用来证明「大世界坐标必须做原点重定位」（大坐标误差明显，局部小坐标误差≈0）
- v0.4 字符串：`str(x)`（数字/字符串/布尔→字符串）；`"a" + "b"` / `"chunk_" + str(i)` 运行时拼接
- v0.4 向量/容器：`length(v)`、`distance(a,b)`、`normalize(v)`、`dot(a,b)`、`cross(a,b)`；`len(x)`、`has(d,k)`、`keys(d)`；`Vector3` 支持 `+ - *`（向量±向量、向量×标量）

**注意**：`atan2(y,x)` 参数顺序和 GDScript 一致。用户函数见下方"用户函数"条。

**数组/字典的两种语义**：
- **编译期**（`_ready`）：`var costs = {"plain": 1, "hill": 3}` 是常量表，`costs["hill"]` 折叠成 3，用于静态摆位。
- **运行时**（`_update`）：`persist cache = {}` 后 `cache["tile_3"] = 2` / `cache[k] = v` 可写；数组用 `var slots = [0,0,0]` 预分配后 `slots[i] = v`（**越界明确报错**，不会静默扩展）。这是 chunk 缓存、LOD 表、LRU 的基础（v0.4 新增）。

**控制流是编译期展开的**——这是和 Python 的本质区别：AI 写 `for i in range(6): add_light(...)`，编译出来就是 6 条确定的灯配置，没有运行时分支、没有状态不确定性。场景永远是确定的数据。例：

```gdscript
for i in range(6):
    camera.distance = 2 * i + 4   # 展开成 4/6/8/10/12/14
if 22 >= 18:
    fog.density = 0.008           # 只保留成立分支
```

循环上限 512（防止 AI 写 `range(100000)` 炸编译器）；常量算术在编译期折叠。

---

## 3. 封闭词汇表（压幻觉的关键）

AI 只能写引擎认识的东西。写错当场报错并给修正建议——不猜、不静默忽略。

### 场景头属性（`scene` 块内）

| 属性 | 类型 | 合法值 |
|---|---|---|
| `subject` | ident | 已注册模型名（先 `search` 查）。**注意：v3.4 澄清——`subject` 只是写进 scene JSON 的元数据，渲染器不读它、不驱动取景**。要取景必须写 `height N` + 在 `_ready` 调 `frame_subject(...)`。早期题库里 `subject eiffel-tower` 是模板残留，对画面毫无作用 |
| `mood` | ident | `night/day/sunset/studio`；v1.8 起**真生效**——编译期翻译成 `sky.procedural` + `sky.time_of_day` + `light.color`（sunset=18.5h 暖橙、night=22h 冷蓝、day=12h、studio=12h 无程序天空）。之后 `sky.time_of_day = ...` 赋值可覆盖 |
| `shot` | ident | `hero/closeup/establish/orbit/steady` |
| `quality` | ident | `draft/final` |
| `height` | number | 主体目标高度；`add_entity` 取景时必须写（见下方示例） |
| `budget_entities` | number | `1..96`，声明实体预算。编译器静态数 `add_entity`/`add_model` 数量（`for` 按展开后数量计），超出当场拒绝。不声明则用引擎硬上限 96 兜底 |
| `budget_particles` | number | `1..4096`，声明粒子预算，超出编译期拒绝 |
| `capability_tier` | ident | `core`（默认）/ `extended`。声明扩展能力层，见下方「能力层分层」 |

**资源预算是编译期契约，不是建议**：写在 `scene` 块里，无等号（`budget_entities 64`）。
`for i in range(50)` 循环里 add_entity 会展开成 50 个实体来计数——别以为写一条语句就只算一个。
超预算时报错带行号和修复建议（减数量 / 调高预算但不超硬上限 / 用实体池复用）。
查 `agx_capabilities().budget` 可拿到硬上限和语法。

### 能力层分层（core / extended）

AGX 是 GDScript 的超集：语法基底对齐 GDScript，保证层（效果/预算/生命周期）是 GDScript 没有的超集。
**能力层按风险分级发放**——默认 `core` 是最小能力面、压幻觉最强；需要更多表达力时显式开 `extended`：

```gdscript
scene "tier-demo":
    capability_tier extended

func _update(dt):
    var eased = smoothstep(0, 10, dt * 60)
    var loop = pingpong(dt * 5, 3)
```

- **core（默认）**：本文档列出的全部基础能力，旧游戏零回归。
- **extended（显式声明）**：额外解锁 `fract(x)` / `fmod(x,y)` / `step(edge,x)` / `smoothstep(a,b,x)` / `pingpong(x,len)` 等 GDScript/着色器常见但 GDScript 无内建的纯计算函数。这些都是纯计算、无状态、VM 零副作用。
- **core 层用了 extended 函数**：编译期 `E_TIER` 拒绝（带行号 + 修复建议：加声明，或改写为 core 等价写法如 `fract(x)` → `x - floor(x)`）。
- **安全底线**：任何层都没有删文件 / shell / 任意网络动词——超集是表达力和保证的超集，不是破坏能力的超集。
- 查 `agx_capabilities().capability_tiers` 可拿到分层规则和 extended 函数清单。

### 契约一等语法：`contract:` 块（AGX 原生，GDScript 没有）

上面的预算/分层也能写在 scene 块里（`budget_entities 64` / `capability_tier extended`）——那是旧写法，
是为了兼容已有游戏保留的。**推荐用 AGX 自己的 `contract:` 顶层块**——这些保证层契约终于有了一等公民地位，
不再往 scene 块里塞字符串 hack：

```gdscript
scene "native":
    quality draft

contract:
    tier extended
    budget entities 32
    budget particles 512

func _ready():
    add_entity("player", "cube", Vector3(0, 1, 0))

func _update(dt):
    var x = smoothstep(0, 1, dt * 60)
```

`contract:` 子声明：
- `tier core|extended` —— 等价于 scene 块 `capability_tier`
- `budget entities N` / `budget particles N` —— 等价于 scene 块 `budget_entities` / `budget_particles`
- `effects steady_no_alloc` —— 效果规则声明（预留，当前由效果系统自动检查）

**规则**：
- 新旧写法等价、可共存；两者声明同一项时 **`contract:` 优先**（覆盖 scene 块旧写法），并给 warning 建议统一。
- `contract:` 只能声明契约，不能声明破坏能力——安全底线不变。
- 这是 AGX 自有语法的第一步：语法基底正从 GDScript 逐步迁移到 AGX 自己（见 `docs/native_syntax_migration.md`）。

### 方言：`dialect` 声明（v10.3，GDScript 兼容层变可选）

顶层写 `dialect` 声明这门游戏用的是哪套方言：

```gdscript
dialect agx-native

scene "native-game":
    quality draft

contract:
    budget entities 16

func _ready():
    add_entity("player", "cube", Vector3(0, 1, 0))

func _update(dt):
    persist arr = [1, 2, 3]
    persist doubled = map(arr, func(x): x * 2)
```

- **`compatible`（默认，不写就是它）**：GDScript 兼容模式。scene 裸赋值和 `contract:` 都能用，
  能力层默认 core。旧游戏、考试、胶囊样例全部照常——零回归。
- **`agx-native`**：纯 AGX 模式。三条规则：
  1. 契约必须写在 `contract:` 块——scene 块的 `budget_entities` / `budget_particles` /
     `capability_tier` 裸赋值会 `E_DIALECT` 拒绝（带行号 + 改成 contract 的修复建议）。
     场景外观元数据 `quality` / `mood` / `subject` 等不是契约，两种方言都可用。
  2. 默认 extended 能力层——lambda / 高阶函数 / 扩展数学函数直接可用，不必写 `tier extended`；
     想收窄就写 `contract: tier core`。
  3. scene JSON 记录 `dialect: "agx-native"` 和有效 `capability_tier`，供胶囊/血缘/玩家端读取。
- **安全底线两种方言相同**：native 不是"解锁模式"，只是表达力与约束的预设组合——
  同样没有破坏动词，效果系统同样禁止 `_update` 和 lambda body 里的 alloc。
- 查 `agx_capabilities().dialects` 可拿到两种模式的规则和禁止清单。

### 一等函数值 lambda + 高阶函数（v10.2，extended 层）

AGX 有真正的一等函数值——lambda 能当值传递、存变量、传给高阶函数。这是 GDScript 子集做不到、
AGX 独有的表达力（迁移第③步）：

```gdscript
scene "lambda-demo":
    quality draft

contract:
    tier extended

func _update(dt):
    persist arr = [1, 2, 3, 4]
    persist doubled = map(arr, func(x): x * 2)
    persist evens = filter(arr, func(x): x % 2 == 0)
    persist total = reduce(arr, func(acc, x): acc + x, 0)
    persist applied = apply(func(y): y + 100, 5)
```

- **语法**：`func(x): 表达式`（单行表达式体；也接受 `func(x): return 表达式`）。多参数 `func(a, b): a + b`。
- **闭包捕获**：lambda 捕获定义时的自由变量（快照）。`var f = func(x): x + base` 里的 `base` 取自定义那刻。
- **高阶函数**：`map(arr, f)` / `filter(arr, f)` / `reduce(arr, f, init)` / `apply(f, args...)`；
  也有容器方法形式 `arr.map(f)` / `arr.filter(f)` / `arr.reduce(f, init)`。
- **直接调用**：`var f = func(x): x*2` 之后可 `f(3)`（lambda 变量遮蔽同名内置函数）。
- **归 extended 层**：core 层写 lambda 会 `E_TIER` 拒绝；高阶函数同样需要 `tier extended`。

**v10.4 命名递归 + 块体**（算法表达力补齐，安全边界同步收紧）：

```gdscript
scene "lambda-recursion":
    quality draft

contract:
    tier extended

func _update(dt):
    persist fact = func fact(n):
        if n <= 1:
            return 1
        return n * fact(n - 1)

    persist f = func(x):
        var y = x * 2
        if y > 10:
            return y
        return y + 1

    persist result = apply(fact, 5)   # 120
    persist small = apply(f, 3)       # 7
```

- **命名递归**：`func fact(n): ...` 里可直接写 `fact(n-1)` 或 `self(n-1)`；
  自引用不进捕获快照，调用时才注入，闭包里带 `depth` 计数。
- **有界递归**：深度上限 24 层，超了运行时带行号拒绝，并按提示改成循环/尾递归。
  这不是 AI 自觉问题——长驻进程不能被一次无限展开卡死。
- **块体**：冒号后换行缩进即块体，只支持 `var/const`、局部赋值、`if/else`、`return`、`assert` 和纯调用；
  `return` 会穿透嵌套 `if`。最后一值不是返回值——要显式 `return`。
- **块体是纯计算**：parser 直接拒绝写场景属性/容器（`camera.distance = x`）、循环和持久状态；
  效果系统继续递归扫块体，`_update` 里的 `add_entity` 照旧 `E_EFFECT`。
- **实现**：闭包值是 `{"__lambda": {name, depth, params, body, captured}}` 结构，存在 VM 的
  `serde_json::Value` 体系里，因此 VM 的纯函数求值签名不变、Runtime/step 零侵入
  （见 `docs/native_syntax_migration.md`）。

### 解构赋值（v10.5）

```gdscript
scene "destructure-demo":
    quality draft

func _update(dt):
    var a, b = [10, 20]                  # 数组按下标：a=10, b=20
    var x, y = {"x": 3, "y": 4}          # 字典按变量名取同名键

    persist pairs = [[1, 10], [2, 20]]
    var ks = []
    var vs = []
    for k, v in pairs:                   # 数组对：每组取两项
        ks.append(k)
        vs.append(v)

    persist dict = {"p": 100, "q": 200}
    for dk, dv in dict:                  # 字典：dk=键, dv=值
        print(dk, dv)
```

- **右侧只求值一次**：parser 先降糖成临时变量 `__ds_N`，再逐项取，不会因变量个数重复调用。
- **取不到就报错**：数组下标越界、字典缺键都带行号和变量名，不会静默给 `null`。
- **只支持两个 `for` 变量**；`for k, v in range(n)` 明确拒绝。
- **暂不支持**：解构混用类型注解（`var a: int, b = ...`）、`persist` 解构、`_ready` 场景构建期解构。
  提示都写成可执行错误，不会让 AI 猜。
- **实现**：降糖到现有 `Var` / `ForEach` + 两个纯查询内建 `__ds_get` / `__ds_pair`；
  `expand` / `codegen` / `Runtime::step` 零改动，旧语法零回归。

**`add_entity` 取景的正确写法**（裸考生实测最容易踩的三个坑全在这里）：

```gdscript
scene "warm-cube":
    quality draft
    mood sunset
    height 8

func _ready():
    add_entity("hero", "cube", Vector3(0, 0, 0), scale=Vector3(4, 4, 4), color=Vector3(1.0, 0.3, 0.1))
    frame_subject("hero")
```

- `add_entity()` 当语句用（不用 `var` 接），`scale` 必须是 `Vector3` 不是标量；
- `frame_subject("hero")` 对 `add_entity` 传字符串 id；取景高度读 scene 头 `height`（不读这个参数）；
- `mood sunset` 会真的把天空调成暖橙色（v1.8 起）；也可用 `sky.time_of_day = 18.5` 自己调。
- 所有调用写单行——AGX 不支持跨行函数参数。

### 内置方法（`func` 块内）

| 方法 | 作用 |
|---|---|
| `add_model(id, model, height)` | 加载 GLB 模型并登记实体（height 可位置传或写 `target_height=33`） |
| `add_entity(id, shape, pos, ...)` | 编译期生成程序化几何（shape: plane/cube/sphere/cylinder/cone/torus），**直接当语句用，不用 `var` 接**（编译期 `var` 只认 `add_model(...)`）。关键字：`color=Vector3(r,g,b)`、`scale=Vector3(s,s,s)`（**必须是 Vector3，不是标量**）；配合 `for` 可生成网格/阵列。id 支持编译期字符串表达式：`"enemy" + str(i)` 在循环里生成唯一 id；求不出的 id 明确报错，不会静默撞名。**所有调用必须写单行**——AGX 不支持跨行函数参数（GDScript 的续行写法会报 `E_PARSE: 期望表达式，实际 Newline`） |
| `add_light(pos, color, radius, intensity)` | 加点光源，生成 `scene.lights[]`；**上限 4 盏**（引擎限制），超了编译期拒绝。v1.9 起支持关键字 `add_light(pos, color, radius=3, intensity=1)`——**第 3 个是 radius、第 4 个是 intensity**，两个都是数字，位置写法写反不报错但效果完全不同，推荐用关键字写法。完整签名可用 `agx_capabilities` 的 `method_signatures` 查 |
| `frame_subject(entity)` | 编译期取景：用 `target_height/2` 设 `camera.target_y`。**传参取决于实体来源**：`add_model` 返回的变量传变量（`frame_subject(tower)`），`add_entity` 创建的实体传**字符串 id**（`frame_subject("hero")`）——编译器实际不读这个参数，它取 scene 头的 `height`（→`subject_height`）或模型的 `target_height`。对 `add_entity` 要在 scene 头写 `height N`，否则警告"找不到模型高度"并跳过取景 |
| `add_particles(id, pos, count=128, ...)` | 生成 `scene.particles[]`；单发射器 ≤1024、全局 ≤4096，超了编译期拒绝。所有发射器字段都能用关键字覆盖（`count=N`/`kind=N`/`position=Vector3(...)` 等），**顺序无关**；v2.2 起关键字有白名单，拼错如 `coun=64` 报 `E_ARGS` 并建议 `count`，不再静默写进未知字段 |
| `apply_camera_path(preset)` | **暂不支持**：预设表在 Python 侧，编译器明确拒绝并提示用 MCP 工具，不写假字段 |
| `call "path.py"::func` | 调用 Python 脚本（互操作出口） |
| `at seconds:` | 时间轴锚点，后跟缩进块 |

### 内置对象属性

| 对象 | 属性 |
|---|---|
| `camera` | `distance, height, target_y, fov, yaw, path_duration, path_loop, motion_blur_dt` |
| `sky` | `procedural, time_of_day, cycle_speed, cloud_cover, cloud_speed, star_intensity, turbidity` |
| `fog` | `density, color, height_falloff, scatter_g, inscatter, start, max_distance, steps` |
| `light` | `direction, color, intensity, sun_disc` |
| `post` | `exposure, bloom_threshold, bloom_intensity, particle_intensity, glass_ior, motion_blur_enabled, ...` |

**编译期校验**（全部带真实源码行号，不恒为 0）：
- 未知方法/属性 → 报错 + 拼写建议（"你是不是想写 X？"）
- 引用未定义实体 → 报错
- 条件/range 里的未绑定标识符 → **报错**，绝不静默当 false（如 `if modd == night` 拼错会当场拦下）
- `mood`/`shot`/`quality` 非法值 → 报错，列出合法值
- `subject` 不存在 → 报错，提示先 `search`（**仅校验合法性，不产生取景效果**——见上表）
- 点光源 >4、粒子超预算 → 报错，给出引擎上限
- 缩进错误、缺冒号、类型不匹配 → 报错带行号

---

## 4. Python 互操作（双向）

**`.agx` → Python**：`call "scripts/reveal.py"::on_start` 编译成时间轴脚本绑定，运行时由 Python 侧执行对应函数。

**Python → `.agx`**：`tools/agx.py` 提供 `load(path)` / `compile(path)`，Python 侧加载并编译 `.agx`，拿到 scene JSON。

```python
import agx
r = agx.load("agx/examples/night-tower.agx")
if r["ok"]:
    scene = r["scene"]   # 直接喂给引擎/工具层
```

这样 AI 写 `.agx` 少写样板，复杂逻辑（图像算法、外部 API）继续用 Python 兜底——两边都不牺牲。

---

## 5. 实现与入口

- **编译器**：`src/agx/`（Rust，词法→语法→校验→代码生成），独立 bin `agxc`
- **CLI**：`target/release/agxc file.agx -o scene.json`（错误输出 JSON，带行号+建议）
- **MCP 工具**：`compile_agx` / `load_agx` / `validate_agx`
- **Python 侧**：`tools/agx.py`（反向加载 + 互操作）

---

## 6. 边界（v0.1 明确不做）

- **v0.3 运行时实体索引**：`enemy[i].position.y` 在 VM 里按 `id = "enemy" + i` 查实体；
  配合 v0.2 的 `"enemy"+str(i)` 生成 id，大场面批量驱动从 N 行压到 1 行 for。
  注意 `spots[i]`（数组）与 `enemy[i].x`（实体）的区分：后跟 `.` 才是实体索引。
  `for i in range(n)` 在 `_ready` 是编译期展开（静态摆位），在 `_update` 是**运行时循环**
  （VM 逐帧执行，配合运行时实体索引 `enemy[i]` 可每帧扫全部实体）。上限 512 次/帧。
- **v0.2 语法增补**：`elif` 多分支（AST 层落成嵌套 If）；`str()` 编译期数字/字符串转字符串 + 字符串 `+` 拼接（用于 for 展开生成唯一实体 id）。两者旧语法完全兼容。
- 不跑完整 GDScript（无 `class`）——只覆盖搭场景必需的子集；编译期 `if`/`for` 展开成确定场景，`while` 只在运行时 `_update` 里用
- **用户函数**：`func name(a, b):` + `return expr`。
  - 编译期（v0.2）：`_ready` 里调用时内联展开；支持递归（深度上限 16，超了报 `E_RECURSION` 不崩）。
  - **运行时（v0.5 新增）**：`_update` 里也能调用用户函数了——`prepare()` 收集纯表达式函数
    （函数体只有一条 `return expr`），在 AST 层把 `foo(args)` 替换成参数绑定后的表达式。
    支持嵌套调用、字符串参数。**限制**：函数体含多语句/while 的会明确报错并引导直接写在
    `_update` 里——避免 VM 内联出静默错误。深度上限 16。
- **运行时 VM**：`func _update(dt):` 由 VM 逐帧执行，支持 `while`、实体属性读写（`bullet.position.x = ...`）、`dt`/`time` 内置量、`input_w`/`input_space` 等按键（按住=1，没按=0）。编译期 `while` 报 `E_EXPAND` 并引导到这里。
  - **变量语义**：`var x = expr` 每帧重算（脚本直觉）；`persist x = expr` 跨帧持久（只在首次执行初始化）——分数、状态用 persist，位置/距离用 var。
  - 四种跑法：
  - `agxc --vm file.agx --frames N --dt X [--input w,d]` — 只算状态轨迹（快，验证逻辑）
  - `native-engine out.png file.agx 1.5 --frames N` — 跑 VM 后渲染最终帧（端到端）
  - 原生窗口 `native-engine --window file.agx` — 每帧实时跑 `_update(dt)` 并喂给 renderer
  - MCP `run_agx_vm` 工具 — AI 直接传源码验证
  - VM 只改值不改结构（实体数量/形状由编译期决定，GPU mesh 不重建）。这是题库 L3 题（后坐累积/仇恨/弹丸飞行）的落地手段。
- 时间轴 `at` 编译成脚本绑定，不生成逐帧场景（运行时插值留给引擎）
- 函数体：`_ready` 编译期执行一次搭场景；`_update(dt)` 运行时每帧执行；其他函数被调用才内联
- 不做 Godot 兼容层——语法像，语义是自己的引擎

---

## 7. v0.4 无缝大世界能力（2026-11-30）

为「无缝星球大世界」这类架构题提供**可写、可断言**的运行时能力。设计原则：不引入真实文件 IO/线程
（VM 必须确定性、可逐帧 trace），而是用**虚拟记账**表达加载策略，评分器从 trace 直接判断对错。

### 7.1 可变容器（chunk 缓存 / LRU 的基础）

```gdscript
func _update(dt):
    persist cache = {}          # 跨帧字典，只初始化一次
    cache["tile_3"] = 2         # 字符串 key 写入
    var k = "chunk_" + str(1)
    cache[k] = 5                # 动态 key 写入
    var v = cache[k]            # 读取（key 不存在明确报错，可先 has(cache,k) 判断）
    var n = len(cache)          # 1
    var all = keys(cache)       # 所有 key 数组
```

数组用 `var slots = [0,0,0]` 预分配后 `slots[i] = v`；**越界明确报错**（不静默扩展）。

### 7.2 球面数学 + 精度验证

```gdscript
var lod = clamp(floor(log2(max(d, 1) / 64)), 0, 5)   # 距离→LOD 层级
var lon = atan2(z, x)                                # 球面经度
var big_err = abs(world_x - f32(world_x))            # 大坐标 f32 误差明显
var small_err = abs(local_x - f32(local_x))          # 原点重定位后误差≈0
```

这就是「为什么必须做 floating origin」的可验证证据：AI 答对会用局部坐标把 `small_err` 压到 0。

### 7.3 虚拟流送账本 `stream_*`（纯记账，无真实 IO）

| 函数 | 作用 |
|---|---|
| `stream_capacity(n)` | 设置常驻预算（字节）；0=不限 |
| `stream_load(id, lod, bytes)` | 请求加载 → 1 成功 / 0 拒绝（超预算 **或** 已常驻） |
| `stream_unload(id)` | 卸载 → 1 成功 / 0 不存在 |
| `stream_has(id)` / `stream_lod(id)` | 查询常驻状态 / 层级（不在返回 -1） |
| `stream_resident()` / `stream_used()` / `stream_capacity()` | 块数 / 已用字节 / 预算 |
| `stream_rejects()` / `stream_loads()` / `stream_unloads()` | 累计计数 |

`agxc --vm` 的每帧 trace 自带 `"stream"` 快照（`resident/used/capacity/rejects/loads/unloads`），
**评分器不依赖 AI 是否主动暴露变量**。典型断言：常驻数 ≤ 上限、`rejects` 在正确滞后策略下为 0、
玩家位移后远处块被 `unload`、LOD 随距离单调。

完整示例：`agx/examples/streaming-world.agx`。实测 6 帧：常驻稳定 3 块、预算拒绝可计数、
玩家移动后 chunk 换入换出、f32 误差随原点重定位可控。

### 7.4 用户函数（v0.5 更新）

`_update` 里可以调用辅助函数了——大世界逻辑终于能模块化：

```gdscript
func _update(dt):
    var lod = lod_for(120.0)              # 2
    var id = tile_id(3, -2)               # "chunk_3_-2"

func lod_for(dist):
    return clamp(floor(log2(max(dist, 1) / 4)), 0, 5)

func tile_id(x, y):
    return "chunk_" + str(x) + "_" + str(y)
```

只支持**纯表达式函数**（函数体只有一条 `return expr`）；含 while/多语句的会在 VM 准备阶段
明确报错，引导把逻辑直接写在 `_update` 里。支持嵌套调用，深度上限 16。

### 7.5 已知边界

- VM 只改值不改结构：实体数量/形状由编译期决定，GPU mesh 不重建。`stream_*` 是逻辑账本，
  不等于真把 tile 绘制出来——考的是**加载策略算法**，不是渲染管线。
- 未知 `stream_*` 函数名当场报错（压幻觉），不会静默当 0。


---

## 8. v0.6 语法扩充（2026-11-30）

为 LRU 缓存、搜索、步长遍历等经典算法題补齐四块语法。全部是**降糖或运行时扩展**，
旧语法零回归。

### 8.1 循环控制：break / continue

```gdscript
for i in range(10):
    if i == 3:
        continue      # 跳过本轮
    if i >= 7:
        break         # 跳出循环
    total += i
```

`while` 里同样可用。裸 `break`/`continue`（不在循环内）**明确报错**；
编译期 `_ready` 里写会报错并引导到 `_update`（和 while 一致）。

### 8.2 复合赋值

`x += e` / `x -= e` / `x *= e` / `x /= e` / `x %= e` —— 降糖成 `x = x op e`，
支持 `persist` 变量和 `obj.prop`。容器索引 `cache[k] += 1` 不支持（明确提示改写）。

### 8.3 容器方法（`_update` 内）

| 方法 | 作用 |
|---|---|
| `arr.append(x)` / `arr.push(x)` | 尾部追加（上限 512 元素） |
| `arr.pop_back()` / `arr.pop()` | 弹出尾部 |
| `arr.erase(i)` / `d.erase(k)` | 按下标/key 删除（不存在则 no-op） |
| `arr.clear()` / `d.clear()` | 清空 |

这是 LRU 队列、任务队列、待处理表的基础。未知方法当场报错（如 `arr.sort()` 会明确拒绝）。

### 8.4 range(a,b,step)

```gdscript
var total = 0
for i in range(2, 10):        # 2..9，步长 1
    total += i
for j in range(10, 0, -2):    # 10,8,6,4,2（step 不能为 0）
    total += j
```

编译期（`_ready`）与运行时（`_update`）都支持；单次循环上限 512 次。


---

## 9. v0.7 表达式层（2026-11-30）

### 9.1 短路求值（语义正确性）

`and` / `or` 现在短路——守卫写法不再崩：

```gdscript
var d = {"k": 5}
if has(d, "k") and d["k"] > 0:   # key 不存在时右侧不会被求值
    print("positive")
```

### 9.2 三元表达式

```gdscript
var lod = 5 if d > 100 else 1
```

只求值选中的分支；条件假时 `then` 里的表达式不会碰（可用于守卫）。

### 9.3 in 操作符

```gdscript
var d = {"a": 1}
var arr = [10]
var r1 = "a" in d          # 字典 key
var r2 = 10 in arr         # 数组元素
var r3 = "ell" in "hello"  # 子串
```

### 9.4 查询方法

| 类型 | 方法 |
|---|---|
| 字符串 | `length/size`, `substr(start,len)`, `find(sub)`（找不到 -1）, `contains/has`, `upper/to_upper`, `lower/to_lower`, `split(sep)` |
| 数组 | `length/size`, `sum()`, `min()`, `max()`, `get(i, default)`, `has(i)` |
| 字典 | `length/size`, `get(k, default)`, `has/contains`, `keys()`, `values()` |

**注意**：`d.get(k, default)` 是安全读取——key 不存在时返回默认值，不报错。
写 `has(d,k) and d[k] > 0` 或 `d.get(k,0) > 0` 都可以，前者靠短路，后者靠 get。

未知方法当场报错（压幻觉），如 `s.nope()` / `arr.sort()`。


---

## 10. v0.8 对齐 GDScript 核心语法（2026-11-30）

对照 Godot 4 GDScript reference（`func` 示例里的 `const`/`for`/`while`/`match`）补齐：

### 10.1 for-in 遍历

```gdscript
var total = 0
for x in [10, 20]:        # 遍历数组元素
    total += x
for k in {"a": 1}:        # 遍历字典 key（插入序）
    print(k)
for c in "abc":           # 遍历字符串字符
    print(c)
```

for-in 里 `break`/`continue` 可用。编译期（`_ready`）对常量数组直接展开；
运行时（`_update`）逐帧遍历，上限 512 元素/帧。

### 10.2 match 语句

```gdscript
match state:
    1:
        label = "one"
    2, 3:                 # 多模式
        label = "two-three"
    _:                    # wildcard 兜底
        label = "other"
```

只执行第一个匹配分支。`_` 是 wildcard（不是变量）。支持数字/字符串/布尔模式；
**暂不支持** GDScript 的数组/字典解构模式与 `when` 守卫（写了会明确报错）。

### 10.3 const / assert / print

```gdscript
const MAX_LOD = 5         # 编译期常量，注入环境
assert(total > 0)         # 条件为假立即报错，带真实行号
print("lod", lod)         # 输出进 trace 的 prints 字段，可调试可评分
```

`const` 可写在顶层（GDScript 类成员语义）或函数内，VM 里都可见——
`prepare()` 会把顶层 const 前置注入 `_update` body。
`assert` 编译期能求就验（假则直接编译失败），求不出留到运行时。
`print` 不影响场景，只写 trace——评分器可断言输出内容。

### 10.4 明确不做的 GDScript 特性

类型注解（`: int`）、lambda、类继承/信号、`when` 守卫、数组/字典解构模式、
函数参数默认值——这些要么会破坏"封闭词汇表压幻觉"，要么收益不足以覆盖复杂度。


---

## 11. v0.9：运算符补齐 + UE 事件驱动（2026-11-30）

按用户"继续堆语法，做完不要半途而废"的要求，一次性把 GDScript/UE 剩余常用语法面补齐。

### 11.1 幂运算与位运算

```gdscript
var p = 2 ** 10          # 1024，右结合：2 ** 3 ** 2 = 512
var a = 12 & 10          # 8   按位与
var o = 12 | 10          # 14  按位或
var x = 12 ^ 10          # 6   按位异或
var s = 1 << 4           # 16  左移
var r = 256 >> 3         # 32  右移
var n = ~5               # -6  按位取反
var flags = 0
flags |= 4               # 复合位赋值 &= |= ^= <<= >>=
flags |= 8
flags &= 12              # 12
```

位运算操作数截断为 i64（与 GDScript 一致）。优先级：`| < ^ < & < << >> < 加减 < 乘除 < 幂`。

### 11.2 类型注解容忍（弱类型）

```gdscript
var count: int = 3
var tags: Array[int] = [1, 2]
func scale(x: int, factor: float = 2.0) -> float:
    return x * factor
```

AGX 是弱类型 VM——注解只为让 GDScript 风格源码能编译，**语义上忽略**（不做类型检查）。
支持 `: int / : float / : String / : Array[int] / : Dictionary` 和返回类型 `-> int`。

### 11.3 函数参数默认值

```gdscript
scene "default-params":
    subject cube
    quality draft
func scale(x, factor=2):
    return x * factor
func _update(dt):
    var a = scale(5)     # 10
    var b = scale(5, 3)  # 15
```

默认参数必须排在末尾。用户函数（v0.5 纯表达式内联）支持在 `_update` 里省略尾部参数；
缺失的参数用默认值表达式填。编译期 `_ready` 里的用户函数暂不支持默认值（写了只在 VM 生效）。

### 11.4 match when 守卫

```gdscript
match state:
    5 when energy > 10:
        action = "big"
    5:
        action = "small"
    _:
        action = "other"
```

模式命中后还要满足 `when` 表达式才执行该分支（第一个满足的分支胜出）。
guard 引用外部变量（不做模式变量绑定）。编译期与运行时都支持。

### 11.5 UE 事件驱动（signal / emit / 定时器）

```gdscript
signal damage            # 顶层声明事件（必须先声明才能 emit，压幻觉）

func _update(dt):
    if after(1.0) and not fired:
        emit("damage", 10)       # 触发事件，payload=10
    if every(2.0):
        emit("level_up", 2)
    if frame == 1:
        timer("burst", 0.5)      # 0.5 秒后到期
    var done = timer_done("burst")
    var hits = emit_count("damage")   # 累计触发次数
    var now = pending("damage")       # 本帧是否触发
    var val = sig_damage              # emit 的 payload 自动写入 sig_<name> 变量
```

- **signal name**：顶层事件声明。未声明就 `emit` 会在 prepare 阶段报错（带事件名）。
- **emit(name, payload)**：事件写进 trace 的 `events` 数组（可评分），payload 同步到 `sig_<name>` 变量。
- **emit_count(name) / pending(name)**：查询累计次数 / 本帧是否触发。
- **after(sec)**：脚本启动后经过 sec 秒为真（一次性）。
- **every(sec)**：每 sec 秒触发一帧（无状态，按 `time/sec` 整数跳变判定）。
- **timer(name, sec) / timer_done(name)**：命名定时器，到期后 done 为真。

`events` 是累积快照（每帧 trace 存的是截至该帧的全部事件），评分器取增量时注意去重。

### 11.6 方法补全

| 类型 | 查询方法（有返回值） | 原地方法（改容器） |
|---|---|---|
| 字符串 | `length/substr/find/rfind/contains/begins_with/ends_with/replace/join/strip/left/right/repeat/upper/lower/split/split_floats` | — |
| 数组 | `sum/min/max/get/has/find/count/slice/duplicate/sorted/reversed/flatten` | `append/pop_back/pop_front/erase/remove_at/clear/sort/reverse/insert` |
| 字典 | `get/has/contains/keys/values/duplicate/merged` | `erase/remove/clear/merge` |

`sorted/reversed/merged/duplicate` 返回新容器不改原值；`sort/reverse/merge` 原地修改。
未知方法当场报错（压幻觉），如 `arr.shuffle()`。


---

## 12. v1.0：类型系统 + 错误恢复（2026-11-30）

按用户"攻最后两块核心架构"的要求，把 v0.9 只是语法糖的类型注解变成真校验，并补上运行时错误恢复。

### 12.1 类型系统（变量声明生效）

```gdscript
var count: int = 42           # ✓
var ratio: float = 5          # ✓ 整数向上兼容 float
var name: String = "tile"     # ✓
var tags: Array = [1, 2]      # ✓
var cfg: Dictionary = {"a": 1}# ✓
var ok: bool = true           # ✓
var pos: Vector3 = Vector3(1, 2, 3)  # ✓ 长度 3 的数组
```

**类型不匹配明确报错**（带真实行号 + 期望/实际类型）：
```gdscript-expect-error
var bad: int = "oops"    # ✗ 第 N 行：变量 'bad' 声明为 Int，但赋值类型是 字符串
var x: int = 1.5         # ✗ int 要求整数值，小数不行
```

**类型校验不自动转换**：字符串 `"3"` 不能赋给 `int`，必须本身就是数字。
这跟 GDScript 的强类型模式一致（避免隐式转换掩盖数据错误）。

**v3.4 静态类型检查（堵"编译过、运行才炸"）**：无注解的变量也查明显错配，编译期
`stage=typecheck` 带**精确行号**拒绝并给正确写法。之前这些要到 VM 运行时才报
"表达式求不出数字"，AI 编译通过就误以为能跑，自检失效。覆盖：

- **算术/比较**：字符串参与 `- * / % **` 或与数字比大小；向量/数组/字典参与 `% **`、
  比较大小；字典参与算术。（数组 `+ - * /` 逐元素合法，不拦）
- **函数参数方向**：`sin/sqrt/pow/clamp` 等数值函数收到向量/字符串/数组必拦；
  `length/normalize/distance/dot/cross` 是**向量函数**，收数字/字符串必拦——
  求字符串长度用 `s.length()` 方法，不是 `length(s)`。
- **类型注解**：`var x: int = "a"` 这类字面量类型与注解确定不符时拒绝。
- **下标**：数组下标必须是数字（bool/字符串/向量/数组/字典都拦下，读写一致）；
  字符串不支持 `s[0]`，用 `substr`。字典 key 用字符串。
  bool 曾经能写不能读（`a[flag]=9` 成功、`a[flag]` 报错）——已统一收紧为明确拒绝。

- **参数个数**：内建函数 arity 固定——`sin/sqrt/fract` 等 1 参、`pow/atan2` 等 2 参、
  `clamp/lerp/smoothstep` 3 参；`length/normalize` 1 参、`distance/dot/cross` 2 参。
  个数不对编译期就拒，不必等 VM 报"需要 N 个参数"。**用户顶层 `func` 可遮蔽同名内建**
  （如 `func sqrt(a,b)`），遮蔽后按自定义函数处理，不套内建 arity。
- **逻辑运算**：`not` / `and` / `or` 的操作数必须是布尔或数字（数字非 0 为真），
  向量/字符串/数组/字典参与必拒。

检查刻意保守：只推断字面量与 `var x = <字面量>` 的局部绑定，循环变量/函数返回等不确定的放过，
字符串 `+` 拼接、`== !=`、向量 `+ - * /`、长度 3 数组当 Vector3、Float 接受整数都合法不拦。
VM 路径（`run_vm`）也复用同一检查，行号不在编译链里丢失（`prepare` 透传 `line`）。

支持的类型名：`int / float / bool / String / Array / Dictionary / Vector3`
（含别名 `integer/real/string/dict/List/array/vec3`）。泛型 `Array[int]` 只校验外层是数组，
元素类型暂不校验。未知类型名 → 容忍不校验（弱类型兼容，不打断源码）。

**作用范围**：变量声明 `var` / `persist` / `const` 的注解真正生效。
函数参数与返回类型的注解（如 `func f(a: int) -> float:`）仍只容忍忽略——
因为用户函数是编译期表达式内联的宏，不是真正的运行时函数调用，在变量层校验最有意义。

### 12.2 错误恢复：try / except

```gdscript
func _update(dt):
    persist survived = 0
    try:
        var x = undefined_var     # 读不到变量 → 运行时错误
    except as e:
        survived += 1
        print("caught", e)
```

- `try:` 块里的运行时错误（类型错误、读不到变量、除零、未知函数等）被捕获，不终止整帧。
- `except:` 或 `except as e:` —— 后者把错误信息绑定给变量 `e`。
- 捕获后自动设置 `errmsg`（错误文本）、`errline`（出错行号）两个变量。
- 错误写进 trace 的 `errors` 数组：`{"msg":..., "line":..., "frame":...}`，供评分器断言。
- **flow 不被捕获**：`break/continue/return` 不是错误，在 try 里正常传播。
- **未被 try 包住的错误仍终止**（压幻觉原则不变）。
- **不回滚**：try 块里出错前的副作用（如 `score += 1`）保留——与 Python/GDScript 语义一致。

编译期 `_ready` 里写 try 会明确报错并引导到 `_update`（和 while 一样，运行时语句不进静态场景）。

### 12.3 类型检查与错误恢复的组合（典型用法）

```gdscript
func _update(dt):
    var cfg = {"count": 42, "name": "tile"}
    var count: int = 0
    try:
        count = cfg["count"]         # 42 → 合法 int
        var bad: int = cfg["name"]   # "tile" → 类型错误，被 except 捕获
    except as e:
        print("type error:", e)
```


---

## 13. v1.2：运行时自由相机 + 真缩放（2026-11-30）

让 `.agx` 答案里的 VM 能逐帧写绝对相机位置，配合 `tools/render_exam.py` 出"VM 驱动运镜"的视频。

### 13.1 camera.position / camera.look_at

```gdscript
func _update(dt):
    persist t = 0
    t += dt
    camera.position = Vector3(0, 4 + t, 20 - t)   # 相机绝对位置
    camera.look_at = Vector3(0, 9, -10)           # 注视点
    camera.fov = 68
```

- 写入后渲染器**每帧以 VM 值为最高优先级**（覆盖编译期 `camera.path` 轨道和自动环绕）。
- 与 `camera.path` 自由关键帧共用 `free_eye` 通道，但 VM 值优先。
- `camera.far/near/shadow_extent` 也加入白名单（巨构远裁剪面）。

### 13.2 add_model scale（真缩放）

```gdscript
var m = add_model("sponza", "assets/models/sponza/Sponza.gltf", scale=12)
```

**注意**：`target_height=33` 只用于编译期 `frame_subject` 取景计算，**渲染器不认它**——
模型尺寸由实体的 `scale` 字段决定。要真放大模型必须用 `scale=s`（z/y/x 统一）。
这是 v1.2 之前的一个隐蔽陷阱：写了 `target_height=130` 模型仍按原尺寸渲染。

### 13.3 端到端出片

```bash
python3 tools/render_exam.py agx/examples/sponza_walkthrough.agx --frames 24 --video --fps 12
# → output/exam/sponza_walkthrough.mp4（VM 逐帧推进，与评分 trace 同源）+ .evidence.json
```

`agx/examples/sponza_walkthrough.agx` 是完整示范：12x Sponza + VM 逐帧写相机穿柱廊，
出片 1280×720 / 24 帧 / 2 秒（另有 4K 关键帧）。

### 13.4 已知边界

- ~~`_update` 里的全局对象赋值走宽松路径，编造属性名不报错~~ — **此边界已在 v1.3 修除**：
  现在运行时与编译期共用白名单，`camera.nope = 1` / `p.position.w = 3` 都当场报错（见第 14 节）。
- 自由相机需要 `position` 与 `look_at` **同时**设置才生效；只设一个会退回旧逻辑。
- `post.exposure` / `camera.yaw` 等全局对象赋值只体现在**最终 scene JSON**，不进 `trace.vars`
  （trace.vars 只有用户变量 + dt/time/frame 等内建量）。要验证逐帧变化，检查 scene JSON 而非 trace。


---

## 14. v1.3：运行时赋值压幻觉 + 文档门禁（2026-11-30）

### 14.1 全局对象属性严格校验

v0.3 起 `_update` 里的全局对象赋值只校验对象名、不校验属性名——`camera.nope = 1` 会静默写进
scene JSON，AI 编造字段名不会被抓。现在运行时与编译期**共用同一份 `OBJ_PROPS` 白名单和编辑距离
拼写建议**：

```gdscript
func _update(dt):
    camera.fov = 70
    fog.density = 0.01
```

写 `camera.nope = 1` 会报 `camera 没有属性 'nope'` 并给建议；`fog.densit` 会建议 `fog.density`。
编译期 `_ready` 里原本就严格校验，现在两条路径行为一致——不会再出现"编译期拦得住、运行时放过去"。

### 14.2 实体属性与轴校验

同类洞也堵上了：`p.positon.x = 3` 报未知属性（带拼写建议），`p.position.w = 3` 报未知轴
（可用轴 `x / y / z`，颜色 `r / g / b`）。原来未知轴走 `_ => 0` 兜底**静默改 x**，
未知属性会先往实体 JSON 插入 `null` 再失败——现在都在写入前明确拒绝。

### 14.3 文档代码块门禁升级

`tools/check_docs.py` 原来把所有 gdscript 块都包成 `func _ready()` 用编译期验，
把 `try` / `print` / 位运算 / `for-in` 这些**运行时专属语法**误判成文档撒谎。
现在双路径验证：编译期失败改走 VM；VM 报「未定义变量/越界」视为片段上下文缺失而放行，
报「没有属性/未知方法/语法错」仍判 FAIL——门禁能力不降级。同时修了 5 个原本不能独立解析的
文档示例（`...` 占位、裸表达式当语句、函数定义混在片段里）。24/24 通过。

## 15. v1.4：协程 yield_wait（2026-12-02）

`yield_wait(sec)` 让 AI 写**顺序时序脚本**，不用把逻辑拆成每帧 if 判断：

```gdscript
scene "yield-demo":
    mood day
func _update(dt):
    print("start")
    yield_wait(0.5)
    print("after-half-second")
```

语义：
- 执行到 `yield_wait` 时**挂起函数体**：本帧后续语句不执行，下一帧从挂起点继续判断
- 累计 `sec` 秒后（绝对时间比较，带 1e-9 容差消浮点误差）从**下一句**恢复
- 一次性脚本：恢复并跑完剩余语句后，后续帧不再从头重跑（避免 `start` 反复打印）
- 负秒数报 `E_ARGS`；`yield_wait(0)` 表示下一帧继续

**与定时器的区别**：`after(sec)` / `timer_done(name)` 只是查询——逻辑仍每帧跑完整个 body；
`yield_wait` 真挂起后续语句。要"等 2 秒再做 B"用 yield_wait，要"每 3 秒触发一次"用 `every(3)`。

时序是逐帧离散的：dt=0.1、yield_wait(0.3) 在 t≈0.4 恢复（第 4 帧），不是精确 t=0.3。

## 16. v2.3：组件与后处理链编排（2026-12-02）

两个能力都在 `.agx` 语言层——AI 只写场景文件就够，**不必跳出语言去调 MCP 工具**。

### 16.1 add_component：给实体挂组件

```gdscript
scene "neon":
    mood night
func _ready():
    add_entity("hero", "cube", Vector3(0, 0, 0))
    add_component("hero", "light", color=Vector3(1, 0, 0), radius=8, intensity=12)
```

- 第一个参数：宿主实体 id（字符串，必须先用 `add_entity` 建好）
- 第二个：组件类型，只允许 `light` / `emitter`
- 其余必须写关键字形式：`color=` / `radius=` / `intensity=`（light）、`count=` / `lifetime=` / `speed=` 等（emitter）
- 值只支持数字 / 字符串 / `Vector3` / 数组；运行时表达式不行（编译期要写进 JSON）
- 编译期展开到 `scene.entities[].components[]`，引擎加载时再展开成场景级光源/粒子——**真生效，不是死元数据**

**坑**：组件位置缺省继承宿主实体中心。灯挂在实体中心可能被实体自己挡住看不见——
想照亮实体表面，显式给个偏移位置（如 `position=Vector3(2, 3, 2)`），或把灯挂到旁边的空实体上。

### 16.2 post.pass_order：编排后处理链

```gdscript
scene "ordered":
    mood night
func _ready():
    post.ssr_intensity = 0.6
    post.pass_order = ["fog", "ssr"]
```

- 合法项：`ssr` / `ssgi` / `glass` / `fog` / `motion_blur` / `dof`
- 不写或空数组 = 默认顺序（`ssr→ssgi→glass→fog→motion_blur→dof`），零回归
- 没列出的 pass 不跑；前置条件不满足的（如 `ssr_intensity=0`）自动跳过
- TAA 是链尾历史累积阶段，**不在此列表**——用 `post.taa_enabled` 控制
- 这是唯一接受字符串数组的属性；其它对象属性仍不支持数组赋值

### 16.3 三层能力别搞混

| 层 | 怎么调 | 例子 |
|---|---|---|
| AGX 语言层 | 写进 `.agx`，编译进 scene JSON | `add_light` / `add_component` / `post.pass_order` / `yield_wait` |
| MCP 工具层 | AI 通过工具调用，操作内存场景 | `add_component` 工具 / `reflect` / `render_video` |
| scene JSON 字段 | 直接写场景文件 | `entities[].components` / `post.pass_order` |

同一能力可能在多层都有入口（如 `add_component`），但写 `.agx` 时用语言层写法即可。

## 17. v5.5：程序化材质图案（2026-12-02）

不依赖任何外部贴图资产，直接给几何生成材质图案——公开仓库里模型贴图本就不全，
这是 AI 想提升画面质感时最顺手的能力。

```gdscript
scene "showroom":
    mood day
func _ready():
    add_entity("floor", "plane", Vector3(0, 0, 0), pattern="checker", pattern_scale=3)
    add_entity("hero", "cube", Vector3(0, 2, 0), pattern="stripe", pattern_scale=2)
```

- `pattern`：`none`（默认）/ `checker`（棋盘）/ `stripe`（条纹）/ `noise`（噪点）
- `pattern_scale`：世界坐标下的重复密度，越大格子越密（默认 1.0）
- 图案按**世界坐标**生成，在纹理采样之后叠加——即使实体有外部贴图也会叠上图案
- 棋盘用三平面投影（x+y+z 格点奇偶），条纹沿 X 轴，噪点用格点哈希
- 自查：`field_info("entity.pattern")` 看合法值；编译后场景 JSON 的实体会带 `pattern` 字段

## 18. v5.6：语义材质预设（2026-12-02）

v5.5 的 `pattern` 要 AI 自己调 `pattern_scale`；v5.6 进一步：**一个名字出完整材质**——
颜色、纹理、粗糙度都配好，AI 不用猜任何参数。

```gdscript
scene "four-materials":
    mood studio
func _ready():
    add_entity("m_marble", "cube", Vector3(-6, 1.5, 0), material="marble")
    add_entity("m_brick", "cube", Vector3(-2, 1.5, 0), material="brick")
    add_entity("m_wood", "cube", Vector3(2, 1.5, 0), material="wood")
    add_entity("m_terrazzo", "cube", Vector3(6, 1.5, 0), material="terrazzo")
```

- `material`：`none`（默认）/ `marble`（白底灰纹大理石）/ `brick`（错缝红砖）
  / `wood`（年轮木纹）/ `terrazzo`（彩点水磨石）
- 与 `pattern` 互斥，`material` 优先（都填时忽略 pattern）
- 全部按**世界坐标三平面投影**生成——地面和竖直墙面都有纹理
  （brick 的正面/侧面不会退化成纯色，这是 v5.6 实测修过的 bug）
- 自查：`field_info("entity.material")`；四种材质必须产生四种不同画面（`tests/test_material_loop.py`）

## 19. v6.2：动画混合树（2026-12-02）

UE 差距分析里性价比最高的一块：两个动画按权重混合，角色移动立刻自然很多。

```gdscript
scene "fox-blend":
    quality draft
func _ready():
    var fox = add_model("fox", "assets/models/Fox/Fox.gltf", animation="Walk", animation_blend_to="Run", animation_blend=0.5)
    camera.distance = 7
```

- `animation`：主动画名；`animation_blend_to`：第二动画名；`animation_blend`：第二动画权重 0~1
- 两段各自按自身时长循环（Walk/Run 周期不同也不会错位）
- **逐帧混合**：在 `_update` 里写 `fox.animation_blend = speed / 10` 就能做速度驱动的走跑过渡
- 只支持 GPU 蒙皮路径（Fox 等带 skin 的 glTF 模型）；无骨骼模型忽略这些字段
- 实现要点：在**节点 TRS 层**混合——平移 lerp + 旋转四元数 slerp + 缩放 lerp，
  不能直接 lerp 关节矩阵（刚体变换线性混合会让骨骼塌陷，实测狐狸会侧躺）
- 自查：`field_info("entity.animation_blend")`；编译后场景 JSON 的实体带三个 animation 字段

## 20. v6.3：参数化材质配方（2026-12-02）

UE 差距分析说"材质表达是画面最大瓶颈"——预设只有 4 种，配方把表达权交给 AI：
**4 种图案生成器 × 12 档色相 × 12 档色相**，AI 用 3 个参数描述任意配色。

```gdscript
scene "recipe-demo":
    mood studio
    height 3
func _ready():
    add_entity("a", "cube", Vector3(-2, 1.5, 0), recipe="noise", recipe_hue1=200, recipe_hue2=30, pattern_scale=2)
    add_entity("b", "cube", Vector3(2, 1.5, 0), recipe="stripe", recipe_hue1=0, recipe_hue2=60, pattern_scale=2)
    light.intensity = 2.5
    post.exposure = 1.4
```

- `recipe`：`noise`（fbm 云纹）/ `stripe`（斜条纹）/ `gradient`（世界 Y 渐变）/ `cells`（格点斑块）
- `recipe_hue1/hue2`：两极端色相角度（度），每 30° 量化一档；`pattern_scale` 是图案频率
- 色相遵循标准 HSV：0°=红、120°=绿、240°=蓝（AI 曾测出旧公式偶数档偏 60°，已修）
- 与 `material` / `pattern` 互斥，`recipe` 优先；只在默认 gpu_driven 路径生效
- studio 光下配方色偏暗，建议 `light.intensity=2.5` + `post.exposure=1.4` 提亮
- 自查：`field_info("entity.recipe")`；`tests/test_material_recipe.py`（含 HSV 公式护栏）


## v7.8 玩法原语（确定性随机 / 批量实体）

```gdscript
scene "spawner":
    quality draft

func _ready():
    random_seed(42)              # 只设一次；同种子每次跑出同样序列（AI 自检可复现）
    add_entity("enemy0", "cube", Vector3(0,1,0))
    add_entity("enemy1", "cube", Vector3(2,1,0))

func _update(dt):
    persist roll = 0
    roll = rand_int(1, 6)         # 1..6 均匀；rand() → [0,1)；rand_range(0,10) → 浮点
    move_all("enemy", 0, 0, -1)   # 按 id 前缀批量平移（不需要 enemy[0]/enemy[1] 逐个写）
    var alive = count_alive("enemy", -50)   # 还在场上的数量
    if alive == 0:
        show_all("enemy")
    hide_all("enemy0")            # 移出场外 y=-100（实体数编译期固定，用隐藏模拟删除）
```

**确定性**：LCG 状态在 `__rng_state`，`random_seed(n)` 在 `_ready` 设一次。
每次跑同一份代码得到同一序列——评分/截图/AI 自检都稳定。不要在 `_update` 里反复 `random_seed`。

**批量**：`move_all(prefix,dx,dy,dz)` / `hide_all(prefix)` / `show_all(prefix)` / `reset_all(prefix)`
按 id 前缀匹配（"enemy" 匹配 enemy0/enemy1/...）。`count_alive(prefix, yLine)` 统计 y >= yLine 的实体数。
写 tetris（整行下移）、invaders（整排移动）、弹幕（批量隐藏）不再需要逐实体手搓。


## v7.9 实体池（运行时堆叠 / 增长 / 刷怪）

实体数仍编译期固定（渲染管线依赖），但可以用**预分配 + 激活/回收**模拟动态实体：

```gdscript
signal spawned

scene "tetris-like":
    quality draft

func _ready():
    # 预分配 20 个隐藏方块（y=-100 = 场外）
    for i in range(20):
        add_entity("stack"+str(i), "cube", Vector3(0,-100,0), color=Vector3(0.2,0.8,0.9))
    add_entity("player", "cube", Vector3(0,1,0))

func _update(dt):
    persist fallen = 0
    if input_space == 1:
        pool_spawn("stack", 0, 1 + fallen, 0)   # 激活一个堆到 y=1+fallen
        fallen = fallen + 1
        emit("spawned", fallen)
    if input_w == 1:
        pool_free("stack", 0)                    # 回收第 0 个
    var active = pool_active("stack")            # 当前活跃数
```

`pool_spawn(prefix,x,y,z)` 找第一个隐藏实体移到目标位置，激活 index 写到 `__last_spawn`；
`pool_free(prefix,i)` 把第 i 个移回 y=-100；`pool_clear(prefix)` 全回收；
`pool_active(prefix)` 返回 y>=-50 的实体数。

**确定性随机 + 实体池 + persist 数组**三件套解锁了经典玩法：俄罗斯方块真实堆叠、
贪吃蛇增长、弹幕刷怪、掉落物生成——这些原先答案里都标注"语言做不到"。

## v9.0 实体生命周期（作用域边界）

实体数编译期固定（渲染管线依赖），所以"删除"不是释放 GPU 资源，而是把槽位标记为不存活。
v9.0 之前靠 `y=-100` 魔法数字表达"死"，判定散落 5 处、AI 要记约定、关卡切换有残留。
现在每个实体有一等状态 `active`（编译期默认 `true`），由四个动词管理：

```gdscript
scene "life":
    quality draft

func _ready():
    add_entity("e0", "cube", Vector3(0,1,0))

func _update(dt):
    if input_space == 1:
        kill_entity("e0")       # active=false + y=-100，槽位保留
    if input_enter == 1:
        revive_entity("e0")     # active=true + 恢复初始位置
    var a = is_active("e0")     # 查询存活 → 1/0，不依赖 y 坐标
    if input_r == 1:
        reset_scene()           # 关卡边界：全部实体回快照，清 timers/日志
```

- `kill_entity(id)`：置 `active=false` 并把 y 移到 -100（渲染兼容），**实体数不变**。
- `revive_entity(id)`：置 `active=true` 并从编译后快照恢复初始位置——复用同一槽位。
- `reset_scene()`：**作用域边界**。所有实体、timers、逐帧日志确定性恢复到 `_ready` 后的快照。
  persist 变量（分数等）**不动**——是否跨关保留由游戏语义决定，引擎不替 AI 做主。
- `is_active(id)`：返回 `1`/`0`，读 `active` 字段，不再靠比较 y 坐标。

**兼容**：旧动词 `pool_spawn` / `pool_free` / `pool_clear` / `hide_all` / `show_all`
写入时同步 `active`；`count_alive` / `pool_active` 在 `active` 缺失时回退 `y>=-50`。
所以混用新旧写法不会得到矛盾结果，历史游戏与考试答案零回归。

**设计动机**：Rust 用所有权把"记得 free"变成编译期保证。这里把"记得 hide_all"
变成引擎动词 + 确定性的 `reset_scene()` 作用域边界——AI 不用记住清理哪些实体，
关卡切换一次调用就零残留。这是资源契约层在 AGX 语言里的最后一块。
