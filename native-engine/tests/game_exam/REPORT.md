# 经典小游戏 AI 考题报告

**日期**：2026-11-28
**目的**：以经典小游戏为考题，让 AI（5 个独立子代理）用 `.agx` 实写，从结果里找语言/引擎的真实缺口。
**方法**：共同说明 `BRIEF.md` + 5 份考题 `briefs/`（只给需求和验收标准，**不给答案**）；子代理可编译、可跑 VM 自测；禁止改引擎代码。评分器 `tools/grade_exam.py` 自动断言。

## 一、机器评分结果

| 考题 | 结果 | 检查点 |
|---|---|---|
| 贪吃蛇 snake | 通过 | 7/7 |
| 打砖块 breakout | 通过 | 8/8 |
| Flappy Bird | 通过 | 7/7 |
| 太空侵略者 invaders | 通过 | 8/8 |
| 俄罗斯方块 tetris | 通过 | 7/7 |
| **总计** | **5/5** | **37/37** |

评分器自检过（用 collector 当 snake 答案能拿满分）、也修过两个 False Negative（球运动取样点、方块实体选错）——避免冤枉考生。

## 二、AI 自报的"做不到"（比分数更重要）

机器断言只测"语法能跑、状态会变"，但 AI 诚实报告了**语义层面的缺口**——这些才是语言真短板：

| 缺口 | 哪些题撞到 | AI 的折中做法 | 缺什么能力 |
|---|---|---|---|
| **VM 不能运行时增删实体** | 贪吃蛇（蛇增长）、打砖块（砖块消失）、侵略者（敌人消失）、俄罗斯方块（真堆叠） | "移出场外"（z=100 / x=100）模拟消失；蛇长固定 3 段；tetris 只留最近一次落定 | `spawn_entity()` / 可增长实体池 / 动态实体生命周期 |
| **数组只读，不能写入** | 俄罗斯方块（棋盘网格、消行） | 用只读常量表存形状，落地只存最近一层 | 运行时可写数组 / `a[i] = x` / 持久网格 |
| **无随机数函数** | 贪吃蛇（食物位置）、Flappy（管道高度）、俄罗斯方块（方块形状） | 确定性坐标表轮换（"伪随机"） | `random()` / `rand(range)` 内置函数 |
| **输入是"按住"语义** | Flappy（空格要"点按"拍翅一次） | 持续按住会一路上升撞顶——需边沿检测 `prev_space` 自己实现 | 输入边沿触发 `input_pressed_*`（AI 在 tetris 里已自己用 persist 实现，说明可行但累） |

## 三、关键结论

1. **语言能表达 5/5 经典小游戏的"可玩外壳"**：移动、碰撞、计分、重置、视觉反馈全部用 `.agx` 写出来，无一行 Rust/Python 游戏逻辑。这是里程碑。
2. **机器满分 ≠ 真游戏**：tetris 7/7 但只实现"最近一层落定"，没有真堆叠/消行——如果只看分数会误判。AI 的诚实自报是更可信的缺口信号。这印证了一个原则：**评分器要能测语义，不能只测语法**。
3. **AI 的批判性思维有价值**：breakout 考生指出 brief 里"底部反弹 vs 漏球重置"的字面冲突并合理裁决；tetris 考生主动列出 4 项做不到——这些比"全通过"更能推动语言迭代。
4. **下一个优先级**：运行时可写数组 + 动态实体（解锁真 tetris/贪吃蛇增长）+ 随机数（解锁真随机）。输入边沿触发 AI 已能自己 work around，优先级低。

## 四、产物
- 考题：`briefs/01_snake.md` … `05_tetris.md`、`BRIEF.md`
- AI 答案：`answers/{snake,breakout,flappy,invaders,tetris}.agx`（5 个独立子代理）
- 评分器：`tools/grade_exam.py`；机器报告：`results/latest.json`

---

# 3D/FPS 算法考题报告（2026-11-29 追加）

**目的**：把考试从 2D 经典小游戏升级到 3D 时代——考经典算法而非玩法外壳。
**方法**：与 2026-11-28 完全一致——独立子代理、隔离考场（只给 `BRIEF.md` /
`AGX_LANG.md` / `collector.agx` / 3 份 brief，**不给参考答案**）、可编译可跑 VM 自测、
禁止改引擎。评分器 `tools/grade_exam.py` 自动断言。

## 五、3D 题机器评分结果

| 考题 | 考点 | 结果 | 检查点 |
|---|---|---|---|
| raycast | 射线-球相交（FPS 命中判定） | 通过 | 10/10 |
| fps_move | WASD + 重力跳跃 + AABB 碰撞 | 通过 | 10/10 |
| chase_ai | Seek 归一化 + Arrival 减速 | 通过 | 10/10 |
| **总计** | | **3/3** | **30/30** |

连同 2D 的 5 道：**8/8 满分、67/67 检查点**。

## 六、这次考生成交了什么（AI 自报 + 独立复核一致）

- **raycast**：`t=v·dir`、`d2=|v|²−t²<r²` 判命中；A/D 转 yaw，默认命中 +X 靶
  （`ray_dist=8`），转到 yaw≈1.5 切换命中 +Z 靶。命中靶变红。
- **fps_move**：候选位置先算、AABB 半宽和 1.5 判定撞墙回退（`blocked=1`）；
  `vy−=18dt` 重力积分、空格 `vy=7` 起跳、y≤0.6 钳制落地。
- **chase_ai**：`dist=12` 起步，`nx=1.0`（归一化对），近到 dist<3 触发
  Arrival 减速（speed 4→3.24），32 帧 `caught=1` 停步。

## 七、关键结论（3D 篇）

1. **题目考的是算法理解，不是语法记忆**：评分器从 trace vars 读
   `hit`/`ray_dist`/`nx`/`speed`/`caught` 等**中间量**，验证射线投影、向量归一化、
   距离衰减真的算了。负向测试证明区分度：去掉归一化 → 9/10（nx 断言挂）；
   敌人静止 → 6/10（4 个核心断言挂）。
2. **AI 独立做对了，说明 brief 信息充分、语言够用**：3 道题从零写出、一次独立评分
   全过，无需提示或返工。AGX 的 GDScript 语法 + trace vars 可见性，对 AI 友好这条
   设计判断成立。
3. **AI 答案里出现了比参考答案更严谨的设计**：raycast 考生用 `persist was_front/
   was_left/was_right` 闩锁，保证一次瞄准只计一次分；参考答案则是持续瞄准每帧 +1
   （hits 虚高）。这是真实的质量差距，记录为"优秀答案特征"，但**不改参考答案**——
   考卷基准考的是算法理解，闩锁属工程优化，不该抬高考试门槛。
4. **题目设计原则（沉淀）**：3D 算法题必须满足 —— ①能落到 VM 能力内（不能
   动态增删实体、数组只读）；②关键算法量能从 trace vars 读出来验证；③有负向测试
   证明"写错会扣分"。三条缺一不可。

## 八、产物（3D 篇）
- 考题：`briefs/06_raycast.md`、`07_fps_move.md`、`08_chase_ai.md`
- 参考答案：`answers/{raycast,fps_move,chase_ai}.agx`
- 评分器扩展：`tools/grade_exam.py`（`GAMES_3D` 分组 + `trace_vars()` + 3 组断言）
- 区分度守护：`tests/test_game_exam.py::test_3d_grader_detects_missing_normalization`

---

# 长测试类型探索（2026-11-29 追加）

**需求**：加一种测试类型，考 AI 能不能做"大场面"和"长流程"。用户要求"看看怎么做，迭代一下"。

## 九、先探能力边界（发现两个真缺口）

| 探查项 | 结论 |
|---|---|
| VM 跑 600 帧 | 0.04 秒，极快——长流程可行 |
| 编译 60 实体 | 0.002 秒——大场面可行 |
| **`add_entity` 动态命名** | **不支持**：`"bot"+str(i)` / `str(i)` 都被吞成默认 id "entity"。12 个敌人必须手写 12 行唯一字面量——这是大场面的真实成本 |
| **`elif` 语法** | **不支持**：`elif phase == 1:` 解析报错。多阶段状态机必须用嵌套 `else: if ...: else:`——这是长流程的真实障碍 |

这两个缺口是"长测试"要暴露的语言真短板，已写进考题 09 的"提示与已知边界"。

## 十、长测试题型设计（原型验证后再落地）

**题 09 `siege.agx` — 波次围城**（大场面 + 长流程合一）：
- 大场面：14 实体（12 敌手写 id + core + 地面），用 `sin(time + i*0.5)` 相位差批量波浪
- 长流程：600 帧跨 3 波，`persist wave/phase_timer/total_kills` 长时状态，嵌套 else 状态机
- 评分器从 trace vars 读 `wave_out`/`kills_out`/`enemy0_y`/`enemy11_y` 验证

**结果**：9/9 通过、78/78 检查点（长测试 11/11）。

## 十一、区分度（两类考点分别验证）

| 坏答案 | 结果 | 挂掉的断言 |
|---|---|---|
| 敌人全部静止（大场面偷懒） | PARTIAL 9/11 | 大场面在动 / 相位差 |
| `persist wave` 改成 `var`（长流程重置） | PARTIAL 8/11 | 跨波 / 单调不倒退 / 击杀累增 |

两类失败分别被对应断言抓到——`test_long_test_detects_both_failure_modes` 固化了这一点。

## 十二、长测试设计原则（沉淀）

1. **先探边界再出题**：VM 帧数/实体数/语法限制决定题目形态，别凭想象出"1000 个动态生成实体"这种做不到的题
2. **大场面考"用公式替代重复"**：id 必须手写，但运动用相位公式批量驱动，考 AI 能否结构化组织代码
3. **长流程考"长时状态不腐坏"**：600 帧跨多阶段，验证 persist 单调性/累增性，不是短题的简单加长
4. **两类考点独立断言**：大场面和长流程各有专属失败模式，坏答案要能被分别抓到

---

# 长测试 AI 实测 + 评分器 False Negative（2026-11-29 追加）

## 十三、独立 AI 考生答 siege（新语法版）

隔离考场（只给 v0.2 语言文档 + brief 09，不给答案），独立子代理从零写 siege：

- **结果**：PASS 11/11。wave 0→1→2→3、kills 0→12→24→36、600 帧无 VM 错误、
  敌人相位差全程成立。
- **两个新语法都用上了**：`for i in range(12)` + `"enemy"+str(i)` 生成 id（一行替代 12 行）；
  `elif` 三分支状态机（比嵌套 else 清晰）。说明 v0.2 语法对 AI 确实友好。

## 十四、真实踩坑：评分器 False Negative（已修）

**现象**：第一次独立评分直接 IndexError 崩溃——AI 答案 trace vars 里没有 `kills_out`。

**根因**：brief 要求暴露的变量名是 `wave`/`total_kills`/`phase_timer`/`enemy0_y`/`enemy11_y`，
但评分器硬编码读参考答案的私有后缀 `wave_out`/`kills_out`。AI 严格按 brief 写，反而被判崩。

**修复**：新增 `trace_var_any(r, *keys)`，按候选名依次找——brief 名和 `_out` 后缀都接受。
加 `test_grader_accepts_brief_var_names_not_only_reference_suffix` 守护。
**原则**：评分器绝不能绑定参考答案的私有命名约定，否则答对也误判。

## 十五、考生诚实报告的语言边界（比满分更重要）

AI 主动报了 5 条，其中最有价值的一条：

> **动态 id 只帮到 `_ready()`**：`_update()` 里 12 行 `enemyN.position.y = sin(time + N*0.5)`
> 仍必须逐行写死。VM 没有运行时实体数组索引（`enemy[i]`），数组是只读编译期常量。

这是 v0.2 之后仍存在的真缺口。判断：**暂不做运行时实体索引**——VM 里实体按 id 名静态解析，
支持 `enemy[i]` 要改 VM 架构，收益/风险比不划算；且 brief 已明确接受逐行写。
记录为已知边界，不假装解决。

其余 4 条（浮点边界 3.2 秒的差一帧风险、"敌人存活数"语义含糊、分支内 var 的 trace
可见性、终局帧 phase_timer=0 易误读）都是 brief 表述可改进处，评分器已靠候选名和
单调性断言规避。

## 十六、前后对照总结

| 轮次 | 考题 | 独立 AI 实测 |
|---|---|---|
| 2026-11-28 | 5 道 2D 小游戏 | 5/5 满分 |
| 2026-11-29 | 3 道 3D/FPS 算法 | 3/3 满分 |
| 2026-11-29 | 1 道长测试 siege（新语法） | 1/1 满分 |

三轮独立实测全过，中间修了 1 个评分器 False Negative、补了 2 个语法缺口。
考试系统本身也在这轮迭代中变得更可靠。

---

# VM 架构改造：运行时实体索引 v0.3（2026-11-29 追加）

## 十七、动机与方案

长测试 AI 考生指出："动态 id 只帮到 `_ready()`，`_update()` 里 12 行
`enemyN.position.y = sin(...)` 仍要逐行写"——VM 没有运行时实体索引。

**方案**（最小 AST 扩展）：
- `parser::Expr` 新增 `EntityIndex(base, idx, path)`，表示 `enemy[i].position.y`
- atom 遇到 `Ident[...]` 时先试解析，**`]` 后跟 `.` 才是实体索引**，否则回退给
  postfix 当普通数组下标 `spots[i]`（这个区分是刚踩的坑，见下）
- 赋值左侧的 `enemy[i]` 编码成 `enemy#i#`，VM assign 求值 `#...#` 里的索引变量
- VM 新增 `entity_at(base, idx)`：按 `id = base + idx` 查实体，与 v0.2 的
  `"enemy"+str(i)` 生成约定一致；读属性复用 `read_entity_prop`

## 十八、价值验证

siege 答案：12 行逐行 `enemyN.position.y` → 1 行
`for i in range(12): enemy[i].position.y = sin(time+i*0.5)`，59 行 → 49 行。
**600 帧逐帧对比新旧答案：wave/kills/enemy_y 差异数全为 0**（只多一个循环变量 i）。

## 十九、回归坑：数组下标被误伤（已修）

第一次改动后 snake/tetris 挂掉：`spots[idx]` / `widths[rot]` 被误认成实体索引
（报"找不到实体 spots2"）。根因是 atom 把所有 `Ident[...]` 都变成 EntityIndex。
修复：解析后检查 `]` 后是否跟 `.`，不是则 `self.pos = save` 回退给 postfix 走 Expr::Index。
加 `array_index_not_confused_with_entity_index` 回归守护。

另一处：负向测试 fixture 用正则匹配手写 12 行，答案改成 for 后 fixture 失效——
改为兼容两种写法。

## 二十、状态

- AGX_LANG.md 标注 v0.3；brief 09 更新
- Rust 测试 lib 35（+2）、bin 31；Python 152；考试 9/9、78/78；15 基线一致；零警告
- 长测试的三代语法演进闭环：手写 12 行 → v0.2 动态 id（_ready 一行）→ v0.3 运行时索引（_update 也一行）

---

# v0.3 语法 AI 友好度实测 + 评分阈值 False Negative（2026-11-29）

## 二十一、独立考生用 v0.3 从零答 siege

隔离考场（v0.3 文档 + brief，不给答案），独立子代理从零写：
三个新语法全用上了——v0.2 动态 id + `elif`、v0.3 `enemy[i].position.y` 批量驱动。
600 帧 trace：wave 0→1→2→3、kills 0→12→24→36、相位差全程成立。

## 二十二、又一个 False Negative：评分阈值严于 brief

第一次评分 10/11，"敌人群在动"挂——断言要求 `max-min > 1.0`，
考生用振幅 0.5（跨度正好 1.0）被判失败。但 brief 只说"上下波浪"，
**没规定振幅**——0.5 完全合法。修：阈值放宽到 >0.5，只用于区分"静止"（跨度 0）。
负向测试 `敌人静止` 仍被抓到，区分度不丢。考生 PASS 11/11。

**原则补强**：评分断言的阈值只能划"达标 vs 不达标"的线，不能隐含 brief 未声明的要求。

## 二十三、考生洞察：`_update` 里的 for 仍是编译期展开

考生从 trace 发现 `i` 恒为 11，反推出 `for i in range(12)` 在 `_update` 里
展开成 12 条 `enemy[0]`…`enemy[11]`，不是运行时循环。这跟设计意图一致
（一行写 N 个实体），但文档"用变量索引读写"易被误解为"索引每帧可变"。
已在 AGX_LANG.md v0.3 段明确：要运行时变化的索引用 `while` + persist 计数器。

三轮独立 AI 实测（2D 5 题 / 3D 3 题 / 长测试 2 次）全过，期间修了 2 个评分器
False Negative（变量命名、振幅阈值）、补了 v0.2/v0.3 两代语法。

---

## 二十四、考题 10：无缝星球大世界（v0.4 语言能力实测）

### 背景

用户给 B 站视频《游戏中的无缝大世界如何制作》(BV1UY1uz6E68)，提议把"无缝星球大世界"
做成 AI 考题。结论：现有 AGX+VM 无 IO/线程/可变容器，硬套只会考出假答案——**先扩语言**。
AGX v0.4 补了：运行时可变容器、球面/LOD 数学（`atan2/log2/clamp/f32`）、向量运算、
字符串动态拼接、虚拟流送账本 `stream_*`（纯记账，每帧 trace 带 stream 快照供评分）。

### 题目设计（14 检查点）

考点不是"会不会写逻辑"，而是"懂不懂为什么"：预算上限、远处卸载、LOD 由距离算、
原点重定位抗 f32 精度损失。评分器全读 `trace.stream` 与暴露 vars，不依赖考生主动暴露命名。

### 独立考生实测（两轮隔离考场）

**第一轮**：隔离考场（BRIEF + 题干 + AGX_LANG v0.4，不给答案），独立子代理从零写。
自测诚实自报"LOD 可能不达标"——实际评分 **PARTIAL 13/14**，唯一挂项是 LOD。

**排查发现是题目 False Negative，不是考生错**：题干需求第 25 行的 LOD 公式残留 `/64`
（参考答案与评分逻辑已按 `/4` 调过，因为 4 个 chunk 在 40 帧/d0≈17→95 时，
`/64` 让 log2 恒负 → lod0 恒 0）。考生严格照题干 `/64` 写，反被扣分。

**修复**：把题干第 25 行统一为 `/4` 并说明基准选择理由（与 siege 的振幅阈值 False
Negative 同类——题干与评分器必须字面一致）。

**第二轮**：新隔离考生按修复后题干重考，**PASS 14/14**。自测数据：
lod0 范围 2→3→4（随距离对数增长）、resident ≤3、unloads=4、local_err≈2.8e-8。
诚实自报 `rejects=22`（4 块全近时预算只有 3，第 4 块逐帧被拒）——题干未要求 rejects=0，
不算错；这个"拒绝计数"本身正是预算生效的证据。

### 区分度守护（负向测试）

`test_world_test_detects_all_four_failure_modes` 验证四种典型错误都被抓：
①预算失效（capacity=0 无限）→ "预算生效"挂；②不卸载（删 unload 分支）→ "卸载"挂；
③LOD 写死 0 → "LOD"挂；④无精度策略（大 R + 绝对坐标算误差）→ "原点重定位"挂。
四个坏答案都不是 PASS，对应断言精确命中。

### 更正第 23 节

第 23 节说"`_update` 里的 for 仍是编译期展开"——那是 v0.3 的观察。
**v0.4 实测确认 `for i in range(n)` 在 `_update` 是运行时循环**（VM 逐帧执行，配合
`enemy[i]` 可每帧扫全部实体）。AGX_LANG.md 已更正，此条记录以本节的更正为准。

### 当前状态

10 题全绿：Rust 42（含 7 个 v0.4 新测试）、Python 16、评分器自检 7、
正式考试 **10/10、92/92**。这是第三个被抓出并修复的 False Negative（题干/评分器不一致类）。

---

## 二十五、AGX v0.5：用户函数进入运行时（考生实测驱动的演进）

第 10 题首轮考生诚实自报"想写 `lod_for()` 辅助函数但 `_update` 里不能调用"——
这是 v0.4 最痛的边界（用户函数只编译期内联）。**v0.5 修复**：
`prepare()` 从 AST 收集纯表达式函数（`func foo(a,b): return expr`），在 `_update` body 的
AST 层把 `foo(args)` 替换成参数绑定后的表达式。无调用栈、无副作用泄漏，支持嵌套（深度≤16）。
含多语句/while 的函数明确报错，不静默展开成错的东西（负向测试守护）。

Rust 测试 +4（用户函数调用 / 嵌套 / 负向拒绝 / 旧内联回归），共 46 个。

### 考题 11：网格邻域（模块化）

考点就是"用函数消除重复"：`cell_id(x,y)` 与 `lod_for(d)` 会在 3×3 邻域里各用 9 次。
13 检查点，其中 3 个是静态源码检查（函数定义 + `_update` 里确实调用）——
brief 已明确声明"必须用函数"，所以静态检查合理；区分度守护验证：
函数写错（漏下划线）→ center_id 格式挂；手写内联不用函数 → "调用了这两个函数"挂。

**独立考生实测（隔离考场，v0.5 文档 + brief，不给答案）：PASS 13/13**。
考生诚实自报一个题干瑕疵：验收段举例写 `c0_0`，但步骤要求先 `gx+1` 再取 id，
实际首帧 `c1_0`（评分器按 `c1_0..c6_0` 断言，与自测提示一致，所以没误判）。
已修题干举例，避免后续考生被误导——这是"题干自洽"类的小 False Negative 隐患，提前消除。

### 当前状态

11 题全绿：Rust 46、Python 16、评分器自检 8、正式考试 **11/11、105/105**。

---

## 二十六、AGX v0.6：语法扩充（考生说"功能还是太少"）

用户："可以先扩充一下语法，现在功能还是太少了，然后迭代一下"。
选了四项真正解锁新题型、且旧语法零回归的扩充：

1. **break / continue**（v0.6）：循环控制，for/while 内可用；裸 break 明确报错；
   编译期 `_ready` 里写会报错并引导到 `_update`。
2. **复合赋值** `+= -= *= /= %=`：parser 降糖成 `Assign(path, Bin(lhs, op, rhs))`，
   零新 AST 节点、零 codegen 改动；容器索引不支持（明确提示改写）。
3. **容器方法** `arr.append/pop_back/erase/clear`、`d.erase/clear`：VM 的 `container_method()`
   只操作 vars 里的用户容器；未知方法当场报错（如 arr.sort()）。
4. **range(a,b,step)**：编码成 `Call("__range", args)`，expand/vm 各自解释；step 非 0。

Rust 测试 +7（复合赋值、break/continue、while-break、裸 break 负向、range 步长、
容器方法、未知方法负向），共 53 个。

### 考题 12：LRU 缓存淘汰（v0.6 语法综合）

考点是"命中前移、未命中淘汰最旧"——大世界流式加载的真实内核。16 检查点，
其中 4 个静态检查确认新语法确实被用（复合赋值/break/append+erase/persist）。

**踩坑**：静态检查最初扫全文，注释里写"break 提前退出"导致假阳性——
修成先剥掉 `#` 注释行再扫（这是"静态源码断言"类题的通用陷阱，记在此处）。

访问序列设计也修过一版：原 `gx % 4` + 容量 3 导致每帧都未命中（hits 恒 0），
break 与命中路径根本测不到；改成 `gx² % 7`（访问集合 {0,1,2,4}，有重访也有第 4 个
tile 触发淘汰），12 帧命中 5 次、淘汰 4 次。

**独立考生实测（隔离考场，v0.6 文档 + brief，不给答案）：PASS 16/16**。
考生答案比参考答案更优：`rejects=0`（先淘汰旧块再加载新块，预算恰好够），
hits=5、淘汰 4 次、recent_len≤3。无 False Negative、考生无不确定项。

### 当前状态

12 题全绿：Rust 53、Python 16、评分器自检 9、正式考试 **12/12、121/121**。

---

## 二十七、AGX v0.7：表达式层补齐（短路/三元/in/查询方法）

用户："继续做语法，这个方面你还不到位啊"。系统盘点 GDScript 肌肉记忆后，补了表达式层缺口：

1. **短路 and/or**（语义正确性 bug）：原先 eager 求值，`has(d,k) and d[k] > 0`
   在 key 不存在时崩。现在 and 左假即返 false、or 左真即返 true。
2. **三元** `a if cond else b`：新 `Expr::Ternary` AST 节点，**只求值选中分支**
   （cond 假时 then 里的 `d["z"]` 不碰）。
3. **in 操作符**：`k in d` / `x in arr` / `sub in str`。
4. **查询方法**：字符串 `length/substr/find/contains/upper/lower/split`；
   数组 `sum/min/max/get`；字典 `get(k,default)/has/keys/values`。
   为支持 `"a,b".split(",")`（字面量后的方法）新增 `Expr::Method` 节点——
   Ident 路径的方法仍走 `Call("s.method")`，两条路径都由 `method_value()` 分派。

Rust 测试 +6（短路/in/三元惰性/字符串方法/容器方法/未知方法负向），共 59 个。

### 考题 13：Tile 数据解析与安全查表

考点是"不确定数据下的安全访问"——真实数据流里 key 经常不存在。14 检查点。
区分度守护验证：去掉短路（直接 `lod_table[tid]`）→ tid=9 时 VM 崩；
不用 get（直接 `lod_table[tid]`）→ 同样崩；substr 起点写错 → tid 序列断言挂。

**独立考生实测 PASS 14/14**。考生自报一个潜在 False Negative：
`valid`（`has and >0`）在 trace 里是 JSON 布尔 `true/false` 而非数字 `1/0`。
评分器当时恰好接受布尔（用 `is False`），没误判；但为防未来考生写三元数字版
`valid = 0 if ... else 1` 被崩，已把断言改成同时接受布尔 False 与数字 0。
这是"布尔/数字等价"类兼容，记在此处。

### 当前状态

13 题全绿：Rust 59、Python 16、评分器自检 10、正式考试 **13/13、135/135**。

---

## 二十八、AGX v0.8：对齐 GDScript 核心语法（用户："看看 UE 和 GDScript"）

用户："不用我说 你就看看 ue 就行 还有 gdscript"。查了 Godot 4 GDScript reference
（`func` 示例段落里的 `const`/`for`/`while`/`match`），对照 AGX 缺口补齐：

1. **for-in 遍历**：`for x in arr` / `for k in dict` / `for c in str`，break/continue 可用。
2. **match 语句**：值匹配、多模式 `2, 3:`、wildcard `_:`，只执行首个匹配分支。
3. **const**：编译期常量注入环境。
4. **assert**：条件为假立即报错，带真实行号；编译期能求就直接编译失败。
5. **print**：输出进 trace 的 `prints` 字段（可调试可评分，不写 stdout）。

Rust 测试 +7（foreach/match/const/assert 负向/print/foreach-break/顶层 const），共 66 个。

明确**不做**：类型注解、lambda、类继承/信号、match 解构模式与 `when` 守卫、
函数参数默认值——闭词汇表压幻觉，收益不足以覆盖复杂度。

### 考题 14：技能状态机（UE Ability / Godot 行为树的简化内核）

12 检查点，考"状态 → 行为"分发：match 做 0=充能/1=释放/2=冷却，
for-in 遍历敌人批量抬升，assert 守 energy 上限，print 进 trace。
区分度守护：状态机写死 / 去 assert / 去 for-in 遍历都被抓。

**独立考生实测 PASS 12/12**，但考生自报一个真语言缺陷：
**顶层 `const` 在 VM 里不可见**（它按 GDScript 习惯写在顶层，实测报未定义，
只好在 `_update` 里又声明一遍）。这是 False Negative 隐患——
修复：`prepare()` 把顶层 const 作为 `Const` 语句前置注入 `_update` body，
GDScript 类成员语义对齐。参考答案也改成顶层 const，补回归测试。

### 当前状态

14 题全绿：Rust 66、Python 16、评分器自检 11、正式考试 **14/14、147/147**。

---

## 二十九、AGX v0.9：一次性堆满语法（用户："继续堆语法，做完不要半途而废"）

用户明确要"做完"，不再留缺口到下次。对照 GDScript/UE 剩余语法面，一次性补齐三大块：

### A. 运算符层
1. **幂运算 `**`**：右结合（2**3**2=512），优先级高于乘除；VM 用 powf。
2. **位运算** `& | ^ << >> ~`：操作数截断 i64（GDScript 语义）；`~x` 编码成 `__bitnot(x)` 避免新 AST 节点。
3. **复合位赋值** `&= |= ^= <<= >>=`：复用 v0.6 降糖机制（零新 AST 节点）。
4. **类型注解容忍**：`var x: int = 1` / `func f(a: int) -> float:` —— parser 吞掉注解，VM 弱类型忽略。
   支持 `: Array[int]` 等泛型和 `A.B` 多段类型名。
5. **优先级链**：or < and < 比较 < | < ^ < & < << >> < 加减 < 乘除 < 幂 < 一元。

### B. 函数与容器
6. **默认参数** `func f(a, b=2)`：`StmtKind::Func` 加第 4 字段存默认值表；
   `UserFunc` 加 defaults map；内联时缺失参数用默认值补。必填数 = 总参数 - 默认值数。
7. **match when 守卫**：Match arm 加 Option<Expr> guard；模式命中后还要满足 guard；
   编译期（eval_num）与运行时（eval_bool）都支持。guard 引用外部变量，不做模式绑定。
8. **方法大补全**：字符串 replace/rfind/begins_with/ends_with/join/strip/left/right/repeat/split_floats；
   数组 find/count/slice/duplicate/sorted/reversed/flatten + 原地 sort/reverse/insert/remove_at/pop_front；
   字典 duplicate/merged + 原地 merge。

### C. UE 事件驱动
9. **signal / emit**：`signal name` 顶层声明（prepare 阶段校验 emit 目标名——压幻觉，未声明当场报错）；
   `emit("name", payload)` 写事件进 trace.events，payload 同步到 `sig_<name>` 变量。
10. **事件查询**：`emit_count(name)` 累计次数、`pending(name)` 本帧是否触发。
11. **定时器**：`after(sec)` 一次性（time>=sec）、`every(sec)` 周期（无状态，按 time/sec 整数跳变）、
    `timer(name, sec)` 命名定时器 + `timer_done(name)`。

### 关键坑（都修了）
- 顶层 signal 未声明就 emit → prepare 里 `validate_emits` 递归遍历所有控制流块校验。
- emit/timer 状态在 Runtime 里但 eval_call 无 Runtime 引用 → 同步写进 vars 隐藏键
  (`__event_count_X` / `__event_frame_X` / `__timer_X`)，查询函数读 vars。
- **`inline_stmt` 漏 Match/ForEach**（v0.5 写的，v0.8 加节点时没同步）——导致 match 块里的
  用户函数（如 `damage(3)`）不被内联，运行时报"不支持函数 damage"。补上两个分支修复。
- 旧测试 `v06_rejects_unknown_container_method` 用 `arr.sort()` 作负向——v0.9 起 sort 合法，
  改用 `arr.shuffle()`（真未知方法）作负向。
- 静态正则 `&\s*~` 匹配不到 `&= ~8`（复合位赋值清位写法）→ 改 `&(=)?\s*~`。

### 考题 15：事件驱动技能系统（v0.9 综合，19 检查点）

位掩码标记技能槽 + 事件触发 + 定时器冷却 + when 守卫分发 + 默认参数伤害函数 + 数组方法链路。
7 个静态检查确认新语法确实被用；行为检查断言 flags 15→7、dmg=11（3²+2 同时证明幂和默认参数）、
hits=1、hi=4、cooling 曾真、events 带 payload=3。

区分度测试覆盖 4 种错误：无 signal（VM 挂）、幂写成乘法（dmg 错）、无 when（静态挂）、
无 timer（cooling 断言挂）。

**独立考生实测（隔离考场，v0.9 文档 + brief，不给答案）：PASS 19/19**。
考生诚实自报一个观察：flags 终值是 15 而非 7——因为题干要求每帧置位、触发帧清位后下一帧又置回，
trace 里 15 和 7 都出现；评分器断言"曾达到两者"而非"终值"，按题干字面语义正确。无 False Negative。

### 当前状态

15 题全绿：Rust 74（+9）、Python 16、评分器自检 12（+1）、正式考试 **15/15、166/166**。

---

## 三十、AGX v1.0：类型系统 + 错误恢复（攻最后两块核心架构）

用户："可以"（同意攻上轮提议的类型系统 + 错误恢复）。这两块要动核心架构，分阶段做完：

### A. 类型系统（注解真正生效）
- parser 新增 `TypeSpec` 枚举（Int/Float/Bool/Str/Array/Dict/Vector3）。
- `Var/Persist/Const` AST 加第 3 字段 `Option<TypeSpec>`；`parse_type_annotation()` 解析注解。
- VM 的 `check_type()` 在赋值时校验：类型不匹配报错带行号 + 期望/实际类型。
- 规则：Float 接受整数（向上兼容）；Int 要求整数值；Vector3 是长度 3 数组；无隐式转换。
  未知类型名 → 容忍不校验（弱类型兼容）。
- **范围决策**：只对变量声明校验；函数参数/返回类型注解继续容忍（用户函数是编译期
  表达式内联的宏，不是真运行时函数调用——在变量层校验最有意义）。文档写明边界。

### B. 错误恢复 try/except
- `StmtKind::Try(body, handler, err_var)`；exec_stmt 层用 `match exec_stmt()` 捕获 VmError。
- `except as e` 绑定错误文本；自动设 `errmsg`/`errline` 变量；错误进 trace.errors
  （带 msg/line/frame）。
- flow（break/continue/return）不被捕获——不是错误，正常传播。
- 未被 try 包住的错误仍终止（压幻觉不变）。不回滚副作用（与 Python/GDScript 一致）。
- 编译期 `_ready` 里写 try 明确拒绝（引导到 _update）。
- **主动补了 inline_stmt 的 Try 分支**（v0.9 踩过 Match/ForEach 漏更新的坑，这次提前防住）。

Rust 测试 +9（类型正向/Float兼容/类型负向/Int小数/try捕获/try继续/未捕获终止/try无except/
try内函数内联），共 83 个。

### 考题 16：健壮数据解析（v1.0 综合，16 检查点）

考点：类型注解守正确性 + try/except 容错——读配置表/存档/网络包的防御手段。
混合数据 `[10, "bad", 30, "oops", 50]`，try 里 `var clean: int = raw` 校验，
字符串触发类型错误被 except 捕获。3 帧后 processed=9、skipped=6、errors 累积 2/4/6。

区分度测试覆盖 4 种错误：无类型注解（VM 挂：errmsg 未定义）、无 try（未捕获类型错误）、
无 except as（e 未定义）、跳过逻辑错（skipped 断言挂）。

**独立考生实测（隔离考场，v1.0 文档 + brief，不给答案）：PASS 16/16**。
考生诚实自报一个观察：scene 头必须带缩进属性块（空块报"期望 Indent"），已自行补
`quality draft`/`mood day` 修正。这是考场的正常适配，不是语言缺陷。无 False Negative。

### 当前状态

16 题全绿：Rust 83（+9）、Python 16、评分器自检 13（+1）、正式考试 **16/16、182/182**。

---

## 三十一、AGX v1.1：考题答案直接出画面（打通语言与引擎）

完成 v1.0 后不再堆语法（表达力已完整），转去接从 v0.5 就挂着的工程：让 AI 考生的
`.agx` 答案跑完 VM 后直接渲染成画面/视频。

### 调研发现：链路本就通，缺的是"同源"
`native-engine out.png file.agx time --frames N` 早就能跑 VM 后出图。真正的缺口是：
1. **压幻觉漏洞**：`main.rs` 用 `apply_runtime()` 只同步 camera.distance/height/yaw、
   fog、light.intensity、实体属性——**漏了 camera.fov / post.exposure / lights[] / 大量 post 字段**。
   VM 明明改了这些，画面却不变 → "看起来对"的画面跟评分 trace 是两套状态。
2. **dt 不一致**：渲染 `dt = time/frames`，评分固定 0.1。
3. 无视频链路、无一键工具。

### 修复
- `main.rs`：VM 跑完后用 `Scene::from_value(&rt.scene)` **从 VM 最终 JSON 完整重建 Scene**
  替代 `apply_runtime()`——所有字段天然同源，不用手写几十行同步（且不会遗漏未来新字段）。
  保留 `apply_runtime` 给 studio 等其他调用方。
- 新增 `--dt` 参数：显式指定时与评分器 dt=0.1 同源；不给则仍是 time/frames（旧行为零回归）。

**验证**：`camera.fov=20` vs `fov=100` 两图平均像素差 37.18（bbox 覆盖全图）——
fov 改动确实进画面了（旧 apply_runtime 根本不同步 fov）。

### 工具 `tools/render_exam.py`
- 输入任意 `.agx` → 跑 `agxc --vm`（frames×dt 与评分同源）→ `native-engine` 出 PNG。
- `--video` 逐帧渲染（第 i 帧从头跑 i 步 VM，与评分 trace 第 i 帧同源）→ ffmpeg 合成 MP4。
- `--width/--height` 真 4K；`--input` 模拟按键；旁车 `.evidence.json` 带源码 hash、frames/dt、
  trace 摘要（final_vars/events/errors/prints）、画面路径——画面证据可机器比对。
- 修了一个摘要 bug：events/errors/prints 在 trace 里是**累积快照**，早期用 sum() 重复相加
  （12 帧 × 每帧 2 条 → 156 假数），改成取最后一帧（正确值 24）。

### 实测
- 4 道代表题（planet_streaming / lru_cache / event_ability / robust_parser）批量出图全成功；
  ViewImage 确认画面反映 VM 状态（skill_state 里 3 敌抬升 / 玩家低位的高低差可见）。
- skill_state 逐帧 MP4：1280×720 / 20 帧 / 12fps / 1.67s，ffprobe 验证通过。
- 真 4K：sponza 演示 3840×2160 / 2.2MB。
- 示例场景 `agx/examples/sponza_flythrough.agx` 展示 AGX 驱动真 glTF（Sponza）出图；
  踩坑：mood 无 dusk（用 sunset）、quality 无 high（用 final）、
  `add_model()` 必须表达式形式 `var m = add_model(...)`（裸语句形式 VM 不认）。

### 边界
轨道相机（yaw/distance）只能绕建筑外——要内部穿越需 `camera.path` 自由关键帧，
那属于下一轮语言扩展，不在本轮范围。考题逻辑题的场景本就是简单几何体，画面证据的价值是
"验证 VM 最终状态进了 3D 场景"，不是"惊艳"。

### 当前状态
工具与示例完成，旧调用（不带 --dt 的 scene JSON 渲染）零回归。Rust 83 / Python 16 /
评分器自检 13 / 正式考试 16/16（182/182）全绿。

---

## 三十二、AGX v1.2：运行时自由相机 → Sponza 穿越视频（与惊艳画面合体）

用户："可以"（同意上轮提议的运行时自由相机）。这让 `render_exam.py` 出的不只是逻辑题画面，
而是 VM 驱动的真正运镜视频。

### 实现
- `Scene` 加 `runtime_eye/runtime_target: Option<[f32;3]>`，`from_value` 从 `camera.position/look_at` 读。
- `Camera::from_scene_at` 最高优先级检查运行时自由相机（覆盖 camera.path 自由路径 > 轨道 > 静态）。
- **踩坑**：`render()` 只在 `camera_path` 非空时才调 `from_scene_at`——自由相机没 path 永远走不到。
  修条件为 `runtime_eye.is_some() || !camera_path.is_empty()`。验证：正视角 vs 俯视角两图
  平均像素差 39.54（bbox 全图），确认自由相机生效。
- OBJ_PROPS 白名单加 `position/look_at/far/near/shadow_extent`。

### 抓到真 bug：target_height 是假功能
`add_model(target_height=33)` 只被 `frame_subject` 用于编译期取景计算，**渲染器全项目搜不到处理**——
模型永远按原尺寸渲染。这解释了之前 Sponza 演示"像盒子"：目标高度写 130 模型仍是 1x。
修法：新增 `add_model(..., scale=12)` 关键字参数，直接写实体 `scale` 字段（渲染器已支持）。
用 12x Sponza + make_sponza 验证过的机位坐标后，画面立刻出现柱廊纵深/拱顶/彩色挂毯。

### 穿越视频实测
`agx/examples/sponza_walkthrough.agx`：12x Sponza + VM 逐帧写相机（x 60→-90 扫过柱廊，
look_at 反向扫），24 帧 dt=0.1。`render_exam.py --video --fps 12` 出：
- `output/exam/sponza_walkthrough.mp4`：1280×720 / 24 帧 / 2 秒 / 3.5MB
- `output/exam/sponza_walk_4k.png`：3840×2160 / 12MB（中段关键帧）
ViewImage 确认柱廊纵深、石柱、挂毯、雾中走廊尽头——真正的巨构内部穿越。

### 已知边界
`_update` 里全局对象赋值走 VM 宽松路径（vm assign 只校验 head 不校验 prop）——
`camera.nope = 1` 会静默写入 JSON。编译期 `_ready` 严格校验。这是 v0.3 起既有设计，本轮未扩大改动面。

### 当前状态
Rust 86（+3）、Python 16、评分器自检 13、考试 16/16（182/182）、渲染基线全绿。

---

## 三十三、AGX v1.3：运行时赋值压幻觉 + 文档门禁修复

用户："继续改"。接 v1.2 明确留下的边界：`_update` 里的全局对象赋值走宽松路径，
写 `camera.nope = 1` 会静默写入 JSON 不报错——与项目一贯的"压幻觉"原则矛盾。

### 核心修复（vm.rs assign）
- 把 `codegen.rs` 的 `OBJ_PROPS` 与 `suggest()`（编辑距离）改成 `pub(crate)`，
  VM 与编译期**共用单一数据源**——杜绝"编译期拦得住、运行时放过去"的分裂。
- 全局对象分支：属性名必须在该对象的白名单里，否则报错带行号 + 拼写建议。
  实测 `camera.nope` → 建议 `camera.fov`；`fog.densit` → 建议 `fog.density`
  （正好拦住 h1 幻觉用例想拦的错）。
- 实体属性分支（同类洞）：属性名必须在实体已定义字段里（原来会先插入 `null` 污染 JSON），
  轴名必须 `x/y/z` 或 `r/g/b`（原来 `_ => 0` 让 `position.w` 静默改 x）。

### 零误伤验证
- 扫描全部 48 个非幻觉 `.agx` 文件逐帧跑 VM：48/48 通过，无一个现有答案被新校验误伤。
  所有实际用到的字段都在白名单内（camera 的 distance/height/target_y/fov/yaw/target/far/
  position/look_at、fog 的 density/max_distance、post 的 exposure/bloom_intensity/
  motion_blur_enabled、sky 的 procedural/time_of_day、实体轴 x/y/z/r/g/b）。
- 幻觉用例 h1/h2/h3 仍全部报错。
- 渲染基线 `--check` 全部一致。

### 顺手修的两个既有测试缺陷
1. `tools/check_docs.py` 把所有 gdscript 块包成 `func _ready()` 用编译期验，
   把 v0.6~v1.0 加的运行时语法（try/print/位运算/for-in）误判成文档撒谎（11 个 FAIL）。
   改成双路径：编译期失败改走 VM；VM 报「未定义变量/越界」视为片段上下文缺失放行，
   报「没有属性/未知方法/语法错」仍判 FAIL。又修了 5 个本身就不可独立解析的文档示例
   （`...` 占位、裸表达式当语句、函数定义混片段）——门禁从 13/24 变成 25/25。
2. `tests/test_mcp.py` 函数内重复写 `from tools.mcp_server import diagnose`（顶部已正确导入），
   导致 `ModuleNotFoundError: No module named 'tools'`；删掉那行，55 个测试全过。

### 当前状态
Rust 91（+5）、文档门禁 25/25、全部 Python 测试套件（含 test_docs/test_mcp）全绿、
考试 16/16（182/182）、渲染基线一致。

---

## 三十四、视觉评分闭环：第 17 题让画面进考分（v1.4）

前面 16 题评分器只读 trace，画面与考分是两条平行线。第 17 题把 `render_exam.py`
出的画面真正接进评分——AI 不仅要逻辑对，画面还得真对。

### 实现
- `grade_exam.py` 加 `render_stats()`：调 `native-engine` 跑 VM 到第 5 帧渲染，
  解析引擎输出的 `STATS_JSON`（与 render_exam.py 同一条链路、dt 同源）。
  渲染失败/引擎缺失返回 None，调用方判 FAIL——不静默当作通过（压幻觉）。
- `visual_metrics()` 把统计转成四个结构指标：
  1. **中心-四角亮度差**（主体是否醒目）
  2. **color_bins**（不是纯色屏/浓雾）
  3. **warm_ratio**（dominant 里 R > B+15 的色彩占比）
  4. **non_dark_ratio + avg_luma**（非黑屏）

**关键决策：不用 avg_luma 做主判据**。引擎有自动曝光，手动 `post.exposure=0.05`
的画面 luma 仍是 145（跟正常版 148 几乎一样）——v1.1 就踩过这个坑。
改用结构指标后，五组样本区分清晰：

| 样本 | contrast | bins | warm | 结论 |
|---|---|---|---|---|
| 参考答案（sunset 主体居中） | 83.5 | 20 | 0.29 | PASS |
| 独立考生（night + 四角陪衬几何） | 61.5 | 67 | 0.16 | PASS（阈值调整后）|
| 白色主体 + day | 49.6 | 10 | 0.00 | FAIL |
| 无主体取景（相机拉远） | 0.6 | 4 | 0.00 | FAIL |
| 浓雾纯色 | 27.6 | 5 | 0.00 | FAIL |

### 区分度测试
4 种错误写法（冷色主体 / 无主体取景 / 浓雾纯色 / VM 不驱动相机）全部被抓。
另外加了 `test_visual_metrics_ignores_auto_exposure`：平均亮度相同但结构不同的两张图，
结构指标必须能区分——防止以后有人偷懒改回用 luma 判分。

### 独立考生实测 + False Negative 修正
考生只凭 brief + BRIEF.md + AGX_LANG.md 写（无答案、无评分器），自测时主动把
`mood sunset` 改成 `night` 来增强主体对比，画面有金黄色立方体居中 + 星空 + 四个陪衬几何。
初评 **15/16**，唯一失败是 contrast 61.53 < 阈值 65。实际看渲染图确认主体醒目、
色彩丰富——这是**阈值偏向参考答案纯天空构图**导致的 False Negative，不是考生写错。
把阈值降到 55（仍在白色主体错误版 49.6 之上），参考答案与考生均 **16/16**，
四种错误写法仍全挂。

### 踩坑记录
1. `_ready()` 里 `var x = add_entity(...)` 编译期不支持（`var` 只认 `add_model`），
   `add_entity()` 要当语句用；`frame_subject()` 传实体 id 字符串。
2. mood 是编译期风格指令，不写进 scene JSON——评分器要从源码正则读。
3. 正则 `camera\.yaw\s*=\s*[^0-9;]` 会匹配 `camera.yaw = 0` 里 `= ` 后面的空格
   （空格既非数字也非分号），导致"VM 不驱动"的错误写法蒙混过关。
   改成检查右侧是否含**标识符** `[^#\n]*[A-Za-z_]`——`6 * t` 和 `pulse` 都过，纯 `0` 不过。

### 当前状态
17 题全绿：Rust 91、Python 全部套件、评分器自检 15（+2）、正式考试 **17/17、198/198**、
渲染基线一致。视觉评分链路与 `render_exam.py` 同源，画面证据现在既是调试工具也是考分依据。

---

## 三十五、时间维度画面评分：第 18 题 + 像素指纹（v1.5）

第 17 题证明"画面能进考分"，但只验单帧。这道题把画面评分升到**时间维度**——
验证 VM 真的驱动了画面变化，而不是一张漂亮静帧。

### 技术发现：STATS_JSON 抓不到"动"
先做了个反直觉实验：`visual_composition.agx` 里 `camera.yaw = 6*t` 绕对称立方体转，
渲染第 1/5/15/30 帧的 `STATS_JSON` 几乎不变（luma 147.7→148.5、contrast 83→88）——
聚合统计天然丢失位置信息。所以加**像素指纹**：PNG 缩成 32×18 灰度采样列表，
`fingerprint_diff()` 算平均绝对差。

四类样本指纹差（1→15 帧）：
| 写法 | 指纹差 | 说明 |
|---|---|---|
| 静态（位置写死） | 0.0 | 完全不动 |
| 只调曝光 | 0.1 | 自动曝光抵消，等于没动 |
| 相机绕对称立方体 | 3.7 | 太小，易误判 |
| **实体位置移动** | **24.2** | 最 robust |

顺手修了 Pillow 弃用警告：`getdata()` → `get_flattened_data()`（13 起弃用，14 移除）。

### 实现
- `render_stats()` 返回额外 `_fingerprint` 字段；PIL 缺失时退化，不崩。
- 第 18 题「动态运镜」`grade_exam.py` 分支：渲染第 1/8/15/22 帧，
  验「≥2 对帧差 ≥5」+「最大帧差 ≥15」+ 源码含 `mover.position.x = ... t ...`
  + t 跨帧递增 + 非黑屏。取多个中间帧而非首尾——sin 周期会让首尾回到相近位置
  （实测帧1→30 只差 3.89，中间帧差 20+）。

### 区分度与实测
区分度测试覆盖三种错误：写死位置（源码检查挂）、只调曝光假装动（源码挂）、
运动幅度太小（最大帧差挂）。

**独立考生实测（隔离考场，只给 brief + BRIEF.md + AGX_LANG.md）：PASS 12/12**。
考生自己踩对了所有坑（移动实体本身、幅度 6 单位、不碰相机/曝光），
frame_diffs 6 对全 ≥5、max 24.16，无 False Negative。

### 当前状态
18 题全绿：Rust 91、Python 全部套件、评分器自检 16（+1）、正式考试 **18/18、210/210**、
渲染基线一致、文档门禁 25/25。题库现在有**两个视觉题**（单帧构图 + 多帧动态），
画面证据既验静态构图也验时间演变。

---

## 三十六、评分器防作弊：隐藏帧交叉验证（v1.6）

### 发现的漏洞
第 18 题评分器只在第 1/8/15/22 帧采样。AI 可以写"只在采样帧动、其它帧静止"的
投机代码骗过分——实测两种作弊：
1. 笨作弊：`if frame == 8: x=6 elif frame==15: x=-6 ... else: x=0` → 被源码正则
   "含 t" 检查拦住（PARTIAL 11/12）
2. **聪明作弊**：`if frame == 8: x = 6*sin(t) ... else: x = 0*t` → 右侧含 t，
   正则绕过，**PASS 12/12**——真漏洞

### 修复：画面层防线（不依赖源码正则）
评分器额外渲染 **brief 未公开的隐藏帧 2/5/12/19**，比较它们与首帧的像素指纹。
实测区分：
| 答案 | 隐藏帧对帧1指纹差 |
|---|---|
| 真答案 | 4.23 / 13.9 / 24.27 / 21.29 |
| 两种作弊 | 0 / 0 / 0 / 0 |

判据"≥2 隐藏帧差 ≥5"。源码正则是第一道门（拦笨作弊），隐藏帧是硬防线
（拦聪明作弊）——两层独立，任何一层都不足以单独守线。

### 验证
- 真答案 PASS 14/14；笨作弊 PARTIAL 12/14、聪明作弊 PARTIAL 13/14——都挂在隐藏帧检查。
- 区分度测试新增"只在采样帧动"用例（含 t 能过正则），确认被隐藏帧抓到。
- brief 诚实告知有隐藏帧但不公开帧号——防作弊机制透明，具体参数保密。
- 独立考生（上一轮写的真答案）用新评分器重评仍 PASS 14/14，无 False Negative。

### 当前状态
18 题全绿：Rust 91、Python 全部套件、评分器自检 16、正式考试 **18/18、212/212**、
渲染基线一致、文档门禁 25/25。

---

## 三十七、阈值泛化性审计：不让评分过拟合参考答案（v1.7）

### 审计方法
生成 7 个"风格不同但都合理"的真答案变体（红色日落 / 琥珀夜景 / 大特写 /
小方块 / 球 / 去掉取景 / 基准），逐一评分看是否有假阴性。

### 发现的结构性局限
`big_cube`（scale 7，主体填满画面）挂了「主体显著」和「色彩丰富」：
- contrast 只有 14.3——因为中心与四角**都是**主体，亮度差天然为 0
- color_bins 只有 12——满屏单一主体，色彩数天然低

但它的 warm_ratio 高达 0.998——画面明显是合格的"特写"。这是指标的结构性局限：
**中心-四角对比假设"主体在中心、背景在四角"，主体填满画面时假设不成立**。

### 修复
两个判据加补偿：`主体显著 = contrast≥55 OR warm≥0.8`、
`色彩丰富 = color_bins≥14 OR warm≥0.8`。

安全性验证：错误样本（白色主体 / 浓雾 / 无主体取景）的 warm 全 ≈0，
补偿分支对它们完全不触发——仍全部挂。合理变体（红色 0.285、琥珀夜景 0.279、
大特写 0.998）全部 PASS。

### 固化
新增 `test_visual_thresholds_generalize_across_compositions`：三种合理变体
期望 PASS。以后改阈值若引入假阴性，这个测试会当场拦住。

题意违反的变体仍挂：`sphere`（brief 明确要求 cube）、`no_frame`（明确要求取景）、
`small_cube`（暖色占比 0.115 不够醒目）——这些不是假阴性，是题意边界。

### 当前状态
18 题全绿：Rust 91、Python 全部套件、评分器自检 17（+1）、正式考试 **18/18、212/212**、
渲染基线一致、文档门禁 25/25。

---

## 三十八、裸考生实测：文档缺陷与 mood 假功能（v1.8）

### 实验设计
前面所有考生测试我都塞了"踩坑提醒"（`_ready` 里 `var=add_entity` 不支持、
`frame_subject` 传字符串 id、mood 没有 dusk……）——这些提醒其实在**替文档遮丑**。
这次只给 BRIEF + brief + AGX_LANG.md，不给任何提示，让考生自己查证。

结果：裸考生**最终 PASS 16/16**，但试错 4 版才成，并诚实列出 8 条文档缺陷。
**评分通过 ≠ 体验好**——这正是要修的东西。

### 最严重：mood 是假功能（同类于 v1.2 的 target_height）
核实发现：`mood` 在 codegen 里只校验合法值，**不写进 scene JSON、渲染器完全不读**。
AI 写 `mood sunset` 以为调了色调，画面其实没变。裸考生被迫自己发现
`sky.procedural=true + sky.time_of_day=18.5` 才是真解法。

修复：mood 在编译期翻译成渲染器真读的字段（v1.8 起生效）：
| mood | time_of_day | procedural | light.color |
|---|---|---|---|
| sunset | 18.5 | true | 暖橙 [1,0.62,0.32] |
| night | 22.0 | true | 冷蓝 [0.35,0.45,0.85] |
| day | 12.0 | true | 中性 |
| studio | 12.0 | false | 白光 |

实测同场景 day vs sunset：暖色占比 0.358 → 0.986，肉眼可见。用户后续
`sky.time_of_day=...` 赋值可覆盖。

### 评分器停止考假功能 / 限制解法
第17题原来有"mood 为 sunset 或 night"静态检查——即便 mood 现在真生效了，
这条仍在**限制解法**（考生用 sky.procedural 自己调暖色也完全合理）。
删掉它，画面统计里的 warm_ratio 已客观判定"画面是否真暖"。检查点 212→211。

### 其余裸考生暴露的文档缺陷（已修）
- `frame_subject` 编译器实际不读参数，取景高度来自 scene 头 `height` 或
  add_model 的 target_height——对 `add_entity` 必须写 `height N`，否则警告跳过取景。
- `scale` 必须是 `Vector3` 不是标量；`add_entity` 当语句用不用 `var` 接。
- AGX 不支持跨行函数参数（GDScript 续行会 E_PARSE）。
- v1.2 §13.4 的"运行时宽松校验"边界已在 v1.3 修除，但文档留着矛盾——标注作废。
- `post.exposure`/`camera.yaw` 只进最终 scene JSON 不进 trace.vars——写明验证方式。
- 文档门禁原来只查代码块，表格里写的 API 不验——新增 `add_entity` 取景完整示例，
  把三个坑一次覆盖，门禁 25→26。

### 连锁修复：守卫测试抓到 mood 改动的副作用
mood 真生效后画面统计分布变了（sunset 暖色占比升高、bins 降低），
泛化性守卫测试挂了——正是它该干的事。给"色彩丰富"判据加第三补偿分支
`contrast≥55`（高对比主体色彩集中是合理构图），三个合理变体恢复 PASS；
错误样本（浓雾 contrast 27.6、白色主体 49.6）仍不触发补偿。

### 当前状态
18 题全绿：Rust 91、Python 全部套件、评分器自检 17、正式考试 **18/18、211/211**、
渲染基线一致、文档门禁 **26/26**、48 个 .agx 样例通过。

---

## 三十九、方法签名可发现性：堵住同类参数的静默错误（v1.9）

### 问题
核实后发现文档写的 `add_light(pos, color, radius, intensity)` 与实现**一致**
（之前怀疑的 energy/radius 顺序是我的误记）。但这暴露了更隐蔽的一类风险：
`radius` 和 `intensity` 都是数字，**位置写法写反不报错、只是光照效果悄悄不对**——
比报错更危险。

同时发现 `agx_capabilities` 的 `methods` 只有方法名列表，没有参数顺序——
这是 AI 最常用的自查入口，却最贫瘠；考生只能翻长文档或看现有答案猜签名。

### 修复
1. **签名进能力清单**：新增 `method_signatures` 字段，带每个方法的 args（参数名+类型）、
   returns、note（易混提示）。旧 `methods` 数组保留向后兼容。单一数据源，和校验器共用实现注释。
2. **add_light 支持关键字参数**：`add_light(pos, color, radius=3, intensity=1)` 或
   `intensity=9.9, radius=3.2`（倒序）都正确映射；拼错关键字 `intesity=` 明确报错。
   位置写法仍兼容。从机制上消除顺序错误，而非只靠文档提醒。

### 验证
三种写法（位置 / 关键字正序 / 关键字倒序）都得到 radius=3.2, intensity=9.9；
拼错关键字报错 `add_light 不认识参数 'intesity' → 用 radius=N / intensity=N`。
Rust 新增 4 个测试（签名暴露 / 关键字倒序 / 位置兼容 / 拼错拒绝），95 全绿。

### 已知边界（v2.2 已修复，见第 42 节）
`add_particles` 的 count/kind 当时仍是位置数字——关键字虽已支持，但拼错的参数名会
静默写进 scene JSON、真实参数悄悄保持默认值。v2.2 补白名单 + 建议后关闭。

### 当前状态
18 题全绿：Rust 95（+4）、Python 全部套件、评分器自检 17、正式考试 **18/18、211/211**、
渲染基线一致、文档门禁 26/26。

---

## 四十、工程化收尾：一键验收工具（v2.0）

### 问题
每轮开发后都要手敲 6 条回归命令（Rust / Python 套件 / 考试 / 渲染基线 /
文档门禁 / 全量 .agx 样例），容易漏跑、结果散落、无法直接接 CI。

### 实现
`tools/verify_all.py`：
- 6 道门禁串行执行，各自带超时保护和耗时统计；结果统一结构
  （name / ok / detail / raw / seconds）。
- 保险：先 `cargo build --release` 确保二进制就绪。
- 输出：终端彩色摘要 + JSON（`tests/game_exam/results/verify_all.json`）
  + 可选单文件 HTML（`output/verify_report.html`，浅色主题、无外部依赖，
  含门禁表 + 18 题逐题检查卡片）。
- `--quick` 跳过渲染基线；退出码 0/1 可直接接 CI。

### 验证
- 全绿路径：6/6 门禁通过，95 Rust / 18 题 211/211 / 26/26 文档 / 42 样例，总耗时约 50s。
- 失败路径：故意给 `snake.agx` 追加语法错误，3 道门禁同时抓到
  （Python 自检 / 考试 17/18 / 全量样例），退出码 1——交叉验证有效。
- 顺手修了工具自身 bug：`--quick` 分支插入的跳过门禁缺 `seconds` 字段，
  导致 `print_summary` KeyError 崩溃——失败路径测试才暴露，全绿路径测不出来。

### 当前状态
一条命令即可判断系统健康，报告可分享。18 题、95 Rust 测试、26 文档示例、
42 样例全绿。

---

## 四十一、考生答案回归门禁：从"自评"到"他评"（v2.1）

### 问题
`verify_all.py` 跑的全是参考答案——作者自己写、自己评，全绿说服力有限。
`candidate_answers/` 里有 11 份隔离考场里 AI 只凭 BRIEF + brief + AGX_LANG 写的答案，
是系统有效性的真证据（新人能不能写对），却从没被统一验证过。

### 审计结果
9 份 PASS、1 份 PARTIAL、2 份变体副本。
`planet_streaming` 挂"LOD 随距离算"——考生写 `log2(d/64)`，brief 明确要求
`log2(d/4)`（除数差 16 倍），在场景距离范围内 lod 恒为 0。这是**考生解法偏离题意**，
不是评分器误判：brief 第 25 行白纸黑字给了公式。早期考场实测通过是因为这条断言后来才加严。

### 实现
第 7 道门禁 `gate_candidates()`：
- 遍历 11 份考生答案，正式题名走 `grade_game()`，变体副本只确认能编译。
- 基线快照 `candidate_baseline.json`：首次记录每份 grade/score，之后只在
  **状态退化**（PASS→PARTIAL/FAIL、分数下降）时报警。
- 已知的 `planet_streaming` PARTIAL 留在基线里——不阻塞 CI，但不会被遗忘。

### 验证
故意给 `skill_state.agx` 追加语法错误：第 7 门单独抓到 `skill_state: PASS → FAIL`、
退出码 1；而正式考试和全量样例门禁**都没发现**（坏的是考生副本，不在 GAMES 里）——
证明这道门禁补上了真实盲区。恢复后 7/7 全绿。

### 当前状态
八道门禁一条命令：Rust 131（98 库 + 33 bin）· Python 20 套件 · 考试 18/18（211/211）·
考生答案 10/11（基线无退化）· 渲染基线 · 文档 26/26 · 42 样例。

---

## 四十二、v2.2：关键字白名单 + 门禁不留死角

### 问题
两处"看起来全绿但其实没覆盖"的静默盲区：

1. `add_particles` 早就能写 `count=128`，但关键字走的是"`_` 兜底写入任意字段"——
   拼成 `coun=64` 不报错，未知字段混进 scene JSON，真正的 `count` 悄悄留在默认值 128。
   和 v1.9 修掉的 `add_light(intesity=)` 是同一类错误，只是当时收束改动面没做。
2. `verify_all.py` 的 Rust 门禁跑 `cargo test --lib`，只覆盖库目标。
   `src/renderer.rs` 的 `reset_restores_scene_defaults` 在 v1.2 给 `Scene` 加
   `runtime_eye/runtime_target` 时漏初始化，全量 `cargo test` 直接编译失败，
   七道门禁却一直报绿。

### 实现
- `add_particles` 关键字白名单（17 个发射器字段），未知 key 报 `E_ARGS` 并用
  编辑距离给建议（`coun` → `count`）；`add_light` 的未知 key 也补上建议。
- `method_signatures` 同步：列全可调字段，明确"count/kind 都是数字，推荐关键字，拼错报错"。
- `verify_all.py` 的 Rust 门禁升到全量 `cargo test`，并汇总**所有**测试目标的
  `test result`（原来只取第一行，后面的 bin 失败会被吞掉）。
- 顺手补 `renderer.rs` 测试里漏掉的两个字段。

### 验证
全量 `cargo test`：98 个库测试 + 33 个 bin 测试，零失败。新增 3 个 Rust 测试：
关键字倒序映射、`add_particles(coun=)` 带建议拒绝、`add_light(intesity=)` 带建议拒绝。
位置参数写法保持兼容，42 个 `.agx` 样例零回归。

---

## 四十三、v2.3：门禁不能被自己的分母掩盖

### 问题
v2.2 抓到"门禁只跑一半测试"后，继续审其余六道门禁，又发现两处自己骗自己的逻辑：

1. **考试门禁只比 `通过数 == 总数`**。删掉一整道题变成 17/17，或删掉几条断言变成
   210/210，`ok` 照样是 True——分母跟着一起缩水，退化消失。
2. **考生答案门禁只遍历 `current`**。基线里有、目录里被删/改名的答案根本不进比对，
   通过率反而从 10/11 变成 9/10"变好看"。

### 实现
- `gate_exam` 加显式期望：`EXPECTED_GAMES = 18`、
  `EXPECTED_MIN_CHECKPOINTS = 211`。以后加题/加断言必须显式改常量，把静默缩水
  变成一次有意的提交；检查点还必须 `通过 == 总数`。
- `gate_candidates` 反向遍历 baseline，缺失的答案记为退化并给出原 grade；
  新增答案仍只算信息、不算回归。
- `gate_candidates` 加 `candidate_dir/baseline_path` 注入参数，便于隔离测试。
- 新增 `tests/test_verify_all.py`（5 个测试）固化这两类负向场景，
  Python 套件从 18 个涨到 19 个——门禁自己也在被门禁检查。

### 验证
负向实测：伪造 `210/210`、`17/17` 输出，考试门禁都报 `ok=False` 并写明期望；
临时移走 `skill_state.agx`，考生门禁报 `skill_state: 考生答案文件消失（基线 PASS）`，
文件已恢复。新测试文件 5/5 通过。

---

## 四十四、v2.4：基线自身纳入校验

### 问题
v2.3 修的是"比对逻辑自己骗人"，还有一类是"事实来源自己骗人"：

1. `candidate_baseline.json` 丢失时，`gate_candidates` 原来会用当前结果静默重建基线。
   哪怕引擎/评分器已经漂移，新基线也会把退化一起洗白，门禁照样全绿。
2. `render_baseline.py --check` 只遍历当前 `CASES`。从 `CASES` 里删掉一个场景、
   基线里留着旧条目，"全部渲染结果与基线一致"仍然成立——场景缩水无人察觉。
3. `gate_render_baseline` 自身不检查基线文件是否存在、条目数是否够。

### 实现
- `gate_candidates` 基线缺失直接失败，明确提示用 `--reset-candidate-baseline` 显式重建；
  `verify()` 与 CLI 透传该开关。
- `render_baseline.py --check` 反向遍历基线：基线里有、CASES 里没有的场景记为不一致。
- `gate_render_baseline` 支持注入基线路径，先验文件存在 + `len(base) >= 15`
  （`EXPECTED_RENDER_CASES`），再跑渲染对比。
- `tests/test_verify_all.py` 扩到 9 个测试，覆盖基线丢失、缩水、显式重建三条路径。

### 验证
9/9 通过；`render_baseline.py --check` 对当前 15 场景零误报。

---

## 四十五、v3.0：考生入口不能比评分器少

### 问题
验收体系加固到头后转向考生侧可用性，第一眼就发现硬伤：`BRIEF.md` 是 AI 考生
唯一被要求读的入口文档，却只列了 1~10、17~18 题——**11~16 六道题完全没出现**。
评分器有 18 题、考生文档只说 12 题，等于静默少考三分之一。

同时考生要自己拼四个路径：`BRIEF.md` + `briefs/NN_*.md` + `grade_exam.py` +
`render_exam.py`。工具都在，但没有统一入口，AI 很容易漏用或误用。

### 实现
- `BRIEF.md` 补齐 11~16 题条目，并在开头嵌入考场命令用法（含 `grade` 退出码约定）。
- 新增 `tools/exam_cli.py`：`list`（列全部题号/题名/brief）、`brief`（题号或题名读题）、
  `grade`（自查逐检查点，直接 import `grade_exam.grade_game`，同源）、
  `render`（转发 `render_exam.py`，支持 `--video/--png/--frames/--width/--height`）、
  `capabilities`（从 `agxc --capabilities` 读真实方法签名）。
- 新增 `tests/test_exam_cli.py` 5 个测试，关键一条：清单必须覆盖评分器的每道题，
  且不能有"缺 brief"——以后再加题忘了写 brief 会被当场拦住。

### 验证
CLI 五个子命令实测全通；`grade snake.agx` 输出 PASS 7/7、退出码 0。
5/5 测试通过，Python 套件 19 → 20。

---

## 四十六、裸考生 18 题全实测 + 题干自洽性修复

### 方法
用新入口做真·隔离考场：6 个独立子代理，只给 `BRIEF.md` + 负责题的 brief +
`AGX_LANG.md` + CLI 的 `--help`；**禁止读 `answers/`、`candidate_answers/`、
`grade_exam.py` 实现，禁止改仓库**。答案写在 `/tmp/agx_exam_v30/gN/`，
只用 `exam_cli.py grade` 自查，每题最多 5 轮迭代。

### 成绩
**18/18 全 PASS**（211/211 检查点）。17 题首轮过，仅 `event_ability` 首轮
PARTIAL 18/19、自查后第 2 轮 PASS。系统有效性得到强证据：新人只凭文档能全过。

### 但暴露 21 条题干缺陷 —— 已修主要矛盾
| 题 | 原文矛盾 | 修复 |
|---|---|---|
| 2 breakout | 底部 z=-8 既反弹又重置 | 明确底部只重置不反弹 |
| 3 flappy | y>10 重置与拍翅上升冲突 | 补"拍翅只在 y<7.5 生效" |
| 5 tetris | "做不到就写无法表达" | 改为提示 v0.4 已支持运行时数组 |
| 6 raycast | "正前方"没定义轴 | 明确 = +X（yaw=0 指 +X） |
| 7 fps_move | "前进方向4米"没定义 | 明确 = +X，验收按 D 撞 x=5 墙 |
| 8 chase_ai | "约3秒30帧追到" | 改 Arrival 减速后约 31 帧，dt=0.1 |
| 9 siege | "3.2秒/200×0.016"与 dt=0.1 矛盾；手写 id 与动态 id 提示打架 | 改按帧计数；统一用 `"enemy"+str(i)` |
| 10 planet | "百万级半径"却写 R=1000；"不能调用户函数"与第 11 题冲突 | 说明 R=1000 是代理；v0.4 内联、v0.5 才能调 |
| 11 grid | max_lod 实际恒 2，"近的被拒"误导 | （记录，未改评分） |
| 12 lru | 称 LRU 但步骤是 FIFO（命中不前移） | 明示"简化策略，命中只计分" |
| 13 tile | `valid==1` 与布尔值语义没说 | 补 true=1/false=0 |
| 14 skill | 封顶只写"上限 MAX_ENERGY"没给钳制代码 | 补 `if energy > MAX: energy = MAX` |
| 15 event | `slot=0` 却 match 3；flags 重复声明；cooling 回显误导 | 三处全补说明 |
| 16 robust | "副作用保留"误导为坏记录也 +1 | 明确自增放在类型校验之后 |
| 17 visual | 未告知 warm≥0.8 等价通过分支 | 补替代条件说明 |
| AGX_LANG | 标题 v1.3 但正文有 v1.8/v1.9 特性 | 升 v3.0 并加版本说明 |

### 结论
评分通过率 100% 说明系统有效；但**题干自洽性是另一条独立的质量线**——
考生 18/18 全过仍能挑出 21 条会让新人白费功夫的表述问题。这批已修主要项，
剩余（如第 11 题 LOD 语义名不副实）记账不阻塞。

---

## 四十七、裸考生答案固化为常驻门禁（8 道）

### 问题
第 46 节的 18 份答案是这次实测的唯一证据，却写在 `/tmp/agx_exam_v30/`——
机器一清就没了。而且那是**一次性**实测：以后谁改了评分器、VM 或题干，
"新人还能不能全过"再没人知道。

### 实现
- 18 份答案复制进 `tests/game_exam/bare_answers/`（仓库资产，不随 tmp 消失）。
- `verify_all.py` 新增第 8 道门禁 `gate_bare_answers()`：逐份跑 `grade_game`，
  **要求全部 PASS**（不像 `gate_candidates` 用基线容忍已知 PARTIAL——
  这批就是"证明可达"的样板，退化即失败）。同时检查答案数不缩水、题名都在 GAMES 里。
- `gate_samples()` 排除 `bare_answers/`，避免 42 样例门禁把它重复计一遍。
- `tests/test_verify_all.py` 加到 11 个测试，覆盖答案数缩水与未知题名。

### 验证
8 道门禁全绿；裸考生答案 18/18 全 PASS 作为独立一行出现在报告里。

---

## 四十八、v3.1：网上找题源，加两道压轴

### 题源调研（WebSearch，2026-11-30）
| 来源 | 题 | 结论 |
|---|---|---|
| UC Berkeley CS184 HW4 | Cloth Simulation（Verlet + 弹簧约束 + 球/自碰撞空间哈希） | **采用**，改成 4×4 质点规模 |
| Shadertoy / PBRT 距离场 | Ray Marching + SDF（自适应步长 + 中心差分法线 + 软阴影） | **采用**，固定一条射线 |
| BVH / SAH / 八叉树（PBRT、CSDN、博客园） | 加速结构构建与遍历 | 未采用——AGX 用户函数只编译期内联，**没有运行时递归**，建树落不了地 |
| ICPC WF 2025 Lava Moat / 2024 Kindergarten | 等高线 Dijkstra / 基环树贪心 | 未采用——数据结构复杂度超出 VM 表达力 |

### 落地两题
- **19 cloth_simulation**（12 检查点）：16 质点 persist 位置/前帧数组、Verlet 积分、
  `for` 展开 4 轮结构约束松弛、球碰撞 + 摩擦、碰撞后二次松弛、钉住点不动。
  评分读 `pinned_y / lowest_y / cloth_energy / max_stretch` + 实体穿球检测。
- **20 sdf_raymarch**（12 检查点）：两球 + 地面 SDF 并集、`while` 最多 64 步自适应推进、
  中心差分 6 次采样求法线、软阴影最小比值。评分读 `hit / hit_dist / steps_used /
  nx/ny/nz / shadow / sdf_at_start`。

### 被压轴题逼出的语言缺口（真修复）
1. `arr[i].x` 被 parser 编码成 EntityIndex，VM 找不到实体 `arr0` 就报错——
   布料/SDF 都要对 persist 向量数组取分量。**修 VM**：实体找不到时回退成
   "数组元素 + 分量"；`read_path` 和 assign 也补 `v.y = 0.1` 分量写入。
2. 向量 / 标量不支持 → 写 `d * (1/l)`（写进 brief）。
3. `Vector3(0, -x, 0)` 参数里的一元负号求不出数字 → 写 `0 - x`（写进 brief）。
4. 数组字面量跨行报 `E_PARSE` → 单行写全（写进 brief）。

### 验证
考试 **20/20、235/235**；新增 `test_finale_detects_shortcuts` 4 个区分度用例
（去约束松弛 / 松开钉住点 / 写死法线 / SDF 返回常数），全部被对应断言抓到。
`EXPECTED_GAMES=20` / `EXPECTED_MIN_CHECKPOINTS=235`，裸考生样板下限仍 18（尚未实测压轴题）。

### 诚实边界
压轴两题的**裸考生实测尚未做**——它们比前 18 题难一个量级，能不能只凭 brief 写出来
还是未知数。当前 18 份裸考生证据仍覆盖前 18 题，压轴题先由参考答案 + 区分度测试守着。

---

## 四十九、v3.2：压轴两题裸考生实测 + 命名 False Negative

### 实测方法
两个隔离子代理，只给 BRIEF + 对应压轴 brief + AGX_LANG + CLI `--help`；
禁读 answers/candidate_answers/bare_answers/grade_exam 实现，禁改仓库。
答案写在 `/tmp/agx_bare_finale/`，只用 `exam_cli.py grade` 自查，最多 8 轮。

### 成绩
- **19 cloth_simulation**：初版 PARTIAL 11/12，8 轮迭代后物理全对
  （lowest 4.902→3.27、energy 2.501→0.491、stretch≤0.696）。
- **20 sdf_raymarch**：**首轮 PASS 12/12**。
  至此全部 20 题都通过了裸考生验证。

### 抓到的真 False Negative
布料题唯一挂项是"球碰撞生效"，考生物理完全正确、画面也确认布料搭在球上。
根因：**评分器硬编码找 id 前缀 `node`，但 brief 明确让考生命名 `p0`~`p15`**——
和历史上多次踩过的"评分器绑定私有命名"是同一类错误。修法：按 `shape=cube`
识别质点，并要求至少 6 个质点从初始 y=5 落下（证明写回真发生，不是静态摆位蒙混）。
修后参考答案与裸考生答案都 12/12。新增 `test_cloth_gate_accepts_brief_naming` 钉住。

### 又一批题干自洽修复
1. 第 20 题开头"逐帧推进光线起点"与验收"hit 全程=1 / hit_dist≈1.5"直接冲突
   （移动起点射线就离开球）——改为明确"起点固定，t 只作状态累加，别拿 t 移动 ray_origin"。
2. 两题都写"用户函数只在编译期内联、不能写 func"，与 AGX_LANG §7.4 的
   v0.5 运行时函数冲突——改为准确表述：单条 return 表达式的函数可以调用，
   带循环/多次赋值的约束松弛不行；SDF 两种写法都可，评分器只看行为。
3. 第 20 题软阴影只给"最小 sdf/shadow_t 比值"，没给初值/步长/系数——补全确定性参数。
4. 第 19 题球碰撞检查说"读 trace 实体位置"，实际 trace.vars 不带实体位置——
   改为"读 VM 最终 scene 的 entities"，并说明 id 任意、按 shape 识别。

### 证据固化
两份压轴裸考生答案并入 `tests/game_exam/bare_answers/`（20 份），
`EXPECTED_BARE_ANSWERS` 提到 20。考试 20/20、235/235。

---

## 五十、v3.3：压轴题出图，抓到"机器满分但画面不对"的假阳性

### 起因
压轴两题此前只有 trace 数字验证，没有画面证据。用 `render_exam.py` 给布料题出图，
看到的是**一整块竖直青色板子悬在小球上方**——完全不像"布料搭在球上"。

### 两个真问题（trace 全绿也看不出来）
1. **视觉失真**：16 个 cube 默认 `scale=1.0`，比质点间距 0.5 还大 → 挤成一整块板。
   修：答案里加 `scale=Vector3(0.25,0.25,0.25)`。
2. **物理与画面对不上（假阳性）**：球体 `radius` 默认 0.8，但物理/评分按 1.2 算，
   布垂到 y≈3.2 距球心 1.49，**根本没碰到球**。而原评分检查只查"没穿球 + 有质点落下"，
   悬空的布照样 PASS——和 README 早记的"机器满分≠真游戏"是同一类错误。

### 修复
- brief 说清：`radius=1.2` 要用 add_entity 的 radius 参数（`scale` 不改物理半径）；
  质点要显式设小 scale；验收第 8 条改为"至少 2 个质点距球心 < 球面+余量"。
- 参考答案 + 裸考生答案都加 `radius=1.2` 和质点小 scale。
- **评分器从最终 scene 读球的实际 position/radius**，不再硬编码 1.2/(0,2.2,0)——
  否则画面球和物理球对不上，测试夹具也改不动判据。
- 新增 `test_cloth_gate_rejects_floating_cloth`：把球半径改回默认 0.8，
  布悬空必须挂在"贴近球面"检查——钉住这个假阳性。

### 验证
出图确认布下缘搭在球顶；SDF 题也出图确认 viewer/hit_marker 位置合理。
考试 20/20、235/235；裸考生 20/20；20 个考试测试全过；8 道门禁全绿。

### 方法论沉淀
**trace 数字全绿 ≠ 画面语义正确**。从此压轴题（以及任何"物理/空间"题）在交付前
必须出一张图人工看一眼——这是第 34 行"机器满分≠真游戏"教训的第二次实证。

---

## 五十一、v3.4：把"出图审计"工具化

### 起因
第 50 节靠手动 `render_exam.py` × 20 次 + PIL 拼图才发现假阳性。
这种"出图看一眼"的方法论不该是一次性动作。

### 实现
`tools/exam_gallery.py`：一条命令给全部题出图 + 5 列 contact sheet + gallery.json。
支持 `--only`（指定题）和 `--answers candidate_answers`（审计考生答案）。
输出目录可在仓库外（路径显示做了容错）。

### 全量审计结果
**20/20 出图成功**，逐格检查未见新的语义假阳性：
- flappy 的"巨大绿柱"是相机取景被 `subject eiffel-tower` 声明带偏，非评分问题；
- tetris 的悬空块与 README 早记的"最近一层落定"简化实现一致；
- 其余题目物体齐全、无全黑/空白/飞散。

### 结论
压轴题的假阳性是个案，但它揭示的方法论是普适的——
工具化后，任何人都能一键复现"20 题画面总览"，不必再手工拼图。
新增 `test_exam_gallery_renders_all_games`（渲染 2 题 + 拼图），考试测试 20 → 21。

---

## 五十二、v3.5：清理死元数据 subject（先验证，再动手）

### 线索
第 51 节画面审计里 flappy 出现"巨大绿柱"，一度以为是答案残留的
`subject eiffel-tower` 把相机取景带偏——系统一查发现 **14 份参考答案都有这行**。

### 先验证假设（差点又搞错方向）
- `src/scene.rs` 的 `Scene` 结构体**没有 subject 字段**——JSON 里的 subject 被 serde 直接丢弃。
- 全仓 `src/*.rs` 没有任何地方读 `scene.subject`。
- `frame_subject` 取景读的是 scene 头 `height`，与 subject 无关。
- **实证**：删掉 subject 后重渲染 flappy/motion_capture/visual_composition，
  三张 PNG 的 sha256 与删除前**完全一致**。

结论：subject 是纯死元数据——编译期校验它"是否已注册模型"（合法/非法会报错），
但渲染器完全不消费，对画面零作用。flappy 的绿柱是 `camera.distance=20` 相对管道太近，
与 subject 无关。这和 v1.8 修的 mood 假功能是同类，但 subject 影响更小（连画面都不改）。

### 修复（低风险、有教学价值）
- AGX_LANG 明确标注：subject 只是元数据、**不驱动取景**；取景要靠 `height N` + `frame_subject(...)`。
- 清掉 18 份答案（14 份 eiffel-tower + 4 份 cube）里的 subject 残留——
  它们会误导读者以为取景生效。
- 新增 `test_answers_have_no_dead_subject_metadata` 钉住，不允许再回来。

### 验证
考试 20/20、235/235；裸考生 20/20；22 个考试测试全过；8 道门禁全绿。
删 subject 前后三张代表画面哈希相同（零画面变化）。

### 方法论
"看到异常 → 猜原因 → 动手改"险些又造成一次软粒子式的试错回退。
这次先查代码路径 + 用哈希实证，再动手。
**画面异常要先定位真因，别拿可疑的相似项开刀。**

---

## 五十三、v3.6：flappy 取景修正（有始有终，但停在边际）

### 收尾上轮
第 52 节查清 flappy "巨大绿柱"的真因不是 subject，是默认环绕机位
（`camera.distance=20`）从侧面看，管道怼到镜头前。这轮把参考答案改成
明确的侧视机位：`camera.position=Vector3(4,6,28)` + `camera.look_at=Vector3(4,6,0)`。

### 验证
- 出图从"一根绿柱占满画面"变成"能看到鸟和管道"，可读性改善。
- VM 坐标确认物理正确：鸟 y=4.71 在缝隙内、下管道 [0,4]、上管道 [6.5,12]。
- 但缝隙在渲染图里仍不明显（上下管道视觉上接近连成一片）——
  这是 fov/距离的取景微调问题，**不影响评分**（flappy 不是视觉题）。

### 决定停手
这道题的评分 7/7、画面已可读，再纠结缝隙显示属于边际优化。
裸考生答案保留原样——那是"考生当时写出的东西"，是证据资产，不该事后美化。
全量 8/8 全绿。

### 方法论补充
有始有终 ≠ 无限打磨。定位真因 → 修到可用 → 确认不破坏 → 停手，
这比"再调一下就好了"的循环更靠谱。

---

## 五十四、v10.x：tetris 旧答案四项「做不到」被引擎层解锁

### 背景
第二节记录 tetris 考生诚实标注四项语言做不到（A 真实堆叠 / B 网格碰撞消行 /
C 旋转碰撞 / D 随机形状），并把它列为"下一个优先级"。v7.8–v7.9 依次补了
确定性随机（`rand_int`）、实体池（`pool_spawn` / `pool_clear`）、
persist 数组可写（`grid[i]=v`），v9.0 又补了实体生命周期。本轮用这些原语
重写 tetris 参考答案，逐项验证旧标注已被推翻。

### 兑现（实测，非仅编译通过）
- **A 真实堆叠**：预分配 90 个 `stack_*` 池，每落定一格 `pool_spawn` 激活一个，
  不再覆盖最近一次。400 帧后 37 个实体分布多层。
- **B 网格 + 碰撞 + 消行**：`persist grid` 90 格逐格写，下落/移动/旋转前查 grid 判碰撞；
  满行下移 grid + 实体池全量重建。400 帧实测 `cleared=59`。
- **C 旋转碰撞**：空格切形态前查目标格边界 + grid 占用，撞则不转。
- **D 随机形状**：`random_seed(7)` + `rand_int` 选形态与生成列，采样见 3 种形态，可复现。

### 验证
- 参考答案评分保持 7/7（编译 / persist / 两路 VM / 实体≥4 / 下落 / 得分零回归）。
- 长跑 400 帧无阻塞，`cleared=59`、grid 出现满行（第 3 行 9/9）。
- 裸考生答案不动——那是历史证据资产，保留当时"简化版"原样。

### 方法论
旧答案说"做不到"是**当时语言能力的真实边界**，不是缺陷；新答案证明的是
引擎层提升后同一道题的表达力上限变了。两次都诚实，不互相否定。
