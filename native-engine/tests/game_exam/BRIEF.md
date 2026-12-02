# 考题共同说明（所有 AI 考生都读这份）

你要用 **AGX 语言**（`.agx` 文件）实现考题。题库分两部分：

- **2D 经典小游戏**（01~05）：贪吃蛇/打砖块/Flappy/太空侵略者/俄罗斯方块
- **3D/FPS 经典算法**（06~08）：
  - `06_raycast.md` — FPS 射线-球相交命中判定
  - `07_fps_move.md` — FPS 移动 + 重力跳跃 + AABB 碰撞
  - `08_chase_ai.md` — 3D 追逐 AI（Seek + Arrival 向量数学）
- **长测试**（09）与**大世界架构**（10）：
  - `09_siege_long.md` — 波次围城（大场面 + 长流程）
  - `10_planet_streaming.md` — 无缝星球大世界（流式加载 + LOD + 精度）
- **算法进阶与语言综合**（11~16）：
  - `11_grid_neighbors.md` — 网格邻域流式加载（模块化：用户函数复用）
  - `12_lru_cache.md` — LRU 缓存淘汰（v0.6 语法综合）
  - `13_tile_parser.md` — Tile 数据解析与安全查表（v0.7 表达式层）
  - `14_skill_state.md` — 技能状态机（v0.8 GDScript 对齐）
  - `15_event_ability.md` — 事件驱动技能系统（v0.9 综合）
  - `16_robust_parser.md` — 健壮数据解析（v1.0 类型系统 + 错误恢复）
- **视觉构图**（17、18）：
  - `17_visual_composition.md` — 暖色主体特写。评分器真渲染 PNG 看画面统计——逻辑对了但画面不对照样扣分。
  - `18_motion_capture.md` — 动态画面验证。评分器渲染 4 个时刻比对像素指纹，**静态画面必挂**；必须用 VM 逐帧移动实体。自测用 `tools/render_exam.py` 并看渲染图/视频。
- **压轴题**（19、20，改编自公开硬题源，**压轴**）：
  - `19_cloth_simulation.md` — Verlet 布料模拟（UC Berkeley CS184 HW4 改编）。16 质点 + 弹簧约束松弛 + 球碰撞 + 摩擦耗散；考的是"积分物理状态"而非摆位置。
  - `20_sdf_raymarch.md` — SDF 光线步进（Shadertoy/PBRT 经典）。距离场并集 + 自适应步长 + 中心差分法线 + 软阴影；考的是数值求交而非解析公式。

## 考场入口（一条命令自查）
```bash
python3 tools/exam_cli.py list                      # 列出全部 20 道题
python3 tools/exam_cli.py brief 17                  # 读第 17 题（也可用题名）
python3 tools/exam_cli.py grade my_answer.agx       # 自查逐检查点得分
python3 tools/exam_cli.py render my_answer.agx --video  # 出画面证据
python3 tools/exam_cli.py capabilities              # 查真实方法签名
```
`grade` 的退出码：PASS=0，PARTIAL/FAIL=1，可直接接脚本。

AGX 是本项目自研的场景+运行时语言：
- 语法像 GDScript（AI 熟悉），但由 Rust 编译器 `agxc` 编译，不是 Godot
- 编译期用 `_ready()` 搭静态场景；运行时用 `_update(dt)` 逐帧跑逻辑
- **只写 .agx 文件，不要改引擎代码（Rust/Python）**

## 语言参考
完整文档在 `agx/AGX_LANG.md`。参考可玩示例 `games/collector.agx`（3D 收集者：WASD 移动、碰宝石得分、宝石瞬移、相机反馈）。

**查签名**：`agx_capabilities` 工具返回的 `method_signatures` 字段带每个方法的参数顺序/类型/易混提示
（如 `add_light` 第 3 个是 radius、第 4 个是 intensity）。位置参数写反不报错、效果却完全不同——
这类方法推荐用关键字写法：`add_light(pos, color, radius=3, intensity=1)`。
`add_particles` 的 `count` 与 `kind` 同理，写 `count=N / kind=N`；拼错关键字会报 `E_ARGS` 并给出建议（如 `coun` → `count`）。

## 核心能力（务必按真实语义写）
- `scene "name":` 头 + `func _ready():` 搭场景：`add_entity(id, shape, Vector3(...), color=...)`、`add_model`、`add_light`
  - **v5.5 程序化图案**：`add_entity("floor", "plane", ..., pattern="checker", pattern_scale=3)`——合法值 `none/checker/stripe/noise`，不用外部贴图；图案按世界坐标生成，`pattern_scale` 越大格子越密
  - **v6.3 参数化材质配方**：`add_entity("a", "cube", ..., recipe="noise", recipe_hue1=200, recipe_hue2=30, pattern_scale=2)`——合法 recipe: noise/stripe/gradient/cells；hue 是色相角度(0=红/120=绿/240=蓝)，两极端按图案混合；与 material/pattern 互斥、recipe 优先
  - **v6.2 动画混合树**：`var fox = add_model("fox", "assets/models/Fox/Fox.gltf", animation="Walk", animation_blend_to="Run", animation_blend=0.5)`——两段动画按权重混合；`_update` 里逐帧改 `fox.animation_blend` 做速度驱动走跑过渡
  - **v5.6 语义材质预设**：`add_entity("hero", "cube", ..., material="marble")`——合法值 `none/marble/brick/wood/terrazzo`；一个名字出完整材质（颜色+纹理+粗糙度），不用猜参数；与 pattern 互斥、material 优先
  - **v2.3 组件**：`add_component("hero", "light", color=Vector3(1,0,0), radius=8, intensity=12)`——给实体挂光源/粒子组件，编译期写进场景，引擎加载时真展开（不是死元数据）。type 只允许 `light`/`emitter`；参数必须关键字形式；位置缺省继承宿主中心，想照亮实体表面要显式给 `position=`
  - **v2.3 后处理编排**：`post.pass_order = ["fog", "ssr"]`——合法项 `ssr/ssgi/glass/fog/motion_blur/dof`；不写=默认顺序；没列出的 pass 不跑；TAA 不在此列表（用 `post.taa_enabled`）
- `func _update(dt):` 运行时每帧：
  - `persist x = 0` 跨帧持久状态（分数、速度、方向）；`var x = expr` 每帧重算
  - 实体读写：`player.position.x = player.position.x + ...`（x/y/z 分量）、`gem.color.r`
  - 按键：`input_w` / `input_a` / `input_s` / `input_d` / `input_space`（按住=1）
  - 内置量：`dt`（帧间隔）、`time`（累计时间）
  - 数学：`sin/cos/sqrt/abs/floor/ceil/round/min/max/pow`；v0.4 新增 `atan2/log2/clamp/lerp/sign/hypot/f32`、`length/distance/normalize/dot/cross`
  - `if cond: / elif: / else:`、`while cond:`、运行时 `for i in range(n):`（≤512/帧）
  - v0.6 循环控制 `break` / `continue`（循环内）；`range(a,b)` / `range(a,b,step)`；复合赋值 `x += 1` 等
  - v0.7 短路 `and/or`、三元 `a if cond else b`、`in` 操作符（`k in d` / `x in arr` / `sub in str`）
  - v0.7 查询方法：`s.length/substr/find/contains/upper/lower/split`、`arr.sum/min/max/get`、`d.get(k,default)/has/keys`
  - v0.8 对齐 GDScript：`for x in arr` / `for k in dict`、`match x: 1: ... _: ...`、`const NAME = expr`、`assert(cond)`、`print(...)`（进 trace）
  - v0.9 运算符：`a ** b`（幂）、`& | ^ << >> ~`（位运算）、`&= |= ^= <<= >>=`（复合位赋值）
  - v0.9 类型注解容忍：`var x: int = 1`、`func f(a: int) -> float:`（弱类型，注解被忽略）
  - v0.9 默认参数 `func f(a, b=2)`；`match x: 1 when cond: ...`（when 守卫）
  - v0.9 UE 事件驱动：`signal name`（顶层声明）+ `emit("name", payload)` + `emit_count/pending` + `sig_<name>` 变量
  - v0.9 定时器：`after(sec)` / `every(sec)` / `timer("name", sec)` / `timer_done("name")`
  - v0.9 方法：`str.replace/rfind/begins_with/ends_with/join/strip/left/right`、`arr.sorted/reversed/find/count/slice` + 原地 `sort/reverse/insert`、`dict.duplicate/merged`
  - **v1.0 类型系统**：`var/persist/const x: int = ...` 注解真正生效——赋值类型不符会报错（带行号）。支持 int/float/bool/String/Array/Dictionary/Vector3。float 接受整数；int 不接受小数；无隐式转换。函数参数/返回类型注解仍忽略
  - **v1.0 错误恢复**：`try:` / `except:` 或 `except as e:` 捕获运行时错误；捕获后 `errmsg`/`errline` 变量可用，错误进 trace.errors；未捕获错误仍终止
  - **v1.2 运行时自由相机**：`camera.position = Vector3(x,y,z)` + `camera.look_at = Vector3(x,y,z)`（两者同时设才生效，逐帧驱动穿越运镜）；`camera.far/near/shadow_extent` 可设
  - **v1.2 真缩放**：`add_model("id", "model.gltf", scale=12)`——`target_height` 只用于取景不算真缩放
  - **v1.3 运行时属性校验**：`_update` 里 `camera.nope = 1` / `p.position.w = 3` 也当场报错（带拼写建议）；只有白名单内的属性和 x/y/z、r/g/b 轴可写
  - **v1.4 协程**：`yield_wait(sec)` 挂起函数体——本帧停在这，sec 秒后从下一句继续，一次性脚本跑完不再重跑。要"等2秒再做B"用它；"每3秒触发"用 `every(3)`。dt=0.1 下 yield_wait(0.3) 约在第4帧恢复（逐帧离散）
  - 数组/字典：`var a = [1,2,3]`、`persist cache = {}`；**v0.4 运行时可写**：`a[i] = x` / `cache["k"] = v` / `cache[k] = v`；`len(x) / has(d,k) / keys(d)`
  - v0.6 容器方法：`arr.append(x)` / `arr.pop_back()` / `arr.erase(i)` / `d.erase(k)` / `arr.clear()`（LRU/队列基础）
  - 字符串：`str(x)` 与 `"chunk_" + str(i)` 拼接（数字加法仍是数字）
  - **虚拟流送账本**（大世界题）：`stream_capacity(n)` / `stream_load(id,lod,bytes)` / `stream_unload(id)` / `stream_has(id)` / `stream_resident()` / `stream_used()` / `stream_rejects()` / `stream_loads()` / `stream_unloads()`（纯记账，trace 每帧带 stream 快照）
  - 用户函数：`func helper(a,b): return a+b`，编译期（用于 `_ready`）与 v0.5 运行时（`_update` 里调用）都支持；
    **运行时仅支持纯表达式函数**（函数体只有 `return expr`），多语句/while 的函数在 `_update` 里调用会报错；支持嵌套（深度≤16）
- **边界**：VM 不能动态增删实体（实体数量/形状编译期固定，只能改已有实体的 position/color/scale/rotation）；`stream_*` 是逻辑账本，不真实加载 tile。

## 验证工具（写完自己测）
```bash
./target/release/agxc your_game.agx                                  # 静态编译
./target/release/agxc --vm your_game.agx --frames 30 --dt 0.1 --input d  # 跑逻辑看 trace
./target/release/native-engine out.png your_game.agx 1.0 --frames 30 --input d  # 渲染验证
```

## 交付
把写好的 `.agx` 文件放到 `tests/game_exam/answers/` 下，文件名见你的考题 brief。
文件里用注释写明你的设计思路（哪些状态用 persist、怎么判定碰撞/得分）。
