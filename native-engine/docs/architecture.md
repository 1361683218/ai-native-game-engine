# 引擎架构地图

> 给维护者和 AI 看的"往哪加代码"指南。13 个独立 crate，依赖单向无环。
> 本文只讲结构，不重复 README 的特性清单。

## 一句话

`native-engine/` 是一个 **Cargo workspace**：根 package 只做 CLI 入口，引擎核心在 `crates/engine-*` 的 13 个独立 crate 里。每个 crate 可单独 `cargo check -p`，改一个模块不用重编整个引擎。

## 依赖分层（箭头指向依赖，单向向下）

```
                    ┌─────────────────────┐
                    │  native-engine      │  CLI 入口（main.rs + bin/*）
                    │  （根 package）      │
                    └──────────┬──────────┘
                               │ 依赖全部
        ┌──────────────────────┼──────────────────────┐
        │                      │                      │
   ┌────▼────┐            ┌────▼────┐            ┌────▼────┐
   │ agx     │            │ window  │            │renderer │
   │ 编译器  │            │ 窗口层  │            │ 16 pass │
   │ + VM    │            │ winit   │            │ 编排    │
   └─────────┘            └────┬────┘            └────┬────┘
   独立，不依赖渲染栈           │ 依赖                  │ 依赖
                               │                      │
        ┌──────────────────────┴──────────────────────┤
        │  算法层                                      │
        │  geometry · gltf · particles · clusters      │
        │  adaptive · profiler · raytracing · capabilities
        └──────────────────────┬───────────────────────┘
                               │ 依赖
        ┌──────────────────────┴───────────────────────┐
        │  基础层                                       │
        │  math（Vec3/Mat4/Frustum，零内部依赖）        │
        │  scene（场景数据结构，零内部依赖）             │
        └───────────────────────────────────────────────┘
```

**规则**：依赖只能向下。底层 crate 不能 `use` 上层 crate。`tests/test_module_boundaries.py` 自动守这条。

## 3 个工具 crate（独立于引擎库）

| crate | 产物 | 职责 | 依赖 |
|---|---|---|---|
| `agxc` | `target/release/agxc` | AGX 编译器 CLI（.agx → scene JSON） | engine-agx |
| `studio` | `target/release/studio` | egui 三栏桌面工作台（AI 对话 + 预览 + 工程树） | engine-agx, engine-renderer, eframe, egui_dock, reqwest |
| `rt-tools` | `rt_probe` / `rt_demo` | 硬件光追诊断工具 + 自有 shader | engine-raytracing, wgpu |

工具 bin 拆出来之后，根 package 的依赖从 30+ 精简到主程序真正需要的 13 个 engine crate + wgpu/bytemuck/pollster/image。`src/bin/` 已清空，`src/shaders/` 已删除（诊断 shader 归 rt-tools，渲染 shader 归 engine-renderer）——原来的"双份 shader 副本"隐患从根上消失。

## 13 个 engine crate 的职责

| crate | 职责 | 内部依赖 | 主要外部依赖 |
|---|---|---|---|
| `engine-math` | Vec3/Mat4/Frustum | 无 | bytemuck |
| `engine-scene` | 场景 JSON 数据模型、加载/校验 | 无 | serde_json |
| `engine-agx` | AGX 语言 lexer/parser/codegen/VM | 无 | serde_json |
| `engine-capabilities` | GPU 能力探测、质量档位 | 无 | wgpu |
| `engine-profiler` | GPU pass 计时 | 无 | wgpu, bytemuck |
| `engine-geometry` | 程序化几何体（cube/sphere/…） | math | bytemuck |
| `engine-clusters` | clustered lighting 分簇 | math | bytemuck |
| `engine-particles` | CPU 粒子确定性模拟 | scene | bytemuck |
| `engine-adaptive` | 自适应质量降级 | scene | — |
| `engine-gltf` | glTF 2.0 解析（含骨骼动画、GLB） | math, geometry | draco-core, serde_json |
| `engine-raytracing` | ray query BLAS/TLAS 阴影 | 场景数据 | wgpu |
| `engine-renderer` | 16 pass 延迟管线编排、22 个 wgsl | 上面全部 | wgpu, ktx2, image |
| `engine-window` | winit 窗口、键鼠交互 | renderer, adaptive, agx, math, scene | winit |

## 新功能往哪加

- **新的数学类型/图形算法** → `engine-math`
- **新的场景字段**（如 decals、新后处理参数）→ `engine-scene` + 对应 shader 的 renderer
- **新的程序化几何** → `engine-geometry`
- **新的资产格式** → `engine-gltf`
- **新的渲染 pass** → `engine-renderer`（shader 放 `crates/engine-renderer/src/shaders/`）
- **新的 AI 工具/编译器特性** → `engine-agx` 或 `tools/mcp_server.py`
- **新的独立子系统** → 新建 `crates/engine-<name>/`，在根 `Cargo.toml` 加 dependency + `lib.rs` 加 `pub use`

加新 crate 后必须更新 `tests/test_module_boundaries.py` 的 crate 列表。

## 兼容层

根 `src/lib.rs` 用 `pub use engine_xxx as xxx;` re-export 所有 crate，所以外部代码仍可写 `native_engine::math::Vec3`、`native_engine::renderer::Renderer`。**新代码应直接依赖具体 crate**（`engine_math::Vec3`），re-export 只为兼容存量 bin。

## 资产与测试

- **assets/ 不在公开仓库**（CC0 模型 116 MB，本地保留）
- 依赖资产的 Rust 测试用 `require_assets!()` 守卫，无资产时优雅跳过
- `tools/ci_check.py` 是 CI 子集：先编译 release 二进制（AGX/考试/文档测试直接引用 `agxc`），再跑 Rust workspace 全测 + 17 个无资产 Python 测试
- `tools/verify_all.py` 是本地全量：8 道门禁，需要 assets + release 二进制
- `tests/test_mcp_contract.py` 钉住 54 个 MCP 工具的名字/参数基线——AI 靠这些签名自查，漂移会让 AI 静默调错工具；有意改动后运行 `python3 tools/snapshot_mcp_schema.py` 更新基线

## 参数化材质配方（v6.3）

UE 差距分析指出"材质表达是画面最大瓶颈"——预设只有 4 种。配方把表达权交给 AI：
`add_entity(..., recipe="noise"|"stripe"|"gradient"|"cells", recipe_hue1=200, recipe_hue2=30, pattern_scale=2)`，
4 种图案 × 12 档色相 × 12 档色相 ≈ 576 种组合。

编码塞进 GPU 实例的保留槽 `aabb_half.w`（`op*144 + hue1*12 + hue2 + 1`），零结构改动；
shader 里 `hsv2rgb` + 4 个图案生成器。只在默认 gpu_driven 路径生效（降级路径忽略）。

闭环实证：AI 只凭能力查询写出三配方场景，并用**像素色相测量**抓出 `hsv2rgb`
扇区公式错误（写成 `v*(1-s*f)`，偶数档偏 60°）——修后标准档位红/绿/蓝全对。
`tests/test_material_recipe.py` 含公式静态护栏。

## 动画混合树（v6.2）

UE 差距分析里性价比最高的一项：Fox 的 Survey/Walk/Run 三段动画按权重过渡。
`add_model(..., animation="Walk", animation_blend_to="Run", animation_blend=0.5)`，
AI 还能在 `_update` 里逐帧改 `animation_blend` 做速度驱动混合。

关键实现：在**节点 TRS 层**混合（translation lerp + rotation **slerp** + scale lerp），
再重算世界矩阵——不能直接 lerp 关节矩阵，刚体变换线性混合会让骨骼塌陷（实测狐狸侧躺）。
两段各自按自身时长循环，端点权重短路到单动画零开销。仅 GPU 蒙皮路径生效。

闭环实证：AI 用能力提示写出场景，暴露三个真 bug（scene_model 字符串未转义致模块崩、
add_entity 的 animation 走数字解析、add_model 静默丢弃 kwargs）并全部修掉，
`tests/test_animation_blend.py` 固化。

## 能力串联（v7.7）

用户："可以"（串联进 studio 试玩）。核心缺口：window.rs 之前完全没消费 VM events——
AI 写的 audio_play 是"哑"的。现在 step_vm 后按 frame 过滤 events → AudioPlayer.consume，
后者用系统播放器（afplay/aplay/PowerShell）后台线程播放，零 cpal 依赖、30ms 节流，
播放日志 dump 到 .audio/last_play.json 供 MCP audio_status 自检。

studio SYSTEM_PROMPT 加音效/网络教学，实测 AI 生成游戏自动用 audio_play。
`games/multi_demo.agx` 展示 net_send/net_peer 双人同步。
tests/test_integration.rs 钉住 audio_play→events→AudioPlayer 日志链路。

## 三大子系统（v7.6）

用户："RHI/音频/网络没做 做啊"。三块都做成 crate + AGX 语言层下沉（不只 Rust 库）：
- `engine-rhi`：wgpu 是底层 RHI，这层只管"在哪跑"——`AGX_BACKEND` 限定后端，
  instance 创建透传 backends；默认 all 零回归。复用 engine-capabilities 做能力探测。
- `engine-audio`：纯 stdlib WAV 解码 + 空间衰减 + tanh 限幅混音，不绑定系统音频设备
  （离屏/导出/AI 自检同逻辑）。AGX `audio_play` 进 VM events，运行时消费。
  音效库程序化合成 8 个 WAV 在 assets/sfx/。MCP audio_library/audio_mix 给 AI 查和自检。
- `engine-net`：std::net::UdpSocket + JSON schema，房间隔离/seq 乱序防护/超时剔除。
  AGX `net_send` 进 events，远端位置由运行时注入 vars（`__net_peer_<id>_x`）供 `net_peer` 读。

关键坑：agxc --vm 带 --input 的分支 trace 曾丢掉 events/prints，导致音频/网络事件
"看不见"——已修成与 run_frames 同结构。
`tests/test_subsystems.py` + 各 crate 单测固化。

## 桌面端 Rust GUI + 物理（v7.5）

用户指出前端该用 Rust（web 系列成熟方案、Electron 太臃肿）——项目里其实早有
`crates/studio`（eframe/egui 三栏 697 行，12MB），之前绕过它做了浏览器 HTML，本轮回归。
本轮修三个真 bug：root() 路径错（CARGO_MANIFEST_DIR 是 crates/studio 不是 workspace 根，
导致 CLI 找不到 agxc）；preview 错误分支空 stdout 切片 panic；二进制重编遗漏
（agxc 重编但 native-engine 没重编 → 物理函数"不支持"）。

物理作为 AGX VM 纯函数（eval_call 拿 &Value 只读 scene，不改签名）：
`overlap/dist` 查实体包围盒，`fall_y/landed` 配合 AI 维护的 persist vy 做重力。
`synctool studio_tasks.rs` 的 SYSTEM_PROMPT 教 AI 用新函数，实测生成代码全用上。
`tests/test_physics.py` + `tests/test_studio_desktop.py` 固化。

## AI 自迭代闭环 Game Maker（v7.4）

把对话/生成/校验/试玩/复盘接成环：tools/game_maker.py + game_maker.html。
LLM 生成完整 AGX → 三层自检 → runtime 真玩 → AI 看 PNG + 玩家轨迹复盘 → 改代码重跑。

**关键教训：编译过 ≠ 能跑。** 三层自检各挡一类真 bug：
1. `validate_agx` 语法层——LLM 把 camera.height 写进 scene 块
2. `compile_agx` 语义层——func 缩进在 scene 块内，编译 ok 但 entities 空（静默失败）
3. VM 跑 3 帧——AI 写 `patrol_dir` / `combo_timer` 没定义，卡 frame 0
任一层失败把错误喂回 LLM 重试（最多3次）；全失败回滚上一个健康源码。

prompt 里放正确代码骨架后，生成从 197s/3次重试 → 40s/1次成功。
复盘因输出完整源码需 max_tokens=4096、timeout=180s（reasoning 模型）。
`tests/test_game_maker.py` 固化三层自检。

## 游戏运行时 daemon（v7.3）

"做游戏"和"出片"的分界线：浏览器 WASD 让实体真的动。
`native-engine --daemon scene.agx`：GPU/Renderer 初始化一次，stdin 每帧 JSON
（`held` 按键 + `dt`）→ `Runtime::step(_update)` → `apply_runtime` 同步 scene → `render_to_png`。
`tools/game_runtime.py` 管这个子进程，HTTP 暴露 /api/key /api/frame；
`game_runtime.html` 收键盘事件 + 拉 PNG 流（13 FPS，640×360 预览）。

关键坑：daemon 里 VM step 的条件写错（`if let (Some(body),Some(err))` 永远 false）导致
实体不动——`tests/test_game_runtime.py` 钉住"位置逐帧变化"，不再只测"能出图"。
AGX 运行时实体引用直接按 id（`player.position.z`），`var` 只支持 `add_model`。

## Game Studio 引导式创作（v7.1）

用户的产品定义：这不是"给 AI 的渲染工具"，是**AI 原生游戏引擎**——人打开 app，
完全不懂做游戏，一直点确定就出好游戏（Cursor / MiniMax Design 的体验）；也能对话提方案、
切 GUI 改场景/代码。Godot 不走是因为质感和画面达不到，自创语言/格式是为了最大化 AI 效能+画质。

底层零件（引擎/MCP/模板/视觉验证）早就有了，缺的是串起来的**引导层**：
`tools/game_studio.py`（HTTP bridge，独立 mcp_server 进程）+ `game_studio.html`（4 步向导 UI）。
核心机制是"AI 提案 → 人点确定 → AI 执行"：
- 每步从真实工具取选项（`scene_templates` / `sky_presets` / `camera_path_presets`），
  配 `REASONS` 理由库——让"点确定"有决策感
- 对话意图映射成可执行 patch（`chat_propose`，规则版；接 LLM 时只换这一处）
- 工程落盘 `.studio/current_game.json`，与场景编辑器共用 MCP 状态，人机双向

`tests/test_game_studio.py` 固化提案结构/四步执行/对话映射。

**v7.2 接入 LLM**：`tools/llm.py` 适配层——OpenAI 兼容（腾讯云 Token Plan `hy4-flash`）
+ Anthropic，stdlib urllib 零新依赖。关键设计：
- LLM 输出结构化 plan（JSON），不是自由文本；工具名+参数名双重白名单校验防幻觉
- **多模态**：`hy4-flash` 能看渲染 PNG，AI 自我诊断画面问题再提方案
- reasoning 模型（thinking 吃 token）需 max_tokens≥1536、timeout=90s
- 无 key 自动降级规则版（chat_propose），App 永远可用
- token 走 `llm_config.json`（gitignore）或环境变量，不进代码库
`tests/test_llm_adapter.py` 固化 JSON 解析/白名单/降级。

## 人类场景编辑器（v7.0）

之前"工具层是 Python MCP、人不需要 GUI"的判断是错的——好工具同时服务人和 AI。
`tools/scene_editor.py`（本地 HTTP bridge）+ `tools/scene_editor.html`（浏览器三栏 UI）：
实体列表 / 属性编辑（position/scale/材质/配方/色相）/ 全局光照相机 / 实时渲染预览 / 导出。

bridge 与 MCP 同进程（`import mcp_server`），前端请求直接转 `handle_tool`，所有校验诊断自动复用。
场景状态通过 `projects/.editor/edited_scene.json` 落盘实现人机交接：
- 人导出 → AI `load_scene(path)` 读入
- AI `set_entity(id, set={...})` 改实体字段 → 保存 → 人载入

补 `set_entity` 的原因：原来 `patch_scene` 只能改全局字段，AI 根本改不了实体属性
（只能删了重建）。现在人和 AI 对等地改同一个场景。渲染图走 `/png/` 只读服务，带目录穿越防护。
`tests/test_scene_editor.py` 固化。

## AI 自查入口

- `field_info("entity.material")` 等字段自查：MCP 工具已接线（包装 `scene_model.field_info`），
  返回 type/default/allowed/note。v6.1 前文档引用它 8 次但工具不存在（幽灵工具），已补。
- `mcp_server.TOOLS` 是 **list** 不是 dict——按名字查要遍历：
  `next(t for t in m.TOOLS if t["name"] == "xxx")`。

## 区域级视觉断言（v5.7）

全图 `STATS_JSON` 抓不到"某个面纯色"——v5.6 的 brick 正面退化时全图统计仍正常。
`tools/visual_probe.py` + `visual_probe` MCP 工具对指定区域 `[x,y,w,h]`（归一化）采样，
返回颜色/亮度方差、色度、主色、是否纯色，支持机器断言：

```
visual_probe(png="projects/x/render.png", region=[0.42,0.48,0.10,0.20],
             expect={"not_flat": true, "min_chroma": 10})
```

关键指标是 **chroma**（RGB 通道均值差）——纯灰面即使有光照渐变（方差 74）色度也约 5，
修好材质后约 13。`not_flat` 按色度判定，不会被光照渐变骗过。

**v5.9 材质视觉契约**：`verify_visuals(png, scene)` 一条命令全场景体检——引擎内置每种
material 的视觉指纹（brick 偏红 r-g≥8 / wood 暖棕 / marble 偏冷有纹理 / terrazzo 高方差彩点），
自动定位每个实体、采样、比对，**AI 不用写 expect**。阈值从黄金渲染提取，不拍脑袋。
关键设计：terrazzo 色度只有 2（跟灰面一样）靠方差判据通过——契约按材质定制而非一刀切。
退化图实测：精确抓到 brick（r-g=-2.8、chroma=3.3），其它三个材质零误报。

**v5.8 自动定位**：不用再人工给坐标——传 `entity_id` + `scene`，工具从实体 AABB +
相机参数反投影算出屏幕 region（与 `engine-math::Mat4::look_at` 约定完全一致：
`z=eye-target`、`x=up×z`，注意不是 `forward` 方向，否则左右会反）。默认 `shrink=0.15`
收边避免采到相邻物体。AI 反馈"不猜坐标了"后实测四个立方体定位顺序正确、
砖面退化断言修复前 FAIL / 修复后 PASS。前提：传入 scene 要与实际渲染一致。

闭环实证：AI 用工具断言修复前后两张图，抓到三个真 bug（min_chroma 没进 schema、
is_flat 被渐变骗、dominant 4 档量化无法区分）并全部修掉。`tests/test_visual_probe.py` 固化。

## 语义材质预设（v5.6）

v5.5 图案要 AI 调 `pattern_scale`；v5.6 一个名字出完整材质：
`add_entity(..., material="marble"|"brick"|"wood"|"terrazzo")`。
编码复用保留的 pattern 通道（4..7），零新增 uniform；gbuffer/gpu_driven 两条路径
共享同一份噪声 + 材质函数（hash31/value_noise/fbm/brick 三平面投影）。
brick 正面纯灰的 bug 由 AI 自查发现，修法是按法线选主导平面（地面 XZ / 正面 XY / 侧面 YZ）。
`tests/test_material_loop.py` 固化 AI 只凭能力查询搭出的四材质场景。

## 程序化材质图案（v5.5）

公开仓库没有模型贴图，AI 想提升画面质感需要不依赖外部资产的能力。
`add_entity(..., pattern="checker"|"stripe"|"noise", pattern_scale=3)` 按世界坐标生成图案，
在 gbuffer 纹理采样之后叠加（gbuffer.wgsl / gpu_driven.wgsl 两条路径都支持）。
图案类型/密度走保留的 `tex_params.zw` / `tex_layer.zw`，零新增 uniform。
默认 `pattern=none`，现有场景渲染哈希零回归。

闭环实证：隔离子代理只查 `agx_capabilities` + `field_info("entity.pattern")` 就写出
棋盘地面 + 条纹主体的场景，编译通过、渲染出图、图案可见。`tests/test_pattern_loop.py` 固化。

## AI 能力闭环验证（裸考生实测）

2026-12-02 让隔离子代理只凭文档用三个新能力搭场景，结果发现**能力割裂**：
`add_component` 和 `post.pass_order` 当时只存在于 MCP/JSON 层，AI 写 `.agx` 够不着；
`yield_wait` 存在但 AGX_LANG.md 零覆盖。子代理如实报告"做不到"而非硬编假语法。

修复：把两个能力下沉到 AGX 语言层（`add_component` 编译期展开到 entities[].components；
`post.pass_order` 是唯一接受字符串数组的属性），并补齐 AGX_LANG.md 第 15/16 章 +
BRIEF.md 能力说明。`tests/test_ai_newcap_loop.py` 把闭环固化：AI 写的 .agx 必须能编译、
编译产物含组件/pass_order、且能真渲染出图。

**经验**：能力"能编译"≠"AI 能用"。新能力必须（1）在 AI 实际写的那一层可用、
（2）在 AI 实际读的文档里写明、（3）由裸考生实测验证。

## AGX 协程（yield_wait）

`yield_wait(sec)` 让 AI 写顺序时序脚本，不用把逻辑拆成每帧 if：

```
func _update(dt):
    print("start")
    yield_wait(0.5)
    print("after-half-second")   # 0.5 秒后才执行
```

实现：`Runtime.suspend` 记恢复点（body 数组索引，不依赖行号）+ 到期绝对时间；`step()` 未到期整帧跳过、到期从下一句恢复、跑完标记 `coroutine_done` 一次性结束。与 `timer_done()` 的区别：timer 只查询（逻辑仍每帧跑完）、yield_wait 真挂起后续语句。AGX 能力列表（`agx_capabilities`）已声明。测试：`tests/test_yield.py` + engine-agx 3 个 Rust 单测。

## 可编排后处理链（SRP 缩小版）

`post.pass_order`（`scene.json` 里）是 AI 编排渲染管线的入口：

```json
"post": { "pass_order": ["fog", "ssr"] }
```

- 合法项：`ssr` / `ssgi` / `glass` / `fog` / `motion_blur` / `dof`
- 空数组或缺失 = 默认顺序（零回归）
- 没列出的 pass 不跑；前置条件不满足的（如 `ssr_intensity=0`）自动跳过
- TAA 是链尾历史累积阶段，不参与重排——用 `post.taa_enabled` 控制
- AI 自查：`field_info("post.pass_order")` 看合法值；`tests/test_pass_order.py` 用渲染哈希守着重排/删项真生效

## 双份 shader

`src/shaders/`（诊断 bin rt_probe/rt_demo 用）和 `crates/engine-renderer/src/shaders/`（主渲染器用）是两份副本。改 shader 必须同时改两处，`tests/test_module_boundaries.py::test_shader_copies_in_sync` 用 SHA256 守着。

## 验证命令

**改完引擎第一条命令**（AI 自举回路）：

```bash
python3 tools/dev_loop.py           # 自动定位改动 → 只跑相关 check/test；不构建不渲染
python3 tools/dev_loop.py --dry-run # 先看会跑什么，不执行
python3 tools/dev_loop.py --full    # 加轻量门禁；渲染相关改动才重编+跑渲染基线
python3 tools/check_material_contract.py  # 单独跑材质体检（0.5s），退出码可接 CI
```

**v5.9 材质体检已接入 dev_loop**：改了 shader / 材质相关 crate / 视觉工具时，
默认档就自动跑 `material contract`（0.5s 单一小场景，不是全量渲染基线）。
脚本自带源码新鲜度检查——源码比 release 二进制新时输出 `[SKIP]`（退出码 0）
并提示重编，避免在旧二进制上误判。`--full` 的重编之后会再跑一次体检 + 渲染哈希基线。
触发条件精确匹配材质资产路径（不用 `"material" in path` 宽泛匹配，避免 `docs/material.md`
误触发）；JSON 输出路径允许在仓库外（`/tmp`），不会因 `relative_to` 抛异常。

它从 `git diff` 映射改动到 crate/工具/文档，精准选检查项；改了验收体系本身
（评分器/基线/门禁测试）会醒目警告；输出 JSON 带 `next[]` 告诉 AI 下一步。

```bash
cd native-engine
# 单文件测试（最轻，改哪测哪）
python3 -m unittest tests.test_components -v    # 1 秒
python3 -m unittest tests.test_reflect -v       # 0.1 秒

# 分级门禁（--only 不构建二进制、不渲染；机器吃紧时用这档）
python3 tools/verify_all.py --only docs                 # 0.2 秒
python3 tools/verify_all.py --only rust                 # 2.5 秒
python3 tools/verify_all.py --only rust,python,docs     # 轻量全自检

# 重门禁（按需单独跑，别叠在一起）
python3 tools/verify_all.py --only render               # 渲染基线
python3 tools/verify_all.py --only exam                 # 考试
python3 tools/verify_all.py --html                      # 全量（构建+渲染+考试，很重）

# 模块级编译检查
cargo check -p engine-math                 # 单 crate，2 秒
cargo check --workspace                    # 全 workspace
```
