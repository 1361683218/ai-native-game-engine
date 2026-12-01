# .agx 表达经典游戏算法能力压测报告

**测试资产位置**：`tests/game_algorithms/`
**编译器**：`target/release/agxc`（Rust，GDScript 子集 → scene JSON）
**实测命令**：`./target/release/agxc <case.agx> -o <out.json>`，逐条检查 stdout 的 `ok` 字段
**日期**：2026-11-28

---

## 1. 题库规模与分层分布

题库见 `ALGORITHM_BANK.md`，共 **29 题**，覆盖 FPS / MOBA / RTS / SLG / 计算机优化五类，每类 ≥3 题。

| 类别 | 题数 | L1 可直接表达 | L2 编译期可算 | L3 需运行时/Python |
|---|---|---|---|---|
| FPS | 5 | 1 | 2 | 2 |
| MOBA | 5 | 1 | 1 | 3 |
| RTS | 5 | 1 | 1 | 3 |
| SLG | 5 | 1 | 1 | 3 |
| 计算机优化 | 9 | 1 | 2 | 6 |
| **合计** | **29** | **5** | **7** | **17** |

L1 + L2 = **12 题**，全部写了实际 `.agx` 代码并编译验证；L3 = **17 题**，不硬凑代码，只说明缺口与落地方式。

分层口径（写死，防止自欺）：
- **L1**：算法的静态布置/结构能用 `for` 网格、`Vector3` 算坐标、`if` 切配置直接写出。
- **L2**：利用编译期常量折叠 + `if/for` 展开，**算出确定的几何/数值结果**并固化进场景。
- **L3**：需要跨帧状态、逐帧更新、动态数据结构或运行时查询；"画一张静态示意图"不算实现算法。

---

## 2. L1/L2 实际编译验证结果

**通过率：12/12 = 100%**。全部命令返回 `ok=true`，退出码 0，`-o` 指定的 scene JSON 均成功写出。

| 案例文件 | 对应题目 | 层 | 实测结果 | 展开规模 |
|---|---|---|---|---|
| `cases/fps_spread_cone.agx` | F2 后坐力扩散锥/霰弹散布 | L2 | `ok=true` | 12 发射器 / 48 粒子 |
| `cases/fps_bullet_drop.agx` | F3 弹道下坠 | L2 | `ok=true` | 6 发射器 / 12 粒子 |
| `cases/fps_hitmarker.agx` | F4 命中反馈标记 | L1 | `ok=true` | 4 发射器 / 16 粒子 + 1 时间轴绑定 |
| `cases/moba_minion_formation.agx` | M3 兵线阵型 | L1 | `ok=true` | 12 发射器 / 21 粒子 |
| `cases/moba_aoe_telegraph.agx` | M4 技能 AoE 指示器 | L2 | `ok=true` | 29 发射器 / 29 粒子 |
| `cases/rts_formation_slots.agx` | R3 编队阵型槽位 | L1 | `ok=true` | 20 发射器 / 20 粒子 |
| `cases/rts_patrol_ring.agx` | R5 巡逻路径点环 | L2 | `ok=true` | 12 发射器 / 12 粒子 |
| `cases/slg_grid_map.agx` | S1 方格地图坐标 | L1 | `ok=true` | 64 发射器 / 64 粒子 |
| `cases/slg_fov_range.agx` | S4 视野范围 | L2 | `ok=true` | 41 发射器 / 41 粒子 |
| `cases/opt_grid_hash_cells.agx` | O1 网格哈希桶布局 | L2 | `ok=true` | 16 发射器 / 16 粒子 |
| `cases/opt_lod_rings.agx` | O4 LOD 距离环 | L2 | `ok=true` | 16 发射器 / 160 粒子 |
| `cases/opt_instanced_grid.agx` | O5 实例化渲染 | L1 | `ok=true` | 36 发射器 / 36 粒子 |

几个能说明"真的算出来了"的抽查（直接读输出的 scene JSON）：
- `fps_bullet_drop`：6 个采样点的 `y` 分别为 `12, 11.02, 8.08, 3.18, -3.68, -12.5`，确为 `12 - 0.5*9.8*t²/5` 的折叠结果；`gravity=9.8`、`speed=30` 正确写回引擎参数。
- `moba_aoe_telegraph`：`ox*ox+oz*oz <= 9` 筛出 **29** 个格，与半径 3 的圆内整点数完全吻合。
- `slg_fov_range`：`|dx|+|dy| <= 4` 筛出 **41** 个格（1 + 4×(1+2+3+4)），数学上正确。
- `fps_spread_cone` / `rts_patrol_ring`：半径 5 的圆上恰好 12 个整点全部生成，无 `sin/cos` 也得到完整圆。

---

## 3. 幻觉注入测试结论

详见 `hallucination_tests.md`。3 个注入样本全部被拦截：

| 注入 | 拦截 | stage/code | 行号 | `next` 建议 |
|---|---|---|---|---|
| `fog.densit`（属性拼错） | ✅ | semantic / E_UNKNOWN_PROP | 10 | "你是不是想写 'fog.density'？" — 精确 |
| `if modd == night`（条件变量拼错） | ✅ | expand / 未绑定标识符 | 8 | 点名 `modd`，给出三种合法修复路径 |
| `camera.target = ghost`（未定义实体） | ✅ | semantic / E_REF | 9 | "先用 var x = add_model(...) 定义实体" — 可执行 |

三者退出码均为 1，**没有写出任何 scene 文件**。最关键的是第 2 项：未绑定标识符没有静默当 false，杜绝了"ok=true 但场景错误"的隐形 bug。封闭词汇表对属性名、方法名、实体引用、条件变量四类高频幻觉确实有效。

---

## 4. .agx 表达经典游戏算法的真实边界

### 4.1 它是什么、不是什么

`.agx` 是**编译期场景描述语言**，不是游戏逻辑语言。它产出的是**确定的 scene JSON 数据**，不是可执行程序。

它能表达的经典算法，只有那些**纯函数式、可由整数索引参数化、结果能一次性固化**的确定性核心：阵型槽位、弹道采样、视野格集合、散布点阵、LOD 阈值、网格桶布局。这些题目（12 题）全部通过。

它表达不了的算法，占题库 **17/29（59%）**，集中在四类：
1. **跨帧状态**：后坐累积、仇恨表、回合/行动点、固定时间步、对象池。
2. **运行时查询**：射线命中、A*/流场寻路、boids 邻居查询、遮挡/视锥剔除、单位是否在 AoE 内。
3. **动态数据结构**：A* 开放集、四叉树/BVH、flow field 方向表、地形代价表。
4. **每帧积分**：编队跟随、巡逻移动、弹丸逐帧飞行。

**一句话边界**：`.agx` 能写"某一帧摆成什么样"，写不了"下一帧因为上一帧而变成什么样"。它适合做**静态布置 + Python/C++ 绑定点**，不适合做**模拟本身**。

这不是设计缺陷，而是明确分工：`.agx` 负责让 AI 低幻觉地生成确定场景，`call "x.py"::func` 负责把动态逻辑外接到 Python/引擎。

### 4.2 L3 到底缺什么（具体语言能力缺口）

按"如果补齐，L3 能表达多少"的优先级排列，每条都对应题库里的具体题目：

| 缺口 | 代码证据 | 直接卡住的 L3 题目 |
|---|---|---|
| ~~**缺运行时 / 可变状态**~~ **部分补齐：运行时 VM** | 新增 `src/agx/vm.rs`：`func _update(dt)` 逐帧执行，变量跨帧保留，支持 while、实体属性读写、dt/time 内置量；CLI `agxc --vm` + MCP `run_agx_vm`。实测弹丸 3 帧位移 = 3.0、while 循环、后坐累积轨迹。剩余缺口：对象池/固定时间步的引擎级集成（VM 只做逻辑层，还没接窗口主循环） | F2 后坐累积、M2 仇恨、逐帧飞行已可表达；S2 回合制/O7 对象池/O8 固定时间步仍需引擎侧集成 |
| ~~**缺数组 / 字典 / 下标访问**~~ **已补** | 新增 `Expr::Array/Dict/Index`，`var a=[...]` / `var d={"k":v}`，`a[i]` / `d["k"]` 编译期求值；`cases/slg_terrain_cost.agx` 实测 16 格查表成功。剩余 L3 部分是"写入式更新表"（需运行时状态），不是读取 | R1 A* 开放集、R2 flow field、M2 仇恨表（仍需写入更新）；S3 地形表查询、O1 桶查询已升 L2 |
| **缺 `while` / 条件循环** | 只有 `for name in range(n)`（`parser.rs:153-173`），`n` 必须编译期可算且被 clamp 到 512（`expand.rs:224-229`） | R1 A* 的 open-set 循环、R2 Dijkstra 松弛、O2 树的递归遍历 |
| **缺用户函数 / 参数 / 递归** | `func NAME():` 无参数（`parser.rs:112-120`）；codegen 的 `collect()` 把**所有** Func body 摊平依次执行（`codegen.rs:95-105`），没有调用与 `return` 语义 | O2 四叉树/BVH（本质递归）、所有需要复用逻辑的题目 |
| **缺运行时实体查询** | `add_model` 位置恒 `[0,0,0]`（`codegen.rs:236-239`）；没有"读取已有实体位置"的表达式；`camera.target = <entity>` 只是写入名字 | F1 射线检测、F5 hitbox、M1/M5 目标选择、O3 视锥剔除、O6 遮挡剔除 |
| ~~**缺三角函数 / 数学库**~~ **已补** | `eval_num` 支持 `sin/cos/tan/sqrt/abs/floor/ceil/round/rad/deg/min/max/pow/pi` 编译期折叠；AI 可写 `sin(rad(90))` 得连续散布，不必整点近似 | 连续圆形/锥形散布已升 L2；剩余 L3 是逐帧变化的散布（需运行时 RNG） |
| **缺自定义字段** | `OBJ_PROPS` 是封闭表（`codegen.rs:20-26`），只能写 camera/sky/fog/light/post 的预设属性 | 任何想把算法中间结果暂存的算法（只能借粒子 `intensity/size` 硬塞） |
| **预算上限** | 点光 ≤4（`codegen.rs:293-297`）、单发射器 ≤1024 / 全局 ≤4096（`codegen.rs:363-377`）、for ≤512（`expand.rs:229`） | 大规模 RTS 大军、密集城市遮挡、超大地图 |

另外两个实测踩到的**语法坑**（不是幻觉拦截，但 AI 容易写错）—— **报告写出后已修复**：
- ~~一元负号不能作用于标识符：`-dx` 解析失败，必须写 `0 - dx`~~ → 已在 `parser::atom` 加一元负号，实测 `-dx` 编译通过。
- ~~`not` 不能直接套比较式：`if not 1 > 2:` 报"条件求不出真假"~~ → 已把 `not` 提到独立优先级层（低于比较），`not 1 > 2` 等价于 `not (1 > 2)`，实测通过。
- 同期还补了 `add_entity(id, shape, pos, ...)`：此前只有 add_model/light/particles，网格/棋盘/阵列类题目只能借 add_particles 硬凑；现在 for 循环能直接生成程序化几何（实测 4×3 网格 = 12 实体）。这些修复都加了回归测试。

### 4.3 L3 的最合理落地方式

- **Python 侧**（轻量逻辑、配置、AI 规则）：用 `call "scripts/xxx.py"::func` 在 `at` 时间轴绑定，或 `tools/agx.py` 的 `load/compile` 拿到 scene JSON 后驱动。
- **引擎 C++ 侧**（重计算、每帧、需访问渲染状态）：A*、flow field、boids、视锥/遮挡剔除、对象池、固定时间步、BVH 都应在 Rust 主循环里实现，`.agx` 只提供初始场景。
- **不要**为了"全 L1"而在 `.agx` 里用粒子 `intensity` 硬塞仇恨值或状态机——那是伪造通过率，不是表达算法。

---

## 5. 哪些"计算机优化知识"已经体现在引擎里

逐条查了项目源码，**已落地**的有证据项（不照抄清单，已核对实际行号）：

| 优化 | 证据 | 代码位置（已核对） |
|---|---|---|
| LTO + 单码元 + strip + opt-level 3 | `opt-level=3 / lto=true / codegen-units=1 / strip=true` | `Cargo.toml:15-19` |
| 实例化（粒子） | `label: Some("Particle Instance Buffer")` | `src/renderer.rs:629` |
| 背面剔除 | `cull_mode: Some(wgpu::Face::Back)` | `src/renderer.rs:1254, 1287` |
| 确定性粒子（免跨帧状态） | 文件头注释"按 time 直接求值，不保留跨帧状态"；PCG 风格整数 hash `rand01` | `src/particles.rs:1-3, 19` |
| GLB 内嵌纹理零外部 IO | bufferView + mimeType 抽内存字节直建纹理；有对应单测 `parses_glb_with_embedded_textures` | `src/gltf.rs:7, 161-166, 220-225, 865` |
| 编译期场景展开（消灭运行时分支） | `if/for` 摊平成确定 scene JSON | `src/agx/expand.rs` |
| 编译缓存 | 按 `src + registry` 的 sha256 做 key | `tools/agx.py:51-56` |
| 离屏 / 窗口双模式复用同一渲染链 | `offscreen()` 入口 + 注释 | `src/main.rs:3, 22, 93` |

**明确未落地**（`src/`、`tools/` 全量 grep 无命中，不是"没找到证据"而是确实没有）：
- 空间划分：四叉树 / 八叉树 / BVH / 网格哈希 — 无
- 视锥剔除（CPU frustum culling）— 无（只有 GPU 背面剔除）
- LOD — 无
- 遮挡剔除 — `occlusion_query_set: None`（`src/renderer.rs:2511, 2546, 2577, 2664`），未启用
- 对象池 — 无
- 固定时间步 — 无明确的 fixed timestep 循环
- SIMD / 缓存友好 SoA — 无显式 SIMD；bytemuck 仅用于 `Pod/Zeroable` 字节布局（`src/renderer.rs:30` 等），未做 AoS→SoA

注意：题库 O1/O4/O5 的 L1/L2 案例只是在 `.agx` 里**摆出这些优化对应的静态几何**，不等于引擎实现了这些优化。引擎侧真正有的只有实例化和背面剔除（加确定性粒子、内嵌纹理等基础设施级优化）。

---

## 6. 总结

1. **题库 29 题**：L1 5、L2 7、L3 17；L1/L2 共 12 题全部实际编译通过（12/12 = 100%）。
2. **幻觉测试 3/3 全部拦截**，错误带真实行号与可执行建议，未绑定标识符不静默当 false。
3. **真实边界**：`.agx` 是编译期场景描述语言，能表达"确定的静态布置与可折叠的几何计算"，不能表达"随帧演化的状态与运行时查询"。59% 的经典游戏算法（A*、boids、仇恨、回合、剔除等）属 L3。
4. **补 L3 最缺的不是语法糖，而是运行时**：可变状态 + 数组/字典 + while + 用户函数/递归 + 实体查询能力。仅有 `if/for` 编译期展开不够。
5. **诚实结论**：不要把静态可视化当成算法实现。L3 应明确交给 Python `call` 绑定或引擎 C++ 侧，`.agx` 负责低幻觉地生成确定场景与绑定点。
