# Native Engine — 从零用 Rust 写的 3D 引擎底座

**不是游戏。不是 Bevy/UE 的封装。是逐行自己写的渲染管线。**

Rust + wgpu（离屏渲染，无窗口依赖）。所有渲染代码自主可控，AI 能读、能改、能迭代。

**打包 macOS**：`bash tools/package_studio_mac.sh` → `dist/AIGameStudio.dmg`（双击 Studio，
说一句话生成游戏，点试玩直接开原生窗口；生成的 .agx 在
`~/Library/Application Support/AI Game Studio/work/`）。bundle 内自带引擎/编译器/音效/模型，
工作目录用用户可写区——不依赖源码路径。

**桌面端用 Rust（egui/eframe），不是浏览器/Electron**：`crates/studio` 三栏工作台，
12MB 单文件，中文界面，AI 配置 + 生成 → 编译 → VM → 预览 → 原生窗口试玩。
也可无头 CLI：`./target/release/studio --cli --prompt "游戏描述" --name 名字 [--provider mock]`

---

## AI 自迭代闭环 Game Maker（v7.4）

```bash
python3 tools/game_maker.py        # 打开 http://127.0.0.1:8768
```

一句话说需求 → AI 写完整 AGX 玩法代码 → 编译/运行自检 → 你按 WASD 玩 →
点「让 AI 看我玩的」→ AI 看画面+你的移动轨迹自我诊断 → 改代码 → 重跑。
真正做游戏（目标/计分/收集物），不是出片。token 走 llm_config.json（gitignore）。

**三层自检**（编译过 ≠ 能跑）：validate_agx 语法 → compile_agx 有实体 →
VM 跑 3 帧无错。抓到的真 bug：func 缩进在 scene 块里会编出空场景；
AI 用未定义变量会卡 frame 0。失败自动回滚到上一个能跑的版本。

---

## 能力串联（v7.7）：AI 生成的游戏自带声画玩法

studio 的 AI prompt 现在教物理 + 音效 + 网络，实测 AI 生成的收集游戏自动写了
`audio_play("coin")` / `audio_play("level_up")` / `audio_play("select")`。

**试玩真出声**：window 消费 VM events → AudioPlayer → 系统播放器（afplay/aplay，
零 cpal 依赖，找不到播放器静默降级）；同名音效 30ms 节流。播放日志写到
`projects/.audio/last_play.json`，AI 用 MCP `audio_status` 自检"音效到底响没响"。

多人 demo：`games/multi_demo.agx`——本地 WASD 移动，`net_send(seq)` 广播，
远端位置驱动另一实体，两个窗口跑就能同步。

## 三大子系统（v7.6）：RHI / 音频 / 网络

| crate | 能力 | AGX 层 |
|---|---|---|
| `engine-rhi` | 后端选择（Vulkan/Metal/DX12/GL/WebGPU）、能力探测、shader 目标 | `AGX_BACKEND=metal` 环境变量 |
| `engine-audio` | WAV 解码、空间衰减、PCM 混音、限幅导出 | `audio_play("coin")` / `audio_stop` |
| `engine-net` | UDP 房间、位置广播、超时剔除、乱序防护 | `net_send(seq)` / `net_peer("bob")` / `net_alive` |

音效库在 `assets/sfx/`（8 个程序化合成 WAV，无版权风险），AI 用 `audio_library` 查、
`audio_mix` 导出混音自检。三块都零外部运行时依赖（无 tokio/rodio），
保持离屏可导出、AI 可自检的架构。默认行为零回归。

## 物理（v7.5）：AGX 内置纯函数

AI 写玩法直接用，不用手搓包围盒：
- `overlap("player","gem")` → AABB 碰撞 0/1（吃金币判定）
- `dist("a","b")` → 实体距离
- `fall_y(y, vy, dt, floor)` → 重力积分 + 落地夹紧
- `landed(y, floor)` → 是否着地（清零 persist vy）

重力模式：`persist vy=0` → `vy = vy - 9.8*dt` → `player.position.y = fall_y(...)` → `if landed(...): vy=0`。
studio 的 AI prompt 已教这些函数，实测 AI 生成的跳跃游戏全用上了。

## 真能玩的游戏（v7.3）

```bash
python3 tools/game_runtime.py        # 打开 http://127.0.0.1:8767
```

浏览器里 WASD 控制方块移动，右边直接改 AGX 代码（AI 和人看同一份）。
底层是引擎新加的 `--daemon` 模式：GPU 初始化一次，stdin 逐帧收 `{"held":["w"],"dt":0.033}`，
跑 `_update(dt)` → 渲染 PNG。比每次重启 CLI 快 5 倍（0.27s → 0.05s/帧，实测 13 FPS）。
画面/代码双向：人改代码 AI 读得到，AI 改人看得到。

---

## Game Studio · 引导式 AI 游戏创作（v7.1）

产品目标：人不懂做游戏，打开 app 一直点"确定"就出一款游戏；也能跟 AI 对话提方案、切 GUI 改细节。

```bash
python3 tools/game_studio.py          # 打开 http://127.0.0.1:8766
```

4 步向导：**题材**（现成高质量模板）→ **氛围**（天空/雾预设）→ **运镜**（相机路径预设）→ **出片**。
每一步 AI 先给【提案 + 理由】，人点「确定 ✓」才执行——点确定有质感，不是盲点。
右侧常驻对话区：说"做个赛博朋克霓虹雨夜的跑酷游戏"→ AI（LLM）给方案 → 人点确定。
**LLM 看得见画面**：渲染后 AI 能直接看 PNG 自我诊断（"球体过曝/柱顶被切"）再提改进方案。
支持 OpenAI 兼容端点（含腾讯云 Token Plan `hy4-flash`）+ Anthropic；无 key 自动降级规则版。

人和 AI 双向打通：工程落在 `projects/.studio/current_game.json`，AI 用 MCP `load_scene` 读、
`set_entity` 改；GUI 改动 AI 立刻能看到。底层全部复用 `mcp_server` 的 60 个工具。

---

## 人类场景编辑器（v7.0）

AI 用 MCP，人也该有 GUI。浏览器里改场景 → 实时渲染 → 导出给 AI 接手：

```bash
python3 tools/scene_editor.py          # 打开 http://127.0.0.1:8765
```

三栏：左（实体列表 + 全局光照/相机）、中（实体属性：位置/缩放/形状/材质/配方/色相）、
右（实时预览 + AI 协作）。渲染用引擎本体（`native-engine`），所见即所得。

**人机双向闭环**：人导出 `projects/.editor/edited_scene.json` → AI `load_scene(路径)` 继续改；
AI `set_entity(id, set={...})` 改完保存 → 人在浏览器载入。两边对等，不是 AI 专属工具。

---

## 为什么要从零

- UE5.6 有 189 个 Runtime 模块，Lumen 单文件依赖 17 个内部模块，无法剥离移植
- Bevy 是黑盒底座，AI 不理解它的管线思想就没法改
- 从零写，每一行都是我们自己的，AI 完全掌控

**管线结构参考 Epic 公开文档，但不提取代码。**

**模块分层（v4.8）**：引擎拆成 **13 个独立 crate**（`crates/engine-*`），每个有自己的 `Cargo.toml`，`cargo check -p engine-math` 粒度可单独编译（2 秒 vs 全量 24 秒）——这是"模块可单独迭代"的真正基础设施。依赖单向无环：`math`/`scene` 零依赖 → `geometry`/`gltf`/`particles`/`clusters`/`adaptive`/`profiler`/`raytracing`/`capabilities` 算法层 → `renderer`（16 pass 编排 + 22 个 wgsl）→ `window`；`agx` 语言栈独立于渲染。根 `native-engine` 只留 CLI 入口，通过 `pub use engine_xxx as xxx` re-export 保持兼容。`tests/test_module_boundaries.py` 钉住边界（13 crate 齐全、依赖无环、shader 两处副本同步）。

---

## 当前实现（多 pass 管线 + AGX 验收体系）

| 模块 | 文件 | 说明 |
|---|---|---|
| 数学库 | `src/math.rs` | 从零实现 Vec3/Mat4（含 orthographic），不依赖 glam |
| 程序化几何 | `src/geometry.rs` | 立方体/平面/球/圆柱/圆锥/圆环（带 UV），支持柱廊、尖塔、光环等布景 |
| **glTF 解析器** | `src/gltf.rs` | **从零解析 glTF 2.0：多 buffer / 多 mesh / 多 primitive / 节点层级 TRS / 逐材质纹理 / **骨骼动画（JOINTS_0/WEIGHTS_0 + skin + animation 关键帧）**，不依赖 gltf crate；u16/u32 索引统一升 u32；无 NORMAL 时自动算法线** |
| 模型资产 | `assets/models/` | **7 个 PBR 模型 + 1 套建筑模块**（SciFiHelmet / Corset / WaterBottle / BoomBox / Avocado / DamagedHelmet / **Fox 骨骼动画** / FortModule），纹理压到 1024px，每个目录附 `LICENSE.txt` |
| **场景数据模型** | `src/scene.rs` | **AI 写 JSON 就能搭场景，不改 Rust 代码**；含 `camera.path` 运镜轨道求值 |
| 阴影 Pass | `src/shaders/shadow.wgsl` | 光源视角深度图，PCF 3x3 采样；正交范围按场景尺寸自适应（大场景不再截断） |
| **硬件 RT 阴影** | `src/raytracing.rs` + `src/shaders/rt_shadow.wgsl` | **v4.3**：静态几何烘世界空间顶点 → BLAS/TLAS → ray query 逐像素 visibility，通过 binding 13 进入 Lighting，与 shadow map **取更暗者**参与 BRDF 合成（直接替换会丢地面投影，实测过）。GPU 支持 `EXPERIMENTAL_RAY_QUERY` 时构建，`AGX_NO_RT=1` 优雅回退；`post.rt_shadow_debug=true` 才执行，默认零开销、存量画面完全一致。`tests/test_rt.py` 运行时门禁守住 limits/BLAS_INPUT/回退路径。边界：二值阴影、动画 mesh 不进 AS（wgpu 30 实验性 API 限制，详见「诚实状态」） |
| **GBuffer Pass** | `src/shaders/gbuffer.wgsl` | **延迟渲染**：3 张 MRT 存材质（A=法线+valid / B=金属度·粗糙度·自发光 / C=BaseColor+AO），含 glTF 纹理采样 |
| **SSAO Pass** | `src/shaders/ssao.wgsl` | **接触阴影**：简化版 GTAO（8 方向×4 步），复用 GBuffer 法线+深度，输出单通道 AO |
| **Lighting Pass** | `src/shaders/lighting.wgsl` | **全屏延迟光照**：从深度重建世界坐标 → Cook-Torrance BRDF → 方向光 + **点光源数组** + **SSAO** + 阴影 + 天空 + 雾 → 线性 HDR；天空含**程序化大气渐变 / 晨昏 / 太阳月亮盘 / 星空 / FBM 云层**，日夜循环同步驱动方向光与雾色。**v4.5 贴花**：scene JSON `decals` 数组（位置/半尺寸/法线/颜色）在光照阶段按法线过滤混入 albedo，UE DecalRendering 缩小版，最多 32 个、无贴花零开销 |
| **Particle Pass** | `src/shaders/particles.wgsl` + `src/particles.rs` | **GPU billboard 粒子**：CPU 按 time 确定性求值（无跨帧状态，视频逐帧连续）→ storage buffer → 面向相机四边形 → 软光点/火星/烟雾/星芒四种衰减，加法混合进 HDR，读深度被几何体遮挡；`particles` 场景数组，5 个语义预设 |
| **Motion Blur Pass** | `src/shaders/motion_blur.wgsl` | **屏幕空间运动模糊**：深度重投影求屏幕速度 → 沿速度 gather 采样 + 深度权重防前后景串色；用稳定矩阵的 `time-dt` 重建上一视频帧相机，离屏逐帧视频同样有效；默认关闭，速度 <1px 自动直通 |
| **TAA Pass** | `src/shaders/taa.wgsl` | **时序抗锯齿**：Halton jitter + 深度重投影 + 3×3 邻域 clamp（防 ghosting）+ 指数混合；离屏 8 帧累积、窗口跨帧累积 |
| **SSR Pass** | `src/shaders/ssr.wgsl` | **屏幕空间反射**：24 步几何射线 + 世界空间深度比较 + 3×3 降噪，Fresnel/粗糙度/metallic 混合；默认关闭，`ssr_showcase.json` 有演示 |
| **SSGI Pass** | `src/shaders/ssgi.wgsl` | **屏幕空间全局光照**：4 条余弦半球射线 × 16 步屏幕步进采场景色反弹 → À-Trous 双边降噪（深度/法线/luma 三权重）→ 乘接收面 albedo 合成；`post.ssgi_intensity` 控制，0=直通 |
| **Glass Pass** | `src/shaders/glass.wgsl` | **屏幕空间折射玻璃**：GBuffer 法线折射 + 投影终点采样背景 + R/G/B 三通道色散 + 9-tap 磨砂模糊 + Fresnel 反射；实体 `glass>0` 启用，`post.glass_*` 调 ior/色散/模糊/厚度，无玻璃时直通 |
| **Volumetric Fog Pass** | `src/shaders/volumetric_fog.wgsl` | **体积雾/体积光**：16-24 步 ray marching + 指数高度衰减 + shadow + HG 相位散射；语义预设一键切换 |
| **DOF Pass** | `src/shaders/dof.wgsl` | **景深**：带符号 CoC + 16 点 bokeh 采样，TAA 平滑采样噪点；`post.dof_enabled` 开关 |
| **Exposure Pass** | `src/shaders/exposure.wgsl` | **自动曝光**：16×16 稀疏采样求平均亮度 → 中灰目标 → 对数域指数自适应（明暗速度不对称）；1x1 纹理纯 GPU 无 readback |
| 后处理 Pass | `src/shaders/post.wgsl` | 亮度提取 → 分离式高斯模糊 → bloom 合成 → ACES |
| 渲染器 | `src/renderer.rs` | 16 pass 编排、动态 uniform（512 slot）、**一 primitive 一 draw**、HDR/LDR、可复用（离屏/窗口共用） |
| 原生窗口 | `src/window.rs` | winit 0.30 ApplicationHandler + 交互（拖拽/滚轮/WASD/ESC） |
| 入口 | `src/main.rs` | 离屏/窗口模式分发、app bundle 场景路径解析 |
| **AI 工具层** | `tools/mcp_server.py` | 54 个 MCP 工具，AI 不写 Rust 就能建场景/运镜/调天空/撒粒子/渲染/打包 |
| 场景模型 | `tools/scene_model.py` | Python 侧场景 schema、预设、校验（对齐 Rust scene.rs） |
| **数据化运镜** | `tools/camera_path.py` | 三次 Hermite 自动切线（UE Sequencer 简化版）+ 5 个运镜预设 + 俯视轨迹 SVG |
| **可视化编辑器** | `tools/camera_editor.html` | 浏览器里拖动关键帧/看通道曲线/导出 `camera.path`，AI 生成初稿后人工微调 |
| **考题出图工具** | `tools/render_exam.py` | `.agx` 答案 → PNG/MP4（VM 逐帧推进，与评分 trace 同源）；支持真 4K + 画面证据 JSON |
| **画面证据审计** | `tools/exam_gallery.py` | 一条命令给全部 20 题出图 + 5 列 contact sheet 总览 + gallery.json 清单；支持 `--only` / `--answers` 审计考生答案。把"trace 全绿≠画面语义正确"的教训变成可复用审计入口（REPORT 第 50 节） |
| **考场统一入口** | `tools/exam_cli.py` | `list` / `brief` / `grade` / `render` / `capabilities` 五条子命令，AI 考生一条命令列题、读题、自查、出图、查签名；评分与 `grade_exam.py` 同源 |
| **一键验收** | `tools/verify_all.py` | 一条命令跑完 8 道门禁（Rust/Python 套件/考试/裸考生答案/考生答案回归/渲染基线/文档门禁/全量样例），输出 JSON + 终端摘要 + 单文件 HTML 报告；退出码可直接接 CI |

**多 pass 链**（对齐 UE5.6 的延迟渲染 + 后处理架构）：
```
ShadowDepths → GBuffer(MRT×3) → SSAO → Lighting(延迟+程序化天空) → Particle(billboard) → SSR(反射) → SSGI(间接光) → Glass(折射) → VolumetricFog(体积雾) → MotionBlur(速度模糊) → DOF(景深) → TAA(时序) → Exposure(自动曝光) → Bright → BlurH → BlurV → Tonemap
```

**为什么是延迟渲染**（参考 UE5.6 公开架构后的决策）：
- UE 的 GBuffer 编码把材质拆进多张 RT，光照放到全屏 pass 做
- 收益：**光照与物体数解耦**——加光源只多算一次光照 pass，不重画几何体
- 落地：场景 JSON 的 `lights` 数组（最多 4 个点光源）走 `add_light` MCP 工具；方向光仍走 scene.light
- GBuffer 通道布局对齐 UE：A=`EncodeNormal`=N*0.5+0.5，B=(Metallic,Specular,Roughness,Emissive)，C=BaseColor+AO

**着色器公式（源码实证）**：
- Filament `surface_brdf.fs`：D_GGX / V_SmithGGXCorrelated / F_Schlick
- Filament `ToneMapper.cpp`：ACES RRT+ODT 拟合 `a=2.785085, b=0.107772, c=2.936045, d=0.887122, e=0.806889`
- UE `ExponentialHeightFog`：基于距离+高度的指数雾
- UE `SkyAtmosphere`：天顶→地平线渐变 + Mie 太阳光晕近似

---

## 迭代路线（按 UE 源码提炼的 pass 顺序）

- [x] Base Pass（PBR 直接光照 + 半球环境光）
- [x] 深度测试
- [x] 阴影贴图（UE `RenderShadowDepthMaps`，PCF 3x3）
- [x] 天空大气（UE `RenderSkyAtmosphere` 简化版 + **程序化日夜循环：大气渐变/云层/星空/日月盘**）
- [x] 高度雾（UE `ExponentialHeightFog` 简化版）
- [x] 后处理链：Bloom + ACES tone mapping（按 UE `EPass` 枚举顺序）
- [x] 数据驱动场景（JSON → 实体，AI 写 JSON 搭场景）
- [x] 打包 dmg（验证过）
- [ ] FrameGraph（依赖驱动的 pass 编排，UE `FRDGBuilder`）
- [x] SSAO（简化版 GTAO，接触阴影）
- [x] SSR（屏幕空间反射，射线步进 + Fresnel 混合，默认关闭可开启）
- [x] TAA（Halton jitter + 重投影 + 邻域裁剪）
- [x] Eye Adaptation（自动曝光：平均亮度 + 对数域自适应 + 明暗速度不对称）
- [ ] Nanite 式虚拟几何体（可见性→光栅化→着色三阶段）
- [ ] Lumen 式 GI（Screen Probe 思想，不抄代码）
- [x] 原生窗口（winit 0.30）+ 交互 + dmg 打包双击启动
- [x] MCP 工具层（26 工具，AI 通过工具调引擎 + 像素诊断自测闭环）
- [x] 程序化天空 + 日夜循环（5 预设，`full-day-cycle` 5 秒走完一天，光照/雾色同步）
- [x] 粒子系统（确定性 CPU 模拟 + GPU billboard，5 预设：萤火/火星/雪/尘埃/能量雨）
- [x] 屏幕空间运动模糊（深度重投影 + gather 采样，离屏视频逐帧有效）
- [x] 骨骼动画（Fox CC0，CPU 蒙皮 + glTF animation 采样）
- [x] glTF 2.0 模型接入（自研解析器 + PBR 纹理采样 + AI add_model 工具）
- [x] 数据化电影运镜（`camera.path` + UE Sequencer 式三次 Hermite 自动切线 + 5 个语义预设）
- [x] 可视化关键帧编辑器（浏览器拖帧、曲线预览、导出场景 JSON）

---

## AI 工具层（MCP）—— 为 AI 而生

**AI 不写一行 Rust，通过 52 个结构化工具 + 3 个 prompt 调完整引擎**：

```
scene_templates → load_template（一键成品场景）→ render（看图+诊断+结构化 patch）
    → patch_scene（批量原子改参）→ preview（试参不污染场景）→ undo（改坏回退）
    → apply_camera_path（装运镜轨道）→ describe_camera_path（查轨迹）→ render(time=...) 抽查
    → apply_sky_preset（程序化天空/日夜循环）→ apply_particle_preset / add_particles（撒粒子）
    → 满意后 launch_window / package(dmg)
```

| 工具 | 作用 |
|---|---|
| `list_capabilities` | 形状/场景字段/预设/模型/上限、工作流、相机配方 |
| **`scene_templates` / `load_template`** | **4 个完整场景蓝图（shrine / showcase / void-garden / asset-gallery），一键加载可渲染成品** |
| **`fog_presets` / `apply_fog_preset`** | **5 个体积雾语义预设（morning_mist / god_rays / night_fog...），AI 一句切换得成品雾效，不用推裸参数** |
| `new_scene` | 建场景，preset 选视觉基调（mist-mountain/sunset/night/studio） |
| `set_scene` | 单字段设置（点分路径）；多字段请用 `patch_scene` |
| **`patch_scene`** | **批量原子修改：一次设多字段+加实体/模型/灯+删实体；失败不留半成品** |
| **`undo`** | **撤销上次变更，最多回溯 32 步（改坏了放心试）** |
| `add_entity` / `remove_entity` | 增删实体（emissive 触发 bloom） |
| **`add_model`** | **7 个内置模型按名字加载（含 22 组件城堡模块），自动转正并套默认缩放；实体可指定 `primitive` + `ignore_node_transform` 做模块化拼装** |
| **`add_light`** | **加点光源（最多 4 个），延迟渲染下不增加几何 pass 成本** |
| **`sky_presets` / `apply_sky_preset`** | **5 个程序化天空预设（clear-noon / golden-hour / blue-hour / starry-night / full-day-cycle）；日夜循环自动同步方向光、太阳盘与雾色，可 undo** |
| **`particle_presets` / `apply_particle_preset`** | **5 个粒子预设（fireflies / embers / snowfall / dust-motes / energy-rain），按语义撒粒子不推裸参数，可整轨覆盖** |
| **`add_particles`** | **直接配发射器：position/direction/spread + gravity/wind/turbulence + 颜色渐变 + kind；全场 4096 粒上限** |
| `validate` | 校验实体数/形状/粒子/天空字段 |
| **`render`** | **画面（image content）+ 构图诊断 + `suggested_patch`（可直接喂给 patch_scene）；`preview={...}` 临时试参不改当前场景** |
| **`camera_path_presets` / `apply_camera_path`** | **5 个运镜预设（绕拍推进/推轨/升降/环绕/硬切），可整轨平移参数；一键装轨道，可 undo** |
| **`describe_camera_path`** | **关键帧表 + 采样点 + 俯视轨迹 SVG；`time=` 可查任意时刻相机值** |
| `scene_state` | 场景 JSON + 渲染历史 + 上次诊断 |
| `launch_window` | 启动原生窗口交互 |
| `package` | 打包 dmg |

**关键闭环**：`render` 同时给两样东西——
1. **画面本身**：标准 MCP image content，支持视觉的 AI 直接看图（老客户端仍读 `content[0]` 的 text，不受影响；`include_image: false` 可关）。
2. **构图级诊断**：`grid_luma`（3×3 区域亮度）判断主体是否突出、`tone` 判断曝光分布、`dominant` 判断氛围是否跑偏，并给出**结构化 `suggested_patch`**——AI 不用把文字建议翻译成参数，直接 `patch_scene(**suggested_patch)` 即可。

实测有效：AI 按默认相机建模型场景时诊断报"主体不显著、单一颜色占 98%"，按建议把 distance/height/target_y 调成 4.5/1.2/1.0 后，中心亮度对比从 9 升到 52、主色占比降到 85%，诊断转为正常。这解决了早期"只看三个数字、画面歪了还说正常"的盲区。

**SSR 接 HZB 探索：主动回滚（2026-11-29）**：用户选了这个方向，实测两次后回滚并记录原因。根因：现有 HZB 是 **max pyramid**（WebGPU depth 0=近1=远，max=最远=天空主导），适合遮挡剔除的保守判断；SSR 跳过需要 **min pyramid**（区域最近几何）。用 max 做 SSR 判断导致反射大面积丢失（一致率 92.8%→46.9%）。正确路径需新增独立 min pyramid + 2 pipeline + temporal 验证，是独立工程不是几行改动。记录在 `docs/hzb.md`，基线哈希全一致确认零残留。诚实回滚 > 交付坏功能。

**VM 架构改造 v0.3（v61）**：长测试考生指出的缺口补上了——`enemy[i].position.y` 运行时实体索引。Expr 新增 `EntityIndex`，VM 按 `id = base + idx` 查实体（与 v0.2 动态 id 约定一致）。siege 的 12 行逐行更新 → 1 行 for，59→49 行，600 帧逐帧零差异。踩坑：初版把 `spots[i]` 数组访问误认成实体索引，snake/tetris 挂掉；修法靠 `]` 后是否跟 `.` 区分 + pos 回退，加回归守护。至此长测试三代语法闭环：手写 12 行 → v0.2 动态 id → v0.3 运行时索引。

**长测试 AI 实测（v60）**：独立考生从零答 siege，PASS 11/11——两个新语法都用上了。但独立评分第一次直接崩：评分器硬编码读参考答案私有后缀 `kills_out`，而 AI 按 brief 声明写 `total_kills`——典型 False Negative。修 `trace_var_any()` 做候选名兼容 + 测试守护。考生还诚实报出"动态 id 只帮到 _ready，_update 里 12 行仍要逐行写"（VM 无运行时实体索引），判断不做（改 VM 架构收益/风险不划算），记为已知边界。三轮独立 AI 实测（5 小游戏 + 3 算法 + 1 长测试）全过。

**AGX 语法增补 v0.2（v59）**：长测试暴露的两个真缺口补上了——① `elif` 多分支（AST 层落成嵌套 If，codegen/vm 零改动）；② 动态实体 id：`"enemy"+str(i)` 编译期折叠出唯一 id（for 展开一行生成 12 敌，替代手写 12 行）。求不出的 id 明确报错，不再静默撞名。siege 参考答案已用新语法从 68 行压到 59 行、行为不变；旧语法全兼容（Python 151 / Rust 64 测试全过）。

**长测试类型（v58）**：新增第 9 道题 `siege`（波次围城）——14 实体大场面 + 600 帧 3 波长流程，考 AI 的大规模编排与长时状态稳定性。探索中发现两个 AGX 真缺口：实体 id 不接受动态表达式（`"bot"+str(i)` 被吞成默认名）、不支持 `elif`（状态机要嵌套 else+if）。评分器两类考点独立断言，负向测试分别抓到"敌人静止"和"状态每帧重置"。当前 9/9、78/78 检查点。

**3D/FPS 考题上线（v57）**：AI 考试从 5 道 2D 小游戏升级到 8 道——新增 3 道经典 3D 算法题：射线-球相交命中判定（raycast）、FPS 移动+重力跳跃+AABB 碰撞（fps_move）、追逐 AI 的 Seek+Arrival 向量数学（chase_ai）。评分器从 trace vars 读 `hit`/`ray_dist`/`nx`/`speed`/`caught` 等中间量验证**算法真的算了**而非硬编码。负向测试证明区分度：去掉归一化或让敌人静止都会扣分。当前 8/8 满分、67/67 检查点。

**AO 关闭跳过 SSAO（v56）**：`ao_intensity=0` 时 SSAO shader 恒输出 1.0，但 pass 照跑（1.83ms）。现在跳过并用空 pass 清 AO 纹理为 1.0；`ao=0` vs `0.0001` 像素一致 99.57%。新增 `ao-disabled-demo` 基线场景守住该路径。TAA 直通白花 2.9ms 的问题按架构思路解决：新增 `make_post_input_bgs(source)` 按运行时 current 重建下游 bg，`taa_enabled=false` 时跳过整个 pass。严格验证（旧路径编译存档 vs 新路径）100% 像素一致，TAA Pass 2.92ms→0。踩坑：cp 恢复源码 mtime 不变 cargo 不重编译，第一次对比是假阳性，必须 touch 强制重编译。

**GPU 实测驱动的性能优化（v55）**：`gpu_profile.py` 实测发现 Luminance+Bright/BlurH+BlurV 占 demo 场景 **54% GPU 时间**，且在 `auto_exposure=false` / `bloom_intensity=0` 时**照跑不误**（输出被丢弃）。renderer 现在按开关跳过这些 pass，composite shader 在 bloom=0 时短路采样。关掉两效果的场景 ~20ms→~8ms（**-60%**），画面保真（14 基线哈希不变，bloom=0 vs 0.0001 像素一致 99.995%）。自适应质量档位同步改成数据驱动：medium 加关自动曝光、low 加关 bloom，baseline 扩到 7 项可精确恢复。

**检索去噪（v54）**：`search("水晶塔")` 曾命中 `demo`/`pointlights`——只因描述里有 bigram"水晶"，AI 会以为找到资产而选错主体。改为按空格拆概念单元、要求**单元完整命中**且信息量权重 ≥50%（中文单字1/二字2/三字以上3/英文2）。现在编造资产明确 `found=false`，"铁塔"精确命中 eiffel-light 第一，"塔"仍可用。`compile_scene(subject=...)` 复用同一检索，也跟着不再拿无关资产凑数。`TestToolContract` 新增 2 项守此行为。

**端到端冒烟测试（v53）**：`tests/test_e2e_ai_flow.py` 把上一轮的手动实测固化为可重复门禁——单会话内走完 健康自查→能力发现→声明式编译→执行→检索→校验→体检→渲染诊断→出片→存档，每步断言可操作性，产物自动清理。写测试时又踩一个坑：每个工具各起进程会让 `_ensure_scene()` 造空白场景，诊断看不到 compile_scene 装的轨道而误报；必须用**单进程批量请求**模拟真实 MCP 会话。顺手修 `engine_health` 顶层 `release_binary` 缺失（文档教 AI 用这个字段，实际只在 checks[] 里，顶层 None 会误判）。

**端到端 AI 实测（v52）**：模拟 AI 走完整链路（发现→编译→执行→搜索→校验→体检→渲染诊断→出片→存档），抓到两个真卡点并修复：① `search('塔')` 返回"查询为空"——中文分词正则 `{2,}` 把单字过滤了，铁塔 tags 里明明有"铁塔"；② compile_scene 装好 closeup+dolly_in 轨道后，诊断仍无脑建议 `model_closeup`，应用后主体对比从 2% 降到 0%（更糟）——`diagnose()` 现在检测 `camera.path`，有轨道时改建议 `frame_subject` 而非覆盖取景。修复后整条链路全通、MP4 正常产出。两项由 `TestToolContract` 守住。

**字段级查询（v51）**：`list_capabilities(brief=true)` 早就能省上下文（5426→1310 字符），但中间层缺位——`scene_fields` 只给当前值（`tone_mapper: "aces"`），AI 看不到合法枚举（还有 agx/punchy）。新增 `list_capabilities(field="post.tone_mapper")`：单字段返回类型/合法值/范围/默认值/说明，254 字符，设值前查一眼，不用先犯错再从报错里学。`FIELD_META` 枚举与 `src/scene.rs` 的 match 分支由测试同步校验，防止漂移。

**工具契约（v50）**：AI 调错工具时必须能自愈。此前 `patch_scene(path=..., value=...)` 会返回 `ok:true` 却什么都没改，缺 `id` 直接 KeyError 断连——AI 无法察觉失败。现在 `handle_tool` 入口统一校验：缺必填给 `example` 可照抄、未知参数给最相近建议（`path → set`）、enum 非法给 `allowed`、工具内部异常兜底成结构化错误。所有失败都带 `ok:false` + `error` + `next`。契约由 `tests.test_mcp.TestToolContract`（7 项）锁住，`known_pitfalls.json` 同步记录。

**接入 WorkBuddy**：在 `~/.workbuddy/mcp.json` 的 `mcpServers` 里加：
```json
"native-engine": {
  "command": "python3",
  "args": ["/绝对路径/指向你的仓库/native-engine/tools/mcp_server.py"]
}
```
（我没有擅自改你的全局配置，按需要自行添加。）

**迭代体验（本轮重点）**：AI 的痛点不在"能搭场景"，在"迭代笨拙"。这轮补了四块——
- **批量原子改**：`patch_scene` 一次请求改完多个字段/实体/灯，失败则整体回滚
- **可撤销**：所有变更自动快照，`undo` 连按可回退 32 步，AI 敢试错
- **无污染预览**：`render(preview={...})` 临时套参渲染，当前场景不动——A/B 测试不用手动记原值
- **成品模板**：3 个完整场景（不是只有光雾预设），从零起步变成"加载再微调"

另外暴露了 MCP `prompts/list`（`build_scene` / `iterate_scene` / `cinematic_video`），AI 客户端可直接拉取工作流，不只靠工具 description。

**数据化运镜（本轮重点）**：以前运镜轨迹写死在 `render_video.py` 的 Python 常量里，AI 改不了、人工也看不见。现在关键帧是场景数据 `camera.path`：

```json
"camera": {
  "path_duration": 3.0,
  "path": [
    {"t": 0,    "yaw": -42, "distance": 12, "height": 2.4, "target_y": 1.75, "fov": 44, "easing": "cubic"},
    {"t": 0.35, "yaw": -15, "distance": 9.5, "height": 2.1, "target_y": 1.70, "fov": 42, "easing": "cubic"},
    {"t": 1,    "yaw": 22,  "distance": 6.3, "height": 2.2, "target_y": 1.60, "fov": 38, "easing": "smooth"}
  ]
}
```

插值内核采用三次 Hermite + 自动切线（极值压平防过冲），这是 UE Sequencer 同类做法；公开头文件中的 `RCIM_Cubic` / `CalcSmartTangent` 可参考。`easing` 支持 `cubic`（默认，最顺）/ `smooth`（零切线）/ `linear` / `hold`（硬切）。**Rust 引擎与 Python 工具共用同一套公式**——`render(time=...)` 和 `render_video.py` 看到的是同一条轨道。

`tools/camera_editor.html` 是配套的浏览器编辑器：载入场景 JSON → 俯视图拖关键帧、看四条通道曲线 → 导出 JSON；AI 先用 `apply_camera_path` 出初稿，人工微调后把 `camera.path` 贴回对话。

**电影级演示**：`scenes/sanctum.json` 是主推演示——暗调神殿 + 悬浮自转的 SciFiHelmet + 双层发光圣环 + 冷青水晶 + HDRI 暮色天空。用 `python3 tools/make_sanctum.py` 生成，`python3 tools/render_video.py scenes/sanctum.json output/sanctum_reveal.mp4 --frames 120 --fps 24` 出片。运镜 8 秒四段：17.5m 远景穿柱廊 → 12.5m 侧移 → 7.2m 推进 → 5.6m 大特写，帧间像素变化 70~91%，镜头真实推进。老场景 `cinematic_shrine_v2.json` 仍可渲染；没有 `camera.path` 时脚本回退到内置轨道。

**HDRI 环境贴图**：场景可选 `env_map`（equirectangular PNG，相对项目根）+ `env_intensity`。Lighting pass 用它做天空和金属反射——纯色天空下金属像塑料，换成真实 HDRI 后高光和反射才有内容。`assets/hdri/` 放一张 CC0 暮色贴图 `aarfontein_dusk`（Poly Haven，附 LICENSE）。源文件是 Radiance `.hdr`，用 `tools/hdr2png.py` 做 RGBE 解码 + Reinhard tonemap 转 PNG（引擎的 `image` crate 不解 HDR）。**HDRI 仅场景显式声明时启用**，存量场景外观不变。地面雾色与天空地平色对齐后，地平线硬边消失。

**资产库（5 个 CC0 模型 + 1 个旧样例）**：全部来自 Khronos 官方 `glTF-Sample-Assets`，许可证随模型存在 `assets/models/<Name>/LICENSE.txt`：

| AI 名字 | 模型 | 特点 |
|---|---|---|
| `damaged-helmet` | DamagedHelmet | 15K 顶点、5 张 PBR 贴图（原样例，含 CC BY-NC 部分，商用请换 CC0 模型） |
| `scifi-helmet` | SciFiHelmet | **70K 顶点、4 张 1024px PBR 贴图**，本轮新增的高模验证 |
| `corset` | Corset | 织物材质，11K 顶点 |
| `water-bottle` | WaterBottle | 透明/金属混合材质 |
| `boombox` | BoomBox | 复杂多材质工业品 |
| `avocado` | Avocado | 小型静物，适合近景 |

原始 glTF 单位差异极大（Corset 高 0.058，SciFiHelmet 高 2.9），AI 用 `add_model(id, model="corset")` 时会自动套 `MODEL_SCALES` 归一到 0.8~2 个世界单位。场景模板 `asset-gallery` 一次摆出 5 个模型。为兼容 7 万顶点高模，解析器与渲染链路把索引从 u16 统一升到 u32（`wgpu::IndexFormat::Uint32`），并修正了此前把 u32 索引先转 f32 再截断的溢出 bug。

**大场景（模块化拼装）**：`assets/models/FortModule/` 是 Poly Haven CC0 的城堡模块——22 个建筑组件、45 个 primitive、28K 顶点，每块都有真实砖石拓扑与 PBR 贴图。原资产是"模块展示布局"（散落在 50×50 米），我们给场景实体加了 `primitive` / `ignore_node_transform` 字段，AI 不改 Rust 就能重新摆位：`python3 tools/assemble_fort.py --name fortress` 生成 `scenes/fortress.json`（46 实体 / 45 个建筑模块），`render_video.py` 渲染 96 帧运镜。这也验证了 glTF 管线的完整升级——多 buffer、多 mesh、多 primitive、节点层级 TRS、逐 primitive 材质，单模型 45 个 submesh 各自独立 draw。实体上限从 16 提到 96（uniform buffer 512 slot = 256 实体）。

**拼装对齐的关键**：模块旋转后几何中心也要跟着旋转——`pos = target - Ry(yaw) * center`。早期版本直接减原始 center，墙段旋转后整体偏移，接缝永远对不上。当前按八边形摆放：半径 17.6m 时边长 14.58m，正好等于资产墙段实长 14.56m，墙段首尾闭合；8 个转角落在顶点、4 座圆塔在交替顶点外缘。

**程序化几何贴图**：实体新增 `texture` 字段（路径相对项目根），plane 的 UV 按每 10m 一块重复，城堡地面因此铺上了同资产的石砖贴图，不再是一块纯灰平面。注意雾参数必须从 `scene.fog` 读（`start` / `max_distance` / `scatter_g` / `inscatter`），写进 `post` 会被 `scene.rs` 静默忽略——这条坑已踩过。阴影正交范围改为按场景实体自适应，固定 ±12m 会在大场景上产生锯齿状阴影边界。

**骨骼动画**：`assets/models/Fox/` 是 Khronos 官方的带蒙皮模型（24 骨骼 / 1728 顶点 / 三段动画 Survey·Walk·Run，CC0 + CC-BY 混合授权见 `LICENSE.txt`）。场景实体加 `animation`（动画名）与 `animation_speed` 字段即可播放：`scenes/fox-run.json` 用低机位侧移运镜拍狐狸在月夜石台上奔跑，`python3 tools/make_fox_demo.py` 生成，`render_video.py` 出片。实现走 **CPU 蒙皮**——1728 顶点每帧变换成本可忽略，因此不用改 Vertex 结构、shader stride 或 uniform：解析器读出 JOINTS_0/WEIGHTS_0、inverseBindMatrices 与关键帧，四元数 slerp 采样后逐顶点混合，写回 vertex buffer。固定机位三帧对比证实动画独立生效（狐狸区域像素差 5~9），不是相机运动的假象。

**玻璃折射**：借鉴 rust-glass 的 Liquid Glass 思路但做成**场景材质**而非 UI 框架（框架自带 winit 事件循环，与我们接管窗口的引擎冲突）。新增 Glass pass 插在 SSR 与 Fog 之间：per-entity 的 `glass` 值经 `params.y`→GBufferC.a 透传给 shader，用 GBuffer 法线把视线折射进玻璃、把射线终点投影回屏幕采样背景，R/G/B 用不同 ior 产生色散彩虹边，9-tap 圆域做磨砂，近黑的折射样本按亮度回退到反射（全内反射近似）。`scenes/glass-orbit.json` 是演示——彩色发光柱廊前的大玻璃球把背后的红橙黄绿蓝紫柱扭曲放大，`python3 tools/make_glass_demo.py` 生成，`render_video.py` 出片。球心残留一个小的暗核是**单层屏幕空间折射的固有局限**（射线采到玻璃自身背面），已如实记录。

**屏幕空间全局光照**：SSGI 取自 GitHub `panxinmiao/myth`（Apache-2.0）的算法思路——它的完整实现依赖 HiZ 金字塔、PMREM、velocity buffer，我们一概没有，所以只摘了 À-Trous 边缘感知降噪（深度/法线/luma 三权重双边滤波），射线部分复用自研 SSR 的屏幕步进改成余弦半球采样。每像素 4 条射线（离屏逐帧独立进程，没法靠时域累积降噪），frame seed 用渲染时间驱动让视频帧间噪声去相关。`scenes/ssgi-room.json` 是开/关对照：暗室三面彩色墙把中央灰球染成红/绿/蓝，关闭时灰球纯黑。`tools/make_ssgi_demo.py` 生成，主推神殿场景也已开 `ssgi_intensity=1.2`（暗柱从纯黑浮出形体）。**局限**：无时域累积、无 HiZ、miss 回退到程序化天空而非 PMREM，噪点比 Lumen 明显，已如实记录。

**验证**：Python 54/54（含大场景拼装、地面贴图、HDRI 资产与场景开关、骨骼动画字段、Glass/SSGI pass 渲染与存量场景直通）、Rust 8/8（含 Fox 蒙皮解析与顶点变换回归、全量模型解析与索引越界）。神殿演示 120 帧/24fps/960×540/1.4MB（含 SSGI），狐狸动画演示 120 帧/24fps/0.9MB，玻璃折射演示 120 帧/24fps/0.8MB；旧资产陈列馆回归正常。33 张模型纹理全部校验通过。

**授权说明**：Sponza（Crytek 受限许可）和 VirtualCity（仅允许 glTF 工具测试）**未被使用**；库中资产为 CC0 与 CC-BY，逐个附 `LICENSE.txt`。

**仓库卫生**：验收截图只留在本地 `output/`，已从 git 移除并加忽略规则——二进制证据不入库，仓库只放代码、文档和运行必需资产（DamagedHelmet 纹理）。

---

## 运行

```bash
# 离屏模式：输出 PNG（截图自测）
cargo run --release -- output/render.png scenes/demo.json 1.5

# 原生窗口模式：macOS 窗口 + 实时交互
cargo run --release -- --window scenes/demo.json
# 或简写 -w

# glTF 模型场景（DamagedHelmet，真实 PBR 纹理）
cargo run --release -- output/model.png scenes/model_demo.json 1.5

bash tools/package_mac.sh                      # 打包成 .app + .dmg
python3 -m unittest discover -s tests          # 5 项管线回归测试
cargo test                                     # 4 项相机交互单测
```

### 窗口交互

| 操作 | 效果 |
|---|---|
| 鼠标左键拖拽 | 旋转相机（yaw/pitch，pitch 自动 clamp） |
| 滚轮 | 缩放距离（3~60 单位） |
| WASD | 水平平移相机目标 |
| Q / E | 下降 / 上升 |
| 空格 | 重置相机到场景默认 |
| ESC | 退出 |

标题栏实时显示场景名、实体数、FPS。实测 **120 FPS**（原生 Metal 后端）。

### app bundle

`bash tools/package_mac.sh` 产出 `dist/NativeEngine.dmg`（3.5MB）。
- 场景 JSON 打包进 `Contents/Resources/scenes/`
- 双击 app 无参数启动 → 自动进窗口模式
- 命令行带参数启动 → 走离屏/指定场景模式

**踩坑记录**：winit 0.30 用 `WindowAttributes` 替代了 `WindowBuilder`，事件模型改成 `ApplicationHandler` + `EventLoop::run_app`；wgpu 30 的 `queue.present(tex)` 接管 surface texture 所有权；surface 默认格式是 `Bgra8UnormSrgb`，与 shader 手动 gamma 重复 → 强制改成 `Bgra8Unorm`。

**场景 JSON 格式**（AI 通过写这个文件搭场景）：
```json
{
  "camera": {"distance": 14, "height": 7, "target_y": 2, "fov": 50, "orbit_speed": 0},
  "light":  {"direction": [0.5, 0.85, 0.3], "intensity": 4.2, "sun_disc": 1.8},
  "fog":    {"color": [0.68, 0.77, 0.84], "density": 0.018},
  "post":   {"bloom_threshold": 0.7, "bloom_intensity": 1.4, "exposure": 1.0},
  "entities": [
    {"id": "orb", "shape": "sphere", "radius": 0.9,
     "position": [0, 1.6, 1.5], "color": [0.85, 0.88, 0.92],
     "metallic": 1.0, "roughness": 0.12, "spin": 0.3}
  ]
}
```
`shape` 支持 `plane`/`cube`/`sphere`；`emissive > 0` 的实体会触发 bloom。

**已验证**：
- 从零 wgpu 多 pass 管线编译通过（Rust 1.100 + wgpu 30）
- 输出 1280x720 PNG：7 实体场景，阴影/天空/雾/PBR/bloom 全部生效
- 截图自测抓到并修复的 bug：光照方向反了、相机太低、地面绕序反了、uniform stride 重叠（256→512）、shadow view_proj 错位
- **dmg 打包成功**：`dist/NativeEngine.dmg`（3.4MB），ad-hoc 签名
- 回归测试 5/5 通过

当前是离屏渲染（输出 PNG），用于验证渲染正确性。下一步接 macOS 原生窗口做交互。

## 阶段性验证：AI 迭代复刻地标（埃菲尔铁塔）

验证命题："靠 AI 的工具层，能不能从一个地标名迭代出可辨识的场景？" 答案是能，但关键在于**每轮真的看图、定位问题、改最该改的那一项**：

| 轮次 | 动作 | 看图发现的问题 | 下一步 |
|---|---|---|---|
| v1 | 程序化几何粗轮廓（18 实体） | 塔顶裁切、四腿重叠 | 先不堆细节 |
| v2 | 加 X 桁架 + 底层拱（90 实体，撞到 96 上限后精简） | 桁架成"木棍堆"、仍裁切 | 构图优先 |
| v3 | 走 MCP `patch_scene` 改相机/雾/光 | 塔顶完整，但斜梁全是竖直尖刺 | 怀疑引擎变换顺序 |
| v4 | **修引擎 `T*S*R` → `T*R*S`** | 四腿收敛与交叉桁架终于正确 | 加回归测试锁定 |
| v5 | 细腿 + 简拱 + 夜景亮灯剪影（66 实体） | 视频中段塔顶裁切 | 轨道全程后撤 |

**过程中抓到的真 bug**：`entity_model_matrix` 原本把旋转加在缩放之后（`T*S*R`），非均匀缩放的斜梁会被按世界轴重新拉伸，变成竖直尖刺。修复为 `T*R*S` 并加单测 `entity_matrix_scales_before_rotating`。这个 bug 不只影响地标——任何"旋转 + 非均匀缩放"的实体都受影响。

产物：`scenes/eiffel-landmark.json`、`output/eiffel_landmark.mp4`（6s / 144 帧）、`output/iteration/contact-sheet.png`（五轮对比图）。复刻走的是程序化梁件 + 夜景亮灯剪影，目标是**轮廓可辨识的地标感**，不是扫描资产级照片复刻。

**v6：复用现成资产（关键转向）**。上面五轮都是在"自己拼几何"里打转，越抠越像木棍堆。真正省事的路子是**网上现成的 CC0 地标模型**——`assets/models/EiffelTower/` 收录 grab3d 的 CC0 铁塔（1.5MB GLB / 19,251 三角形 / 2 张内嵌 PBR 贴图，附 LICENSE）。`tools/make_landmark_model.py` 用 2 个实体（地面 + 模型）替掉 66 根梁件，同样的相机/灯光/天色下，镂空桁架、三层平台、装饰拱和天线全部真实呈现。产物：`scenes/eiffel-asset-night.json`、`output/eiffel_asset.mp4`（6s / 144 帧）、`output/iteration/asset-vs-procedural.png`（程序化 vs 现成资产同机位对比）。

**v7：引擎原生吃 GLB + AI 自服务资产**。v6 的 `glb_to_gltf.py` 只是拆包绕路，引擎仍不支持 `.glb`——这算不上能力提升。这轮把能力做进引擎和工具层：

- **Rust 原生 GLB**：`src/gltf.rs` 的 `load_model()` 检测 magic，解析 GLB header/chunks，BIN chunk 当 `buffers[0]`，`images[].bufferView` 的内嵌贴图抽成内存字节；`src/renderer.rs` 新增 `load_texture_bytes()` 直接建 wgpu 纹理，不落地临时文件。`.gltf` 外部贴图路径照旧（向后兼容）。移走所有拆包文件后，**直接读原始 GLB 渲染的 STATS 与拆包版逐位一致**。
- **`asset_info` 工具**：AI 面对陌生模型不再靠人肉写 `MODEL_SCALES`——直接读 accessor min/max 得到包围盒、高度、三角形数、贴图数与 `suggested_scale`。铁塔 329.5m、缩到 33 要 ×0.100143，AI 自己算。
- **`frame_subject` 工具**：模型加载成功但太小/被裁，是 AI 的另一处盲区。按包围盒 + 实体 scale/position 反推 `camera.distance/height/target_y/fov`（垂直占屏 + 16:9 水平占屏取大者，5% 余量），一键完整入画。
- **端到端闭环实证**：同一 MCP 会话里 `asset_info → add_model(.glb) → frame_subject(apply) → render`，AI 没写一行 Rust、没手猜相机参数，塔完整入画占 85% 高度。`WORKFLOW` 与 `list_capabilities` 已昭告这些能力（`glb_native: true` / `model_formats`），下次 AI 自己就会走这条路。
- 工具数 26 → 28；Rust 增 3 个 GLB 单测（内嵌贴图 JPEG 头、GLB/拆包逐字节一致、畸形 GLB 拒绝）。

**结论**：AI 能力提升不在"会找模型"（这谁都能做），而在三点：**原语扩大**（引擎吃 GLB，资产进得来）、**自描述**（AI 看得见模型尺寸/格式，自己算 scale）、**自动取景**（AI 看得见主体，自己定相机）。找模型只是用了现成原语；这轮才真正扩大了 AI 能做的事。

**v8：模型体检——AI 不建模，但要会验收**。用户点出关键分工：建模归 Tripo/Meshy 等工具，AI 的职责是**判断模型哪里出了问题、跟这个引擎/场景搭不搭**。查证 AI 生成模型的典型坑（轴/尺度/原点/UV/拓扑/扩展/面数），做两个工具：

- **`inspect_model`**：`tools/model_doctor.py` 静态查 8 类问题（扩展兼容性、轴向躺倒、尺度、原点、UV/法线缺失、退化面、非流形边、贴图引用/面数预算），再由 MCP 工具**真正 load + render 一帧**验证引擎能否吃下。输出 `verdict: compatible/needs_fixes/incompatible` + 问题清单 + `ai_action`。规则对齐引擎真实能力（GBuffer 背面剔除 → 法线翻转直接看不见；解析器不处理任何 KHR_* 扩展）。
- **`match_model`**：判断"这个游戏跟这个模型是不是一套的"——按场景现有实体估主体尺度，逐项检查尺度比例、面数预算、primitive/slot 余量、轴向、材质风格（HDRI 场景配纯色模型显塑料）、体检结论，给 `fit: good/partial/poor` 评分与建议。
- **验证样例**：`assets/models/BadTripoSample/bad-tripo.glb` 模拟 Tripo 坏输出（5000 单位、Z-up 躺倒、无 UV、14% 退化面）。体检判 `incompatible`（抓出 missing_uv/too_large/degenerate），`match_model` 判 `partial`；`render_check` 真实渲染出纯色方块，与"无 UV → 贴图退化成单色"的诊断吻合。健康资产（铁塔/SciFiHelmet）判 `compatible`/`good`，无误报。
- **踩坑**：拓扑统计一开始按顶点索引算边，UV seam 处同位置拆成多个索引 → 健康模型误报几万条开放边。改成按**量化空间位置**统计后从 7 万降到 420；再认识到开放边/非流形**不影响引擎渲染**（背面剔除+光栅化不管水密性），把这两项从 warning 降为 info，避免噪音淹没真问题。
- 工具数 28 → 30；Python 71 → 73；`WORKFLOW` 与 `list_capabilities.model_qa` 已昭告新能力。

**v9：AI-first 专项审计**。项目定位明确：**不是又一个游戏引擎，是专门给 AI 用的引擎**——市面上引擎比画质/生态，这里比"AI 能不能顺手用起来"；UI 是以后给人补的，不是主线。所以这轮不堆渲染特性，专审工具层的 AI 摩擦：

- **修了一个严重的上下文 bug**：`handle_request` 里先把结果序列化成 text、后 `pop("_image")`，导致 base64 图片被塞进文本 content——AI 每看一帧吞 **639,627 字符**，视觉 token 按文本计费。改成先摘图片再序列化，图片走独立 image content part。实测 **639,627 → 933 字符（降 99.85%）**，text 第一项兼容老客户端不变。
- **`list_capabilities(brief=true)`**：首次接入只给高频字段/预设名，省略 1840 字符的完整 `scene_fields`，5,426 → 1,310 字符；需要细节再调全量。
- **错误提示统一带 `next`**：分发层兜底 `_error_next()`，把"模型不存在/id 重复/超限/未知预设/校验失败"等翻成可执行下一步，AI 不再对着裸错误猜。
- **入口就拒绝坏模型**：`add_model` 与 `patch_scene(add_entities)` 提前校验模型文件存在 + 格式（.gltf/.glb），避免"工具报成功、render 时才发现空场"。patch 仍保持原子性。
- **`engine_health` 自检**：AI 遇到渲染失败先自查（release 二进制是否编译、资产是否齐全、工具数），附最可能的修复动作——最常见坑是只 `cargo build` 没重建 release。
- 工具数 30 → 31；Python 73 → 75；Rust 20/20、零警告。**AI-first 的设计原则**：省上下文、错误可自救、失败早暴露、状态可自查。

**v10：跨会话续工作 + 真实 MCP 客户端验收**。这轮补两个 AI-first 硬缺口：

- **场景持久化**：新增 `save_scene` / `load_scene` / `list_scenes`——AI 每次会话都是全新的，之前搭的场景全丢。存档落 `projects/saved/<name>.json`，同名默认拒绝覆盖（防误操作），存档校验不通过拒存，load 时旧场景进 undo 栈可回退。验证：会话 A 建场景存档 → 会话 B 全新进程加载，相机参数/实体完整保留、渲染正常。
- **真实 MCP 客户端验证**：装官方 `mcp` Python SDK 做端到端测试，抓到**协议级大 bug**——34 个工具全用 `parameters` 字段，MCP 规范要求 `inputSchema`，官方 SDK 直接拒绝连接（`ListToolsResult` 校验失败）。之前所有自测都是"自己喂 JSON-RPC 给自己读"，绕过了协议校验。修法：内部 TOOLS 沿用 `parameters`，tools/list 出口映射成 `inputSchema`。测试固化在 `tests/test_mcp_client.py`（SDK 未装时自动跳过）。
- **验收结果**：官方 SDK 识别 34 工具、`render` 返回 `TextContent + ImageContent`（文本 899 字符、图片 184KB 独立 part）、错误调用 `isError=True` 且带 next、存档/读档全通。**这证明 image content part 修复和协议合规是真的，不是自测假象。**
- 顺手清理 `projects/` 下 25MB 历史调试产物（旧备份在 `/tmp/native-engine-projects-backup-*`），只留 `saved/` 存档 12KB。
- 工具数 31 → 34；Python 75 → 77；Rust 20/20、零警告。

**v11：交付前一键验收运镜 + 协议健壮性**。针对"视频中段主体被裁才发现"这个痛点，把验收做成 AI 可调用的工具：

- **`verify_video`**：沿 `camera.path` 采样 N 帧（默认 9），用 bbox 几何投影检测裁切——不用像素统计（塔顶被切时中心亮度可能依然很好）。相机约定与 `src/renderer.rs::Camera` 完全对齐（eye/pitch/basis/透视除法），投影 bbox 8 角点到 NDC，报出哪一帧哪个方向越界 + 一键修复 patch。可选 `render_check` 真实渲染首/中/尾查黑帧。
- **两个必须踩了才懂的坑**：① WebGPU 透视除法的 depth 是 `dot(v,forward)`（正数在前），不是 `-dot`，写反会全判 behind_camera；② 场景有 `camera.path` 时引擎**只用关键帧**，顶层 `camera.distance` 会被忽略——修复必须落到 path 每个 keyframe 上，否则 `apply_fix` 看起来成功画面却不变；③ 只按单个坏帧算修复距离会漏其他 yaw 角（实测 bad_ratio 1.0→0.44），要对全帧取最大并留 15% margin 才能清干净。
- **实测闭环**：故意推太近的运镜（distance 24→20）→ `verify_video` 判 `cropped / bad_ratio=1.0` → `apply_fix=true` → 再验 `pass / 0.0`。
- **协议健壮性**：真实客户端补验 prompts（build_scene/iterate_scene/cinematic_video）、initialize 版本、`notifications/initialized` 不回包且不破坏连接；固化进 `tests/test_mcp_client.py`。
- 工具数 34 → 35；Python 77 → 78；Rust 20/20、零警告。

**v12：从"零件"到"任务级能力"**。工具涨到 35 个后发现真正的瓶颈不是工具少，而是**AI 得自己记住调用顺序**——而且上一轮加的 `verify_video` 压根没进 `WORKFLOW`/能力声明，AI 根本不知道它存在。这轮补两件事：

- **`produce`（一句话出片）**：给定 `name + subject`，自动编排 建场景→`asset_info` 查尺寸→`add_model`→`frame_subject` 取景→`apply_camera_path`→`verify_video` 验收并自动修→复验→`validate`→`render`→`save_scene`，**11 步一次调用完成**。复用 `handle_tool` 自身而不是复制逻辑——工具行为只在一处定义。返回逐步 `trace`，失败精确停在 `failed_at` 并带 `next`；结果精简（不回传完整场景），`include_image=false` 时图片不占文本上下文。实测：运镜裁切 `1.0 → 0.0` 自动修好，`pass`。
- **工作流记忆修复**：`WORKFLOW` 补齐 `produce/verify_video/save_scene/load_scene/engine_health`；新增 `TOOL_GROUPS`（quickstart/scene/asset/look/camera/delivery）按需发现工具，缓解 36 个工具的选择瘫痪。测试断言"WORKFLOW 必须提到每个关键工具、分组必须覆盖全部工具"——**防止以后再加工具又漏声明**。
- **踩到的坑**：`render` 的 `diagnosis` 是 list、`suggestions` 是平级字段，按嵌套 dict 解析会直接崩 server；镂空铁塔被像素统计误报"主体不显著"，照着推近相机反而造成裁切——`produce` 把这类软诊断保留在 trace 但不定 verdict。
- 工具数 35 → 36；Python 78 → 80；Rust 20/20、零警告。真实 MCP 客户端已验 `produce` 全链路。

**v13：出片能力接进 AI 工具层**。发现一处能力断裂：`verify_video` 的提示让 AI "render_video 出片"，但**根本没有 `render_video` 工具**——AI 只能让用户去敲命令行。跟 v12 的"能力存在但 AI 看不见"同类。

- **`render_video` 工具**：AI 出片的唯一入口。出片前自动 `verify_video` 验裁切（可自动修，未清干净就拒绝渲染 1 分钟再发现）；出片后抽首/中/尾帧查黑帧与亮度，返回 MP4 路径 / 体积 / 时长 / 质量结论。实测 `arc_reveal` 裁切 `1.0→0.0` 自动修，三帧亮度 166/167/166，`pass`。
- **`produce(deliver=video)`**：12 步从意图到 MP4——建场景→查尺寸→加载→取景→装运镜→验裁切→自动修→复验→校验→渲染→出片→存档。裁切只在第 6 步验一次，出片阶段不重复验，只查成品。
- **踩到的坑**：① 沙箱里 ffmpeg 写 `/var/folders` 临时目录会 rc=0 但文件不存在 → 改用 `image2pipe` 从 stdout 读 PNG；② 末帧取 `duration*0.92` 会在短视频里越过末帧导致抽不到图 → clamp 到倒数第二帧时间戳；③ 抽帧失败必须判 `unverified`，不能静默算 pass；④ `verify_video` 的 next 和 cinematic_video prompt 里残留"让用户跑 render_video.py"，一并改成工具调用。
- 工具数 36 → 37；Python 80 → 82；Rust 20/20、零警告。WORKFLOW / TOOL_GROUPS / 真实客户端测试同步。

**v14：场景语义体检**。前 13 轮把"做"打通了，但"做得对不对"的检查是散的：`validate` 只查结构（类型/上限），`diagnose` 只看渲染后像素，`verify_video` 只看裁切。相机在模型内部、实体埋地、灯够不到主体这些 AI 常犯的错，全靠人看图发现。

- **`scene_doctor`**：渲染前静态体检——相机穿模（error）、实体埋地、点光源覆盖失效、主体出画/过小、三角形预算、雾色与昼夜基调冲突。复用 `camera_framing` 投影与 `asset_info` bbox，几何判断确定性强；启发式的雾色判断降为 info。已接入 `produce`：体检判 `needs_fixes` 就停在出片前，不浪费一次渲染。
- **误报治理**：第一版对 HDRI 场景（sky=null）按默认白天判断雾色，健康场景误报——改成只在 `sky.procedural=true` 时检查。健康场景（铁塔/sanctum/fox-run）实测零误报；坏场景精准检出穿模/埋地/灯失效。
- 工具数 37 → 38；Python 82 → 83；Rust 20/20、零警告。WORKFLOW / TOOL_GROUPS / 真实客户端测试同步。

---

## 诚实状态

当前状态：**管线骨架与验收体系完整，资产与高级特性仍是主要差距**：
- ✅ 管线层：16 pass（阴影→GBuffer→SSAO→延迟光照→粒子→SSR→SSGI→玻璃→体积雾→运动模糊→景深→TAA→自动曝光→bloom→tonemap），点光源解耦，HDR 中间目标，数据驱动场景
- ✅ 交付层：原生窗口 + 实时交互 + dmg 双击启动（120 FPS 实测）
- ✅ 内容层：19 个 PBR 资产（含 Khronos Sponza 19 万顶点巨构宫殿 + Fox 骨骼动画 + 雕像柱廊）；程序化天空（日夜/云/星空）+ 粒子；`docs/screenshots/sponza_hero.png` 是真实渲染门面图。但多数小模型（水果/头盔/瓶子）偏摆件级，无草地/水面
- ⚠️ 高级特性：Nanite / 完整 Lumen 未实现；SSGI 无时域累积 / HiZ / PMREM，噪点高于 Lumen；屏幕空间玻璃中心有单层折射暗核；粒子无软粒子深度差混合；运动模糊无 per-object velocity（靠深度重投影近似）
- ✅ 硬件光追（v4.0~v4.3）：M4 Pro/Metal 上 ray query 真跑——静态几何烘世界空间顶点建 BLAS/TLAS，`rt_shadow_debug=true` 时查 TLAS 得逐像素 visibility，**与 shadow map 取更暗者**进入 BRDF 阴影合成（不替换，否则丢地面投影）；`AGX_NO_RT=1` 优雅回退；`tests/test_rt.py` 运行时门禁守住 limits/BLAS_INPUT/回退路径
- ⚠️ RT 边界：**二值阴影**（无软阴影，见下方已关闭方向）；骨骼动画 mesh 不进 AS（顶点每帧变，BLAS 不重建会出错）；无时域累积；CPU 端逐实体提交的 draw call 上限仍未解除（见 docs/engine-ceiling.md）

**已关闭的探索方向（negative results，避免重复踩坑）**：
- **RT 软阴影（4 射线偏移）**：试过两次，最终用决定性实验关掉——纯 RT 模式（不经 min 合成）+ shader 直接输出 visibility + radius 硬编码（绕开 uniform 传递），细柱切球面专用场景，radius=0 vs 0.3 出图哈希完全相同。四射线偏移在这个 ray query 实现下不产生任何差异（疑似 Metal 编译器优化掉 offsets 数组/循环）。结论：当前架构下软阴影不成立，不再尝试。
- **动画 mesh 进 AS（每帧重建 BLAS）**：实现过完整链路（动画 mesh 入 BLAS + extract compute 把蒙皮顶点抽到紧凑缓冲 + 每帧 rebuild），诊断确认 extract dispatch 了（has_skin=true, extracts=1），但决定性测试——禁用 rebuild vs 启用 rebuild 画面哈希完全相同。wgpu 30 实验性 AS API 下，对同一 BLAS 重复 build 对最终结果无影响（TLAS 似缓存首次 build）。已全部回退，动画 mesh 仍不进 AS。
- **软粒子深度差混合**：wgpu 不允许同一 pass 把 depth 同时当 attachment 和采样纹理；去掉 depth attachment 后粒子不再被几何体遮挡，渲染基线两个场景哈希变化。要做需额外深度副本或双 pass，属中等工程，已回退。
- **`scene.subject` 驱动取景**：曾以为残留的 `subject eiffel-tower` 带偏 flappy 相机；查证 `Scene` 结构体无 subject 字段、渲染器不读它，删后画面哈希完全不变——它是纯死元数据，真正取景靠 `height` + `frame_subject`。

**调试纪律**：`cp` 恢复源码后 cargo 可能因 mtime 不变不重编（build 耗时异常短就是信号），必须 `touch` 强制重编译；验证特性要用最直接路径消除中间变量（合成/uniform/场景依赖），两步内无结论就关闭方向。

**演示场景**：`celestial-demo`（5 秒日夜流逝 + 柱廊 + 萤火火星）、`particle-showcase`（玻璃球折射 + 星芒能量雨 + 运动模糊拖影）、`sanctum`（HDRI 暗调特写）、`fox-run`（骨骼动画）、`fortress`（可漫游城堡）。

**离 UE 的质感还差得远**——差距主要在资产精细度与 GI 质量，不假装达标。

## AI 信息获取：从"硬编码窗口"到"可检索数据"

v15 解决一个根本问题：AI 做不好，往往不是"信息不够"，而是**不知道自己不知道什么**——38 个工具就是 38 个固定窗口，每加一类信息就要写个新工具，永远有限。

**分层架构**：L0 能力地图（`list_capabilities` / `TOOL_GROUPS`）告诉 AI 有哪些信息源 → L1 精确查询（`asset_info` / `inspect_model`）→ **L2 统一检索（`search`，本轮新增，可扩展）** → L3 动态探测（`render` / `doctor` / `verify`）→ 可信门禁（找到 ≠ 能用）→ L4 外部获取（本引擎范围内不做）。

**`search` 工具**：查引擎内的资产、场景、已知坑。实现在 `tools/engine_catalog.py`：
- **加信息只改数据，不改代码**：自动扫 `assets/models/` 和 `scenes/`，用 `asset_info` 提取高度/面数/贴图/扩展，按 mtime 签名自动使缓存失效——新增资产下次 `search` 就出现，实测无需改一行代码。
- **已知坑结构化**：`tools/known_pitfalls.json` 收录 9 条反复踩过的坑（release 二进制、inputSchema、UV seam 误报、雾色硬边、camera.path 关键帧、render 诊断结构、sandbox ffmpeg…），以前只活在聊天记录里，现在 AI 能 `search('裁切')` 直接查到。
- **结果带 next**：每条命中告诉 AI 该调哪个精确工具；`found=false` 时明确说"别编模型名或参数"，给降级路径——不让 AI 瞎猜。
- **中文 bigram 检索**：不用分词库；单字会造成灾难性误命中（"不存在的xyz" 匹配所有含"的"的条目），改二元词 + 1/3 共现阈值后，无关查询返回空。

**边界**：检索只负责"找到候选"，能不能用必须过 `model_doctor` / `scene_doctor` / `verify_video` 的可信门禁。本项目只有 11 资产 + 21 场景，全量目录约 5K 字符，不需要向量库；规模上去了再换语义检索也不影响工具接口。

工具数 38 → 39；Python 83 → 84；Rust 20/20、零警告。

## 声明式场景表达：AI 与引擎之间的桥梁

v16 做了用户提的"新格式 + 新表达方式"：**不是再贴合 AI，也不是让引擎迁就 AI，而是建一层两边都能对话的桥梁**。

**文件格式约定**：

| 后缀 | 内容 | 谁写 | 谁读 |
|---|---|---|---|
| `.agix` | 声明式意图（短，语义化，如 `{subject,mood,shot}`） | AI / 人 | 编译器 + 人 |
| `.json` | 编译后的完整引擎场景（67 字段展开） | 编译器 | Rust 引擎 |

`.agix` 存 `agix/` 目录，`.json` 存 `scenes/` 目录——**一眼分清"意图"和"产物"**。

**`.agix` 不是 JSON 换后缀**：每个文件顶层必须声明格式版本 `agix`（`"1"` 单意图 / `"2"` 多维），编译器按声明路由、读取时严格校验，缺声明或声明与内容冲突都明确拒绝。完整 schema 与规则见 [`agix/FORMAT.md`](agix/FORMAT.md)。语法借 JSON，编辑器直接能改——像 `.gltf` 那样"借语法、独立格式"。

落盘工具：`save_agix(name, spec)` / `load_agix(name)` / `list_agix()` / `validate_agix(spec)`。保存时自动注入格式声明，保存前**干跑编译校验，坏 spec 拒绝落盘**——保证 `agix/` 里每个文件都能编译成可渲染场景。`compile_scene(agix_file=name)` 直接从 `.agix` 编译，完成"存→取→编译→执行"闭环。

**问题**：AI 说"夜景铁塔特写"，手里却要摆弄 67 个裸字段 + 39 个工具参数。这是让人学机器语言。

**做法**：`tools/scene_spec.py` 编译器 + `tools/scene_spec.json` 语义词汇表。AI 只写声明式意图：

```json
{"name":"demo","subject":"eiffel-tower",
 "intent":{"mood":"夜景","shot":"特写","height":33},
 "constraints":{"quality":"draft"}}
```

编译器展开成完整 scene JSON（约 1.5K 字符）+ 执行计划 + 成本预估，AI 确认后 `execute=true` 直接渲染/出片。中英文别名都支持（"夜景"/"closeup"）。

**三个约束怎么同时满足**：
- **AI 友好**：表达短、语义化、允许缺省（编译器补全 scale / fog / 相机）。词汇表是数据，加新词不改代码。
- **引擎友好**：输出就是现有 scene JSON，**不改一行 Rust**；复用 `scene_model` 纯函数、`camera_path`、`asset_info`、`camera_framing`。
- **性能友好**：编译期一次性体检（`scene_doctor`）和成本预估（帧数 × 面数），错误不流到渲染；AI 从 12 次工具往返压到 1 次调用。

**关键设计**：编译失败就拒绝执行（未知 mood、找不到主体、体检有 error），不让坏 spec 变成一次白跑的渲染。`subject` 解析复用 L2 检索——AI 写代码不存在的模型名会当场被拒，并提示先 `search`。

顺带清理：`eiffel-tower` 注册路径从历史遗留的拆包版 `.gltf` 改成原始 `.glb`（GLB 原生支持早已做完），`make_landmark_model.py` 同步。资产测试更新为接受 `.gltf`/`.glb` 两种注册格式。

工具数 39 → 40；Python 84 → 85；Rust 20/20、零警告。

**v2 多维扩展**：用户指出 JSON 承载不了"多维度"——确认要四类维度后（变体继承、时间分镜、场景图约束、推理元数据），加 `version: 2` 结构，仍用 `.agix` + JSON 语法（换 YAML 也解决不了继承和关系）。`tools/spec_v2.py` 复用 v1 编译器只负责"展开维度"：

- `base` + `variants.extends` 深合并继承（子只写差异，检测继承循环）
- `timeline[]` 分镜序列（引用变体 + 时长 + 转场，检测悬空引用）
- `graph.entities/relations/constraints` 场景图（ref 逻辑别名 → 真实实体；**确定性才自动翻译**——`look_at` 设 target_y、`supports` 校验位置、`keep_in_frame` 确认已满足；其余进 `unresolved` 不假装生效）
- `meta` 推理元数据（目标/理由/置信度/来源/未知项，原样透传，让 AI 审计自己的决策）

版本路由在 `compile_auto()`，调用方透明；v1 继续工作。**上下文保护**：v2 默认不回传完整 scene（变体多了会撑爆），`handle_request` 统一递归剥离所有 `_` 前缀内部键。

**边界**：`timeline` 只产出分镜计划，`execute` 当前只渲染单个变体（多段合成未实现）；graph 的关系/约束只支持少数确定性类型，其余仅作语义记录。

Python 85 → 87；工具数不变（复用现有工具）；Rust 20/20、零警告。

**v17：`.agx` 代码格式 + Rust 编译器（从"数据"到"代码"）**。用户指出 `.agix` 只是数据声明，表达不了"第几秒做什么"——AI 用 Python 写游戏逻辑幻觉多、效率低。于是加一门语言：

- **后缀改名**：`.spec` → `.aei` → `.agen` → `.agix`（AGI e**X**ecution）——`.spec` 被 `rpmbuild` 和前端测试占用，改名避坑；`.agix` 自声明格式（`agix:"1"` 单意图 / `"2"` 多维），有独立 `agix/FORMAT.md` 规范、编译器按声明路由不猜结构
- **两种格式分工**：`.agix` = 数据（我要什么场景），`.agx` = 代码（逻辑怎么跑）
- **`.agx` 用 GDScript 语法子集**：AI 训练语料多、写 `func _ready()` / `Vector3` 是肌肉记忆，幻觉天然少；但**不跑 Godot**——Rust 手写词法/语法/校验器编译成自己的 scene JSON
- **压幻觉是核心**：封闭词汇表（只认引擎有的对象/属性/方法/模型），写错当场报错 + 拼写建议（`camera.distnace` → "你是不是想写 distance？"），引用未定义实体/非法 mood/不存在的模型都编译期拦下
- **端到端验证**：`agx/examples/night-tower.agx` 编译 → scene JSON → 引擎加载 GLB → 真实渲染 PNG，全链路跑通
- **Python 双向互操作**：`.agx` 里 `call "x.py"::func` 绑定 Python 脚本（`run_agx_scripts` 执行），Python 侧 `agx.load()/compile()` 反向加载编译——AI 少写样板，复杂逻辑用 py 兜底

工具数 44 → 48（+4 个 AGX 工具）；Python 87 → 110；Rust 20 → 25、零警告。规范见 `agx/AGX_LANG.md`。

**v18：控制流 + 子代理 A/B 实测迭代**。加了 `if`/`for`（编译期展开成确定场景，循环变量参与常量算术，上限 512）。然后派子代理以"第一次接触引擎的 AI"视角，用 AGX / Python / GDScript 三种方式完成三个场景任务，实测数据：

| 任务 | AGX tokens | Python tokens | GDScript tokens | AGX 耗时 | Python 耗时 |
|---|---|---|---|---|---|
| A 夜景铁塔 | 88.8 | 111.0 | 138.8 | 2.56ms | 35.08ms |
| B 六盏灯 | 51.0 | 70.0 | 83.0 | 2.29ms | 35.68ms |
| C 条件+循环 | 61.5 | 74.2 | 91.5 | 2.92ms | 34.91ms |

**AGX 更省 token**（比 Python 少 21–36%，比 GDScript 少 33–39%），进程启动口径快 12–15 倍；诚实补充：纯计算口径 Python 编译器更快（3.2ms vs 4.3ms 经 MCP 往返），Rust 优势在进程启动场景，且缓存命中后降到 0.8µs。

**子代理实测揪出的真问题，全部修掉**：① `add_light` 只记 warning 不生成灯 → 真正生成 `lights[]`；② `frame_subject` no-op → 用 target_height/2 取景；③ **最危险的静默失败**：`if mood == night` 恒假、雾密度输出错值却 `ok=true` 零警告——scene 头字符串没进求值环境，已修并加回归测试；④ 点光源超引擎上限 4 会静默丢弃 → 编译期明确拒绝；⑤ 文档写 `target_height=` 但实现只收位置参数 → 直接支持关键字参数；⑥ 括号表达式 `(22>=18)` 不支持 → 已支持；⑦ `apply_camera_path` 写引擎不认的假字段 → 改为明确拒绝并指向 MCP 工具。

编译缓存（LRU 128，按源码 hash）让 AI 反复迭代同一段代码时从 4ms 降到 0.8µs，缓存命中显式回 `cached:true`。

Python 110 → 113；Rust 25 → 31、零警告。A/B 原始数据与 9 个对比代码在 `/tmp/abtest/`。

**v19：编译器完备性收口**。用户追问"编译器不是要完备逻辑么"——把靠文档掩饰的逻辑缺口逐个补齐：

- **错误行号**：AST 改为 `Stmt { line, kind }`，parser 记录真实行号、expand 展开保留、codegen 全程使用——从此任何语义错误都定位到源码行（实测拼写错误报第 9 行），不再恒为 0
- **未绑定标识符不再静默假**：`if modd == night`（拼错 mood）以前恒假、输出错误场景却 `ok=true`；现在 expand 前扫描未绑定 Ident，当场报错 + 行号 + 建议。裸词字面量用白名单（`night/day/hero/draft...`）区分，带引号字面量始终合法
- **`add_particles` 真正生效**：生成 `scene.particles[]`，默认值对齐 `new_emitter`，支持关键字参数覆盖，单发射器 ≤1024 / 全局 ≤4096 预算校验
- 端到端：`agx/examples/full-pipeline.agx`（模型+4灯+粒子+条件+循环+时间轴）编译 → 引擎加载 GLB → 真实渲染 676KB PNG，warning 为零

Python 113；Rust 31 → 34、零警告。编译器从"能跑的 demo"变成"错误可定位、静默失败被消灭、预算有门禁"的完备前端。

**v20：游戏算法题库压测 AI 能力边界**。用户提出"让 AI 写游戏史上经典算法当题库"——子代理写了 29 题题库（FPS/MOBA/RTS/SLG/计算机优化五类），严格分三层：L1 可直接表达 5 题、L2 编译期可算 7 题、L3 需运行时 17 题。口径写死：**"把算法可视化"≠"实现算法"**——射线检测摆静态示意图仍判 L3，不许伪造通过率。

L1+L2 共 12 题全部写了实际 `.agx` 代码并实编验证（独立审计 12/12 通过），包括弹道采样算出 `y=12-0.5·9.8·t²`、AoE 圆用整点筛选、视野菱形 `|dx|+|dy|<=4` 算出 41 格——真正算出确定几何，不是摆样子。幻觉注入 3/3 拦截（属性拼错、未绑定变量、未定义实体）。

**一句话边界**：`.agx` 能写"某一帧摆成什么样"，写不了"下一帧因为上一帧而变成什么样"；17/29 的 L3 缺运行时状态/数组字典/while/用户函数/实体查询——报告逐条定位到源码行。题库还曝出 4 个语言缺口，当场修复：`add_entity`（网格/阵列）、一元负号 `-dx`、`not` 优先级、以及配套的回归测试。

题库在 `tests/game_algorithms/`（README / ALGORITHM_BANK / REPORT / hallucination_tests / ENGINE_OPTIMIZATIONS / 12 case）。Python 113；Rust 34 → 36、零警告。

**v21：把题库的 L3 缺口变成 L2 能力**。题库指出 L3 缺数组/字典和数学库——补上：

- **数学库编译期折叠**：`sin/cos/tan/sqrt/abs/floor/ceil/round/rad/deg/min/max/pow/pi`，AI 能写 `sin(rad(90))` 得连续圆形散布，不再用整点近似
- **数组/字典 + 下标**：`var costs={"plain":1,"hill":3}` → `costs["hill"]` 编译期求出 3；`var map=[...]` → `map[i]` 在 for 循环逐格查表；越界/key 不存在明确报错
- **取模 `%`**：AI 写棋盘坐标 `i % 4` 的天然写法
- **实证升级**：题库 S3 地形代价表原本判 L3（缺数据表），新增 `cases/slg_terrain_cost.agx` 编译期建表 + 逐格查表 + 摆代价色（16 格，平原暗/水亮），升到 L2（表构建查询部分）——但"累加代价算可达范围"仍 L3（需运行时）
- 严格守分层口径：写入式更新 `a[i]=x` 明确不支持（需运行时状态），不伪造通过率

题库 13/13、幻觉 3/3、Python 113、Rust 36 → 40、零警告。剩余 L3 缺的是**运行时**本身（可变状态/while/用户函数递归/实体查询），不是语法糖——下一步要么做编译期函数递归，要么上 Rust VM，不硬塞。

**v22：三维度同步迭代**（用户："引擎能力/代码规范/AI适配度同时增加，这就是自检迭代的意义"）：

- **引擎能力**：补用户函数 `func name(a,b):` + `return` + **递归**（编译期内联，预收集函数表与支持前置调用，fib(8)=21 实测）。递归深度上限 16，超了报 `E_RECURSION` **不栈溢出崩 server**——这是实测踩出来的坑（第一版 64 层 + fallback 导致无限重入，已修并加安全回归测试）。
- **代码规范**：`tools/check_docs.py` 抽 `AGX_LANG.md` 的 gdscript 代码块实编，片段自动包 `func _ready()`；接进测试套件。子代理曾指出"文档写 target_height= 但实现只收位置参数，AI 照抄必踩"——这道门禁确保文档不再撒谎（自检工具自身也测了能抓到故意写错的文档）。
- **AI 适配度**：`agx_capabilities` MCP 工具 + `agxc --capabilities`，能力清单来自**Rust 编译器单一数据源**（和校验器共用同一批常量），AI 不用读文档猜语法。49 工具，真实 MCP 客户端验证过。

Python 113 → 118；Rust 40 → 43、零警告；文档 2/2、题库 13/13、幻觉 3/3。

**v23：运行时 VM —— 补上 L3 的最后一块**。用户继续推进，把"运行时状态"从缺口变成能力：

- **While 语法**：parser 支持 `while cond:`，但编译期展开**明确拒绝**并引导到 `func _update(dt)`（不静默忽略、不生成不确定场景）
- **`src/agx/vm.rs` 运行时 VM**：解释执行 `_update(dt)`，`Runtime` 维护跨帧变量表 + 场景数据；支持 while（1024 次保护）、可变变量、if/for、实体属性读写（`bullet.position.x = ...`）、`dt`/`time` 内置量、数学函数、while 循环。实测弹丸 3 帧位移=3.0、while 跑到 5、后坐累积轨迹。
- **接入**：`agxc --vm file.agx --frames N --dt X` + MCP `run_agx_vm` 工具；Python `agx.run_vm()`。
- 分层诚实：VM 是逻辑层，**还没接窗口主循环**（引擎仍是确定性 `render(time)` 设计），对象池/固定时间步的引擎级集成仍是 L3。

工具 49 → 50；Python 118 → 120；Rust 43 → 47（lib27+bin20）、零警告。真实 MCP 客户端验证过。

**v24：VM 接入渲染闭环**。用户"可以"——把独立 VM 接进真实渲染：

- `Scene::from_value`（从已解析 JSON 构造，复用 load 的解析主体）+ `Scene::apply_runtime`（只同步 camera/fog/sky/light/实体 position/color，**只改值不改结构**，GPU mesh 不重建）+ `Renderer::scene_mut()`。
- 窗口模式：`native-engine --window file.agx` — resumed 时 vm::prepare 编译 .agx 并建 Runtime，RedrawRequested 每帧 `step_vm(dt)` → `apply_runtime` → render；标题栏显示 VM active/ERROR。
- 离屏模式：`native-engine out.png file.agx 1.5 --frames N` — 跑 N 帧 VM 后渲染最终帧，可自动化验证。
- `vm::prepare()` 成为单一入口：完整编译器出真实 scene（model/light/粒子齐全）+ 原始 AST 出 _update body；修了 codegen collect 只摊平 `_ready`（否则 _update 的 `bullet.position.x` 被当 obj.prop 误报）。
- **端到端实证**：同一 .agx/time，跑 6 帧 VM 后 PNG 全画面不同（282KB→445KB），`color_bins` 24→10（雾变浓）、主色青绿→蓝。`tests/test_vm_render.py` 固化为回归。

Python 120 → 122；Rust 47、零警告；题库 13/13、文档 2/2。**编译期确定性场景 + 运行时可变逻辑两条路终于闭环**。

**v25：第一个可玩游戏**（用户："希望先能用 ai 做一个最小的可玩的游戏"）。补了最后两块游戏能力：

- **跨帧状态语义**：`var x = expr` 每帧重算（脚本直觉：`var px = player.position.x` 读最新位置）；新增 `persist x = expr` 跨帧持久（score/状态，只首次初始化）。**主动改掉上一版"顶层 var 持久"的反直觉设计**——那是 AI 写游戏必踩的坑。
- **输入桥接**：`input_w/a/s/d/space/shift` 等保留变量，按住=1、没按=0（未知 input_* 默认 0 不报错）；window 每帧从 keys_pressed 注入；离屏 `--input d,s` 模拟；CLI `agxc --vm ... --input` 验证逻辑。
- **`games/collector.agx`**：AI 写的 3D 收集游戏——WASD 移动蓝方块，碰 3 颗绿宝石得分，宝石瞬移（坐标表轮换），相机高度随分数上升。窗口标题栏显示 SCORE。玩法全部用 .agx 表达（无一行 Rust/Python 游戏逻辑）。
- **端到端实证**：编译 5 实体、按 D 10 帧碰到宝石得分 2、宝石瞬移离开原位、相机升高；真实渲染出蓝方块+绿宝石画面（`ViewImage` 确认清晰）；`tests/test_game_collector.py` 4 项可玩性断言固化。

Python 122 → 126；Rust 47 → 50、零警告。到这一步：**AI 用 .agx 就能写出真正可玩的游戏**——编译期搭场景、运行时跑逻辑、窗口收输入、renderer 出画面。

**v26：经典小游戏 AI 考题**（用户："把经典小游戏作为考题发给ai让他们试试"）。5 个独立子代理用 `.agx` 实写贪吃蛇/打砖块/Flappy/太空侵略者/俄罗斯方块，只给需求和文档、不给答案、禁改引擎：

- **机器评分 5/5 通过、37/37 检查点**（`tools/grade_exam.py`，自检过能抓坏答案、修过 2 个 False Negative）。答案在 `tests/game_exam/answers/`，报告 `tests/game_exam/REPORT.md`。
- **更重要的发现**：机器满分≠真游戏——tetris 7/7 但只做"最近一层落定"，没真堆叠/消行。AI 诚实自报的 4 个缺口才是语言真短板：① VM 不能运行时增删实体（蛇增长/砖块消失/敌人消失/tetris 堆叠都靠"移出场外"模拟）② 数组只读不能写入（无棋盘网格）③ 无随机数（坐标表伪随机）④ 输入只有"按住"语义（点按需自己边沿检测）。
- **AI 批判性思维的价值**：breakout 考生指出 brief 字面冲突并合理裁决；tetris 考生主动列 4 项做不到——比"全通过"更能推动迭代。
- 顺手修了文档两处过时撒谎（while 不支持 / 只有 _ready 执行）——子代理读错文档会冤枉语言。
- 下一优先级：运行时可写数组 + 动态实体（解锁真 tetris/蛇增长）+ 随机数。

Python 126 → 129；Rust 50、零警告。考题系统自身也有 3 个回归测试。

**v27：桌面端 AI Game Studio（用户愿景："有一个 agent 侧边栏，只要输入 ai 的 api，然后一步一步点击完成，就能做出游戏"）**。
用户明确纠正：**应用必须是桌面端或 CLI，不是 Web 应用**（游戏可以上 Web）。做了 `studio` 原生桌面应用（egui，非 Web）：

- **三栏布局**：左侧 agent 侧边栏（服务商/API Key/base_url/模型 + 游戏描述 + 日志，API Key 只存内存不落盘）· 中间预览（离屏渲染 PNG 显示在 egui 纹理）+ 源码 · 右侧 5 步向导（描述→生成→编译→VM→启动），支持"一键跑完 3→4"。
- **全流程**：Rust 端 `reqwest` 直接调 LLM（OpenAI 兼容 / Anthropic / **mock 演示模式无需 API**）生成 .agx → 调 agxc 编译 → 调 agxc --vm 验证 → 调 native-engine 离屏渲染。全部在后台线程跑，UI 不卡。
- **CLI 备选入口**：`studio --cli --prompt "..." --name game --provider mock` 同样四步走完（CI/远程/AI 调用友好）。
- **踩坑**：egui 0.36 API 大改（`App::ui` 替代 `update`、`Panel::left` 替代 `SidePanel`、`exact_size`）；`src/bin/*.rs` 每个文件被 Cargo 当独立 bin，必须目录式 `src/bin/studio/main.rs`。
- **端到端验证**：GUI 进程真实启动存活；CLI 全流程生成→编译→VM→预览全绿；生成的游戏按 D 10 帧得分 2；`tests/test_studio.py` 3 项固化。

用法：
```bash
cargo build --release --bin studio
./target/release/studio                          # 桌面 GUI（选 mock 模式可零 API 体验）
./target/release/studio --cli --prompt "..." --name my-game --provider mock  # CLI
```

Python 129 → 132；Rust 50（lib30+bin20）、零警告。

**v28：UE 式可拖动停靠 UI + IDE 布局**（用户："agent 对话放右边，左边一般是目录工程；UI 组件模块化，像 UE 一样能拖动——容易么？"）。答案：**容易**——`egui_dock` 0.21 正好匹配 egui 0.36，是成熟的 VSCode/UE 式 docking 库。

- 三栏改成 `DockState`：**左工程树（22%）/ 中预览+源码+制作步骤标签页（50%）/ 右 AI 对话（28%）**。每个面板都是可拖动标签，支持拆分、重排、关闭——像 UE 一样。
- 左栏：`games/`、`studio/work/`、题库 answers 的 `.agx` 文件树，点击加载源码。
- 右栏：从表单改成**对话气泡**（你/AI/系统），底部输入框回车发送、AI 回复、一键编译链。API 配置收进折叠区。
- **中文显示**：egui 默认字体无 CJK 会显示方块——注入系统字体（Hiragino Sans GB/PingFang）解决，已截图验证。
- 踩坑：`egui_dock` 的 `split_left(parent, fraction, ...)` 的 **fraction 是新节点比例**（我一开始用 0.78 导致工程树占 78%），改成 0.22 后正常；`self.dock` 与 `self` 同时可变借用冲突 → `std::mem::replace` 临时移出。

Python 132；Rust 50、零警告；截图确认布局与中文正常。

**v29：fast-anything 适用性调研**（用户："github 上 fast-anything 能不能优化引擎"）。结论：**不适合直接优化，方法论有价值**，详见 `docs/fast-anything-evaluation.md`。

- 项目定位：把 Python/JS/Ruby 等动态语言的 CPU 热点函数移植成 Rust，回放真实调用验证一致后才替换。我们引擎主体已是 Rust，无移植目标。
- **实测数据**：装了 v0.9.0 跑 `scan`。Python 测试套件没有可移植热点（最大 38.5% 是 `subprocess.run` 的 I/O，其余 class method 不支持）；引擎离屏渲染 **user CPU 仅 0.06s / 总 0.45s**，瓶颈在 GPU/驱动，不是 CPU 函数。
- 构造性压测 `sample_path` 被正确识别为 ✓ port it（98.9%），但真实单次 4.8µs，不值得移植。它的"连带外层一起移植避免跨语言开销"洞察有价值。
- **反向教训**：scan 指出 `normalize_path` 重复调用，我加 json 指纹缓存 → 实测 0.097s→0.124s **负优化**，立刻回退并在代码留注释。印证它的原则：变慢的移植要拒收，加速必须基准证明。
- 真正优化方向：GPU 后处理多 pass、驱动/启动开销、Python↔引擎 subprocess 批量化——都不是 fast-anything 能解决的。

Python 132、Rust 50、零警告；临时文件与 `.fast/` 已清理。

**v30：引擎体检 + UE 式 Pass 剪枝**。报告 `docs/engine-audit-ue.md`。

- **体检结论**：引擎不是"没写完"（20 个 pass 全实现、5405 行 Rust、测试全绿），而是**管线是堆出来的**：`render()` 里 pass 编号重复（Pass 4 出现 5 次）、禁用 pass 仍全量跑（shader 里 early-out 但 pass 调度+纹理读写照旧）、20+ 张全屏纹理常驻。
- **参考 UE 公开设计**：`FRDGBuilder::AddPass` + `SHADER_PARAMETER_RDG_TEXTURE` 自动推导依赖/生命周期，条件 pass 用空指针表达。
- **落地缩小版**：SSR intensity=0 跳过整个 pass、SSGI 三 pass 同理；下游 bind group 重连到最近有效上游（ssgi→ssr→hdr），**预创建变体、运行时零分配**。默认场景 pass 数 **20→16**。
- **严格验证像素等价**：`tools/render_baseline.py` 锁 6 场景 PNG 哈希（覆盖全关/仅SSR/仅SSGI/双开/Glass/复杂）；临时把剪枝条件改回 `if true` 重编译 → 哈希全一致；恢复优化版 → 仍全一致。不是肉眼判断，是 SHA256 逐像素相同。
- DOF/MotionBlur 剪枝需要 TAA bind group 6 变体，复杂度超收益，有意留白——若要做应先引入轻量 PassGraph。

Python 132 → 133（基线回归入测试套件）；Rust 50、零警告。

**v31：PostChain 轻量 PassGraph**（承接 v30 留白：DOF/MB 剪枝需要 6 个 TAA bind group 变体）。按 UE RDG 做声明化，不是预创建变体：

- `ChainPass` 枚举（Ssr/Ssgi×3/Glass/Fog/MotionBlur/Dof/Taa）+ `Renderer::make_chain_bg(pass, source, history)` **运行时**按当前有效上游创建 bind group；`render()` 维护 `current: &TextureView` 沿链前进，禁用 pass 整段跳过、依赖自然重连。
- **删除** 8 个预创建 bg 字段 + 6571 字符创建代码 + 14 个多余参数 → 零警告。新增可剪枝 pass 的成本 = 0 个变体。
- DOF/MotionBlur 现在也自动剪枝；新增 `scenes/stress_all_passes.json`（DOF+MB+SSR+SSGI 全开）证明组合不再爆炸。
- 验证：7 场景 PNG 哈希与基线一致（新增全开场景），全开场景两次渲染哈希一致。

Python 133、Rust 50、零警告。

**v32：Transient 纹理池**（承接上一步）。按 UE RDG transient aliasing 做纹理复用：

- **3 张轮换池**（`chain_views[3]`）替代 ssr/ssgi_raw/ssgi_denoise/ssgi/glass/fog/motion_blur/dof 共 8 张；每 pass 输出到 `(slot+1)%3`，SSGI 三段特殊排布保证读写不同纹理。
- **收益**：全屏纹理 19→14 张，显存 **133.6MB→98.4MB（省 35.2MB）**，每帧少约 **70MB** 纹理读写带宽。
- **验证**：7 场景 PNG 哈希全部与基线一致（含全 pass 全开），逐字节相同。
- 独占保留：hdr（Particle 写 + SSR 读）、taa（exposure/bright 固定绑定）、history×2（跨帧）、gbuffer×3、depth/ao/bright/blur。

Python 133、Rust 50、零警告。引擎三轮优化闭环：Pass 剪枝 → PostGraph 声明化 → 纹理复用，全部有像素级回归证明。

**v33：GPU Pass Profiling**（UE `stat gpu` 缩小版）。前三轮优化都是"理论收益"，这轮补上真实 GPU 计时：

- `src/profiler.rs`：wgpu `TIMESTAMP_QUERY` + pass descriptor 的 `RenderPassTimestampWrites` 打点，resolve/readback 后输出每 pass 毫秒数 + `GPU_STATS_JSON`。设备不支持时自动降级为零开销。
- `AGX_PROFILE=0` 可关闭；`tools/gpu_profile.py` 多次取中位数 / 两场景对比。
- **不影响像素**（7 场景基线哈希一致）。
- **实测发现**（demo 3 次中位数 24.4ms）：Luminance 3.39ms / TAA 3.30 / Fog 3.14 / Exposure Adapt 3.09 / Bright 2.94 / BlurH+V 5.19——1×1 输出的 Exposure Adapt 竟要 3ms，说明**瓶颈在 pass 切换次数（Metal 固定开销 ~2-3ms/pass）而非 shader 算力**。这反向印证了 Pass 剪枝的价值，也指出下一步应"合并 pass"而不是"优化 shader"。

详见 `docs/gpu-profiling.md`。Python 133、Rust 50、零警告。

**v34：Bloom 三 pass 合并为两 pass**（按 profiling 结论"减少 pass 数"实践）：

- `fs_bright_blur_h` 逐采样点算 soft-threshold 再水平加权，数学等价 `Bright → BlurH`；pass 数 **12→11**，删 `blur_h_pipeline`/`blur_h_bg`。
- **像素验证**：`tools/pixel_diff.py` 5 场景 99.6%–100% 像素完全一致，最大差 1/255，avg_luma 不变；基线已更新。
- **收益诚实说明**：GPU 频率漂移使 A/B 毫秒不可靠，只声称结构性收益（少一次 Metal pass 切换、少一张纹理写），不声称具体 ms。测试断言同步更新（Bright Pass → Bright+BlurH Pass）。

Python 133、Rust 50、零警告。

**v35：PostFX 尾部链补齐——FXAA + Color Grading**（逐步逼近 UE）：

- **Color Grading**：对标 UE AgX Look 的 ASC CDL（slope/offset/power + saturation/contrast/temperature），合进 `fs_composite`（ACES 后、gamma 前），**零额外 pass**；默认恒等，存量场景像素不变。
- **FXAA**：对标 UE FXAAShader.usf preset 3（subpix 0.75 / edge 0.166 / min 0.0833），在 tonemap 后的 LDR 空间做，独立 pass；默认关闭，开启时 composite→LDR→FXAA。复用 post_bgl 布局。
- 7 个新 Scene 字段 + 工具层 PARAM_DEFAULTS；演示场景 `scenes/cinematic_grade.json`（暖金色调 + FXAA，color_bins 39→47）。
- 验证：默认路径像素 100% 一致；FXAA 开关 0.25% 像素变化（仅边缘）；基线 8 场景。
- 修了 bins 测试里 Scene 构造缺少新字段的编译错误。

详见 `docs/post-processing-fxaa-color-grading.md`。Python 133、Rust 50、零警告。

**v36：UE5 AgX Tonemapper**（继续逼近 UE 的色调映射）：

- `post.tone_mapper = "aces" | "agx"`（默认 aces 零影响）+ `post.agx_look = "default"|"golden"|"punchy"`；零额外 pass，composite shader 分支切换。
- 完整移植 UE `Unreal-AgX-Tonemapper.usf`（MIT）：input/output 3×3 矩阵、6 项 sigmoid 多项式、log2 EV 编码、三档 Look；WGSL 用显式 dot 避开 HLSL 行主序歧义。
- **两个关键坑**：① UE "零曝光补偿"版 `max_ev=0.526` 配我们的 auto_exposure 会严重过曝（avg_luma 231 / color_bins 7），改用 AgX 默认 4.026 后正常；② UE 的 `pow 2.2` 是配合 sRGB target 的，我们非 sRGB target 只保留 outset 矩阵、跳过 pow 和通用 gamma。
- 演示 `scenes/agx_cinematic.json`；基线 9 场景；ACES 路径逐像素不变。

Python 133、Rust 50、零警告。

**v37：UE5 Contact Shadows**（补足 shadow map 的近距离细节）：

- 对标 UE `ScreenSpaceShadows.usf` 随机抖动版：世界空间短距 ray march → 投回屏幕采样 depth → 重建世界坐标比较沿光方向投影距离；命中判定 `0.4*tol < diff < tol`（UE CompareTolerance 思路）。
- **零额外 pass**（合进 lighting shader）；与 shadow map 取更暗者合成。Scene 参数 `contact_shadow_enabled/length/steps/strength`，默认关闭——存量场景零影响。
- LightUniforms 加 `view_proj`（世界点投回屏幕）+ `contact_params`。
- 演示 `scenes/contact_shadow_demo.json`（室内场景，97.3% 像素一致、接触处阴影自然增强）。
- **已知局限**：掠射角/平面远端会有横向锯齿带（屏幕空间方法固有问题，UE 亦然），用 NoL/depth/距离门槛缓解但不完全消除；详见文档。

详见 `docs/contact-shadows.md`。Python 133、Rust 50、零警告。

**v38：3D LUT Color Grading**（对标 UE ColorGradingLUT）：

- wgpu 3D 纹理（Rgba8Unorm, 33³）+ 硬件三线性采样；在 tonemap 后的 display LDR 空间查表，与 ASC CDL / ACES / AgX 自由组合。
- `post.lut_file` / `post.lut_intensity`；未指定时绑 1³ dummy + 强制 intensity=0（踩坑：白色 dummy 会把画面刷白）。
- 工具链：`tools/cube_lut.py` 生成/校验 Adobe .cube；内置 warm_gold / cool_teal / faded_film 三款电影预设；MCP 新增 `generate_lut` 工具（AI 可直接造 LUT 后 patch_scene 应用）。
- 演示 `scenes/lut_cinematic.json`；基线 11 场景；无 LUT 时零影响。
- 坑：mcp_server 局部 import `PRESETS` 遮蔽了全局同名变量导致 UnboundLocalError——用别名 import 修复。

详见 `docs/color-lut.md`。Python 133、Rust 50、零警告。

**v39：HZB 深度金字塔**（UE 核心基础设施第一步）：

- 对标 UE `FHZBOcclusionTester`：从 depth 生成 R32Float mip 链（2×2 max，标准 depth 保守遮挡；UE reversed-Z 取 min），两个 render pipeline（from_depth / downsample），11 级到 1×1。
- `post.hzb_debug=true` 生成 + mip0 灰度可视化（`pow(1-depth,0.18)` 拉伸）；默认关闭——存量零影响。
- **范围诚实说明**：完整遮挡剔除需 compute pipeline + 包围盒纹理 + 跨帧回读，与当前纯 render-pass 架构冲突，本轮只交付金字塔生成 + 可视化；SSR 层级步进/遮挡剔除留待后续。
- 演示 `scenes/hzb_debug.json`（天空黑、几何轮廓可见）；基线 12 场景。

详见 `docs/hzb.md`。Python 133、Rust 50、零警告。

**v40：视锥剔除 + 上限路线图**：

- 从 viewProj 提取 6 视锥平面（Gribb-Hartmann），每 mesh 局部 AABB → 世界 AABB 测试；视锥外不提交 GBuffer。`post.frustum_culling` 默认开启。
- 实测 `scenes/cull_stress.json`（301 球）：剔除 194（64.5%），GBuffer 0.21ms→0.094ms（**2.2×**），像素零变化；`CULL_JSON` 报告剔除率。
- 顺带发现并抬高硬上限：`MAX_DRAWS` 256→4096（301 实体时 uniform buffer 溢出）。
- **上限判断文档** `docs/engine-ceiling.md`：画质层已接近、规模层差架构；Nanite/World Partition 不追，路线是 GPU-driven → HZB 遮挡剔除 → clustered lighting → instancing。

Python 133、Rust 50、零警告。

**v41：GPU-driven rendering**（用户："做引擎怎么能不使用 GPU 呢？"）：

- **引擎首个 compute pipeline**：compute cull 直接对 indirect draw args 的 instance_count 字段做 `atomicAdd`——一个 dispatch 完成剔除+绘制参数生成，零 CPU 往返、零 readback。
- instanced GBuffer（`@builtin(instance_index)` 从 storage buffer 读 model/材质）+ `draw_indexed_indirect`。第一版接管无纹理 sphere，`post.gpu_driven` 默认 true。
- 301 球：**301 次 draw call → 1 次**，GBuffer 0.212ms→0.070ms（**3×**）；无 TAA 时像素完全一致。
- 关键坑：GPU pipeline 忘设 back-face culling 导致球体颜色异常——与 gbuffer 保持一致后 exact_ratio=1.0。
- **v42 扩展**：接管全部程序化几何（含纹理）——按顶点内容 hash 分桶（区分同 shape 不同参数）+ base-color texture array（1024²×16）+ dynamic uniform offset。fortress 44 mesh→1 draw call；celestial-demo 22 实体全走 GPU-driven。
- 详见 `docs/gpu-driven.md`。Python 133、Rust 50、零警告。

**v43：平台适配层**：

- `src/capabilities.rs`：读 adapter backend/device/features/limits，判定 quality tier（low/medium/high），按实际能力裁剪 GPU-driven / timestamp / texture array 尺寸/层数。`device_features()` 只请求支持的 feature，避免跨平台 device 创建失败。
- 关键认知：wgpu 就是我们的 RHI（=UE 自研的抽象层），跨平台 API 已解决；引擎自己的活是上层策略（能力探测 + 特性降级 + 质量档位）。
- M 系列虽标 IntegratedGpu，但用实际 limits 判 texture size（16k 上限→1024），避免误降级。
- MCP 新增 `gpu_capabilities` 工具（缓存结果）。详见 `docs/platform-adaptation.md`。

Python 133、Rust 50、零警告。

**v44：运行时自适应画质**：

- `src/adaptive.rs`：60 帧滑动窗口 + 迟滞（降 33ms / 升 16ms / 中间带不动）+ 30 帧持续确认 + 90 帧冷却，三档自动开关高成本 pass。baseline 记忆——升级恢复到场景原始值而非硬编码。
- **只接窗口模式**：离屏渲染不受影响（回归确定性）；`ADAPTIVE_QUALITY=0` 可关；tier 变化打印 `ADAPTIVE_JSON`。
- 6 个单测覆盖降级/冷却/中间带/恢复 baseline。详见 `docs/adaptive-quality.md`。

Python 133、Rust 56、零警告。

**v45：GPU 蒙皮 + glTF submesh 合批**：

- `src/shaders/skin.wgsl`：compute 逐顶点混合，CPU 只上传 joint 矩阵（几 KB vs 逐顶点回写）；结果写回原 vertex_buffer（加 STORAGE usage），gbuffer/shadow pipeline 不变。WGSL vec3 对齐陷阱——用 `array<f32>` 手动索引匹配 Rust 紧密布局。
- `post.gpu_skinning` 默认 true。fox-run 像素 97.8% 一致（p99=4，浮点顺序差异）。
- `merge_submesh_parts`：同材质 primitive 按几何内容合并（节点变换烘进顶点），动画 mesh 不合批。`post.merge_submeshes` 默认 true。eiffel mesh 5→4，像素 99.9998% 一致。
- 详见 `docs/gpu-skin-and-merge.md`。Python 133、Rust 57、零警告。

**v46：HZB 遮挡剔除**：GPU-driven cull 升级为视锥+遮挡双剔除，读上一帧 HZB 金字塔（temporal，避免自身依赖）。AABB 投影选 mip + textureLoad 判深度。关键坑：temporal 误差需保守 bias=0.05（0.002 会误剔远景 6.4% 像素）；HZB clear 改 WHITE。开/关像素完全一致。详见 。

Python 133、Rust 57、零警告。

**v47：Clustered Lighting**：解除 4 点光源上限——16×9×16 屏幕分簇 + 光源 storage buffer（256 个）+ 3D 簇索引纹理（R32Uint），shader 按像素所属簇只遍历相关光源。坑：从 view_proj 提取 focal 受相机旋转影响会得到负半径，改投影球心±radius 六个点取 NDC 最大偏移。12 光源验证 5-12 号确实着色，0 光源基线不变。详见 。

Python 133、Rust 57、零警告。

**v48：阴影质量探索**：CSM 尝试后完整回退（atlas 半边映射引入条纹伪影且基线破坏，详见 docs/shadow-quality.md）。落地 PCSS 软阴影：blocker search（textureLoad 真实深度）+ penumbra 估计 + 12 点变半径 PCF。post.soft_shadow 默认 false 保基线，开启后阴影边缘变柔和、无伪影。

**v49：CSM texture_2d_array 重做成功**：每层独立 depth attachment（非 atlas 半边映射），原单张 shadow map 路径完全不动——13 基线零变化。shader 按距离选层采样。post.csm_enabled 默认 false；开启后大场景阴影边缘更清晰、无条纹伪影。坑：near_extent 必须明显小于 far extent，否则两级等价假成功。详见 docs/shadow-quality.md。

Python 133、Rust 57、零警告。

## 设计原则

1. **从零实现**：不依赖引擎框架，代码全自主
2. **公开资料提炼**：公式和管线结构参考 UE/Filament 公开文档，但代码自己写
3. **可验证**：每个渲染特性加进来都能截图对照 QUALITY_SPEC
4. **AI 可迭代**：结构化模块，AI 能定位、修改、验证

**Kenney 风格化小镇套件实测（v63）**：GitHub API 绕过 kenney.nl/itch.io 网络限制，下载 Kenney CC0 Fantasy Town 21 个 GLB（共 504KB + 11KB 共享 atlas），验证引擎风格化渲染零障碍。新增 `scenes/kenney-windmill-plaza*.json` / `kenney-fantasy-town.json`。结论：卡通资产贴图/阴影/SSR 全正常，但"作品级小镇"观感来自密集编排+美术+镜头，不是引擎 pass——与 Poly Haven 写实版对照，两条路线引擎都吃得下。模型源与下载脚本见 `docs/asset-sources.md`。

**程序化场景编排器（v64）**：把美术流程编码成可复用规则——`tools/town_composer.py` 一条命令生成作品级风格化小镇（12 栋完整房 + 树阵 + 广场 + 风车 + 运镜，87 实体）。核心是实测校准的 Kenney 墙片拼装规则（几何贴 0.45 平面、y 从 0 起、4 墙 ±0.05 偏移 + 屋顶 y=1.0×scale），解决了手摆散架问题。同 seed 字节一致、不同 seed 布局不同；`tests/test_town_composer.py` 4 测试守护。产出 `scenes/generated-town.json`。方法论：作品级观感 = 资产 × 编排规则 × 灯光 × 镜头，差距不在引擎 pass 在"把美术决策编码成流程"。全量 Python 156 测试。

**写实路线编排器（v65）**：`tools/gallery_composer.py` 把美术流程编码化扩展到写实 PBR——3 种布光情绪预设（noir/atelier/sunset，雾/曝光/SSR/bloom 成套联动）+ 4 个 Poly Haven CC0 资产（注册表语义名）+ 数据化运镜，一条命令出作品级展厅并可 `render_video.py` 出片。三预设两两像素一致率仅 0.3~1.5% 证明规则生效。新注册 4 模型到 `scene_model.py` 并补 LICENSE.txt（资产库测试强制要求）。坑：`new_entity(model=...)` 不解析语义名，须显式传 `MODELS[key]`。方法论与风格化版一致：作品级 = 资产 × 编排规则 × 灯光 × 镜头，引擎 pass 不变。`tests/test_gallery_composer.py` 4 测试守护。全量 Python 160、考试 9/9、15 基线一致。

**MCP 搜索发现式编排（v66）**：两个编排器接入 MCP（工具 52→54）。核心设计遵循"让模型有搜索工具能力，而不是一股脑全塞"：`composer_presets()` 只给编排器摘要不含资产清单，`compose_scene()` 参数精简，`WORKFLOW` 引导 search 按需发现资产。修 `engine_catalog` 让新 CC0 资产能被中文搜到（索引端加连写别名，不改查询分词以保区分度）、代码 mtime 纳入缓存签名（词表改动自动失效）。`compose_scene` 同时存 scenes/ 和 projects/saved/ 让 load_scene(name) 可用。tests/test_composer_tools.py 6 测试。全量 Python 166、考试 9/9、15 基线一致。

**霓虹视频重做：去光污染（v68）**：用户否决第一版（38发光实体/总emissive 49.2/bloom0.85=满屏灯管）。重做为 1个发光实体/emissive0.5/bloom0.4——色彩靠青/品红/金/紫四色点光打在 DamagedHelmet 上形成分区，而非物体自发光。关键认知：torus是实心几何不适合细环框景；ambient压低+高饱和点光才出色彩分区；青铜鳐鱼自带底座放大后挡主体。最终 output/neon-sanctum.mp4（H.264 1280x720 6秒 2MB）。方法论：emissive总数超过个位数基本就是光污染。

**绚丽演示视频「星夜霓虹」（v67）**：`tools/make_neon_sanctum.py` 通过 MCP 工具链搭场景，出片 `output/neon-sanctum.mp4`（H.264 / 1280×720 / 24fps / 6 秒 / 2.7MB）——星空 + 体积光 + 青紫发光立环框景 + 36 根冷暖柱廊 + 青铜鳐鱼主体 + 能量雨 + 镜面反射 + 推进运镜。迭代踩坑：torus 是实心环不能当细线地面纹、运镜起点在柱廊外侧会被柱子挡、终点过近裁主体。`verify_video` 按 bbox 判 cropped 但实际特写构图没问题——工具辅助不代创作判断。全量 Python 166、考试 9/9、15 基线一致。

**AGX v1.0（类型系统 + 错误恢复）**：看完 GDScript/UE 后攻最后两块核心架构。`var x: int = "oops"` 现在真的报错（带行号+期望/实际类型），支持 int/float/bool/String/Array/Dictionary/Vector3（float 收整数、int 拒小数、无隐式转换）；函数参数/返回类型注解仍容忍（用户函数是编译期内联宏）。`try: / except as e:` 捕获运行时 VmError，`errmsg`/`errline` 自动可读、错误进 trace.errors；未捕获错误仍终止（压幻觉），flow 不被捕获。第 16 题健壮数据解析实测 PASS 16/16。至此 AGX 表达力完整：控制流/函数/容器/字符串/位运算/短路/三元/模式匹配/事件驱动/类型系统/错误恢复全齐。16 题 182/182。

**AGX v1.1（考题答案直接出画面）**：`tools/render_exam.py <answer.agx>` 一条命令把 AI 考生答案跑 VM + 渲染成 PNG，`--video` 出 VM 逐帧推进的 MP4，`--width 3840 --height 2160` 真 4K。修了一个压幻觉漏洞：`main.rs` 离屏渲染原来用 `apply_runtime()` 只同步少数字段（漏 camera.fov/post.exposure/lights[]），画面与评分 trace 是两套状态；现在用 VM 最终 JSON 经 `Scene::from_value()` 完整重建，并加 `--dt` 与评分器 dt=0.1 同源。fov 20 vs 100 画面像素差 37 证明同步生效。示例 `agx/examples/sponza_flythrough.agx` 展示 AGX 驱动真 glTF 资产出 4K 图。

**AGX v1.2（运行时自由相机 + 穿越视频）**：VM 可逐帧写 `camera.position = Vector3(...)` / `camera.look_at = Vector3(...)`，渲染器以最高优先级用它（覆盖 camera.path 轨道）；`camera.far/near/shadow_extent` 进白名单。顺手抓到并修了一个隐蔽陷阱：`add_model(target_height=...)` 只用于编译期取景、**渲染器根本不认**——模型一直按原尺寸渲染；新增 `add_model(..., scale=12)` 真缩放。示范 `agx/examples/sponza_walkthrough.agx` 用 12x Sponza + VM 逐帧写相机穿柱廊，`tools/render_exam.py ... --video` 出 `output/exam/sponza_walkthrough.mp4`（1280×720/24帧/2s）+ 4K 关键帧（3840×2160/12MB）——这是"考题答案直接出惊艳画面"的完整闭环。已知边界：`_update` 里全局对象赋值走宽松路径（只校验对象名不校验属性名），编译期 `_ready` 严格校验。86 Rust 测试、16/16 考试、渲染基线全绿。

**AGX v1.3（运行时赋值压幻觉 + 文档门禁）**：补上 v1.2 留下的边界——`_update` 里全局对象赋值原来只校验对象名，`camera.nope = 1` 会静默写进 scene JSON；现在运行时与编译期共用 `OBJ_PROPS` 白名单 + 编辑距离拼写建议，写错当场报错并提示正确名。实体属性同类洞也堵上：`p.positon.x` 报未知属性（带建议），`p.position.w` 报未知轴（原来 `_ => 0` 静默改 x）。顺手修了文档自检 `tools/check_docs.py`：原来把所有代码块包成 `_ready` 编译，把 `try`/`print`/位运算等运行时语法误判为撒谎；现在双路径验证（编译期失败改走 VM，片段缺上下文变量放行、API 错误仍拦截），并修好 5 个不能独立解析的文档示例，25/25 通过。`test_mcp.py` 一处错误 import 也修了。91 Rust 测试、16/16 考试、全部 Python 测试套件全绿。

**AGX v1.4（视觉评分闭环）**：第 17 题「视觉构图」——评分器第一次**真渲染 PNG 并按画面统计打分**，不再只读 trace。`render_stats()` 复用 `render_exam.py` 链路（VM 最终 JSON 完整重建 Scene、--dt 与评分同源），解析引擎输出的 `STATS_JSON`；`visual_metrics()` 用**中心-四角亮度差 / color_bins / 暖色占比 / non_dark_ratio** 四个结构指标，不用 avg_luma（自动曝光会抵消手动 exposure，实测 0.3 vs 4.0 只差 1 个亮度单位）。区分度测试覆盖冷色主体/无主体/浓雾/VM 不驱动四种错误写法。独立考生实测：初版 15/16——四角有陪衬几何导致对比 61.5 略低于阈值 65，看渲染图确认画面确实合格后把阈值调到 55（仍高于白色主体错误版 49.6），参考答案与考生均 16/16，无 False Negative。17 题 198/198。

**AGX v1.5（时间维度画面评分）**：第 18 题「动态运镜」——评分器渲染 4 个时刻比对 32×18 像素指纹，静态画面必挂。发现 `STATS_JSON` 聚合统计抓不到"动"（对称立方体绕转 luma 几乎不变），改用像素指纹：静态差 0、只调曝光差 0.1（自动曝光抵消）、实体移动差 24。判据取多中间帧（1/8/15/22）而非首尾——sin 周期首尾会回到相近位置。区分度覆盖写死位置/假动曝光/幅度太小三种错误，独立考生 PASS 12/12。18 题 210/210。

**AGX v1.6（评分器防作弊）**：发现第18题漏洞——AI 可写"只在采样帧 1/8/15/22 动、其它帧静止"的投机代码，含 `t` 的聪明写法连源码正则都绕过（PASS 12/12）。修复：额外渲染 brief 未公开的隐藏帧 2/5/12/19，验像素指纹也在动——真答案隐藏帧差 4~24，作弊答案全 0。源码正则（拦笨作弊）+ 隐藏帧（拦聪明作弊）双层独立防线。区分度测试新增"只在采样帧动"用例，独立考生重评仍 PASS 14/14。18 题 212/212。

**AGX v1.7（阈值泛化性审计）**：生成 7 个风格不同的真答案变体验证评分器是否过拟合参考答案——发现"大特写"（主体填满画面）挂了主体显著和色彩丰富：中心-四角对比天然为 0、色彩数天然低，但暖色占比 0.998 明显是合格特写。修复：判据加 `warm≥0.8` 补偿分支；错误样本 warm≈0 不受影响仍全挂。固化泛化性守卫测试（三种合理变体期望 PASS）。18 题 212/212。

**AGX v1.8（裸考生实测 + mood 真生效）**：去掉所有踩坑提示让考生只凭文档答题——最终 PASS 16/16 但试错 4 版，暴露 8 条文档缺陷。最严重：`mood` 是假功能（只校验合法值、不写 scene JSON、渲染器不读），AI 写 `mood sunset` 以为调色调其实没变。修复：mood 编译期翻译成 `sky.time_of_day`/`procedural`/`light.color`——同场景 day vs sunset 暖色占比 0.358→0.986。评分器去掉"mood 字面值"检查（限制解法，画面 warm_ratio 已客观判）。其余修复：frame_subject 传参歧义/scale 必须 Vector3/不支持跨行参数/v1.2-v1.3 矛盾/trace.vars 不含全局对象。新增可编译示例覆盖三坑，文档门禁 26/26。18 题 211/211。

**AGX v1.9（方法签名可发现性）**：发现一类静默错误盲区——`add_light` 的 radius/intensity 都是数字，位置写反不报错只是光照悄悄不对；而 `agx_capabilities` 的 methods 只有名字没参数顺序，AI 自查入口最贫瘠。修复：新增 `method_signatures`（参数名/类型/易混提示，旧 methods 保留兼容）；add_light 支持关键字 `radius=3, intensity=1`，倒序也正确映射、拼错明确报错，位置写法仍兼容。Rust 95（+4）、18 题 211/211、渲染基线一致。

**AGX v2.0（一键验收）**：把每轮手敲的 6 条回归命令固化成 `tools/verify_all.py`——
`python3 tools/verify_all.py --html` 一条命令跑完 Rust 单测 / 18 个 Python 套件 / 18 题考试 /
渲染基线 / 文档门禁 / 全量 .agx 样例，输出 JSON + 终端摘要 + 单文件 HTML 报告（逐题检查结果可视化）。
`--quick` 跳过渲染基线做快速自检；退出码 0/1 可直接接 CI。实测全绿 6/6（95 Rust、211/211 考试、
26/26 文档），总耗时约 50 秒。失败路径也验证了：故意写坏一份答案，3 道门禁同时抓到、退出码 1。
修了工具自身一个 bug（`--quick` 跳过门禁缺 `seconds` 字段导致报告渲染 KeyError）。

**AGX v2.1（考生答案回归门禁）**：`verify_all.py` 从 6 道升到 7 道——新增独立考生答案回归。参考答案全绿是"作者自己写自己评"，说服力有限；`candidate_answers/` 里 11 份隔离考场里 AI 只凭文档写的答案才是系统有效性的真证据。用基线快照（`tests/game_exam/results/candidate_baseline.json`）记录每份 grade/score，只在状态退化时报警——已知的 `planet_streaming` PARTIAL（考生把 LOD 公式 `log2(d/4)` 写成 `/64`，偏离 brief）留在基线不阻塞 CI，但任何新的退化立刻暴露。实测：故意写坏 `skill_state.agx`，第 7 门单独抓到 `PASS → FAIL` 而考试/样例门禁都没发现——补上了真实盲区。7/7 全绿。

**AGX v2.2（静默错误清零）**：两处"全绿但没覆盖"的盲区一起关掉。① `add_particles` 的关键字原先走任意字段兜底，拼成 `coun=64` 不报错、`count` 悄悄留在默认值——现加 17 字段白名单，未知 key 报 `E_ARGS` 并用编辑距离建议（`coun` → `count`）；`add_light` 拼错也补建议，`method_signatures` 同步列全可调字段。② `verify_all.py` 的 Rust 门禁从 `cargo test --lib` 升到全量 `cargo test`，并汇总所有测试目标的结果（原来只取第一行）——当场抓出 `renderer.rs` 测试里 v1.2 漏初始化 `runtime_eye/runtime_target` 导致的编译失败，已补。全量 cargo test：98 库测试 + 33 bin 测试零失败；新增 3 个关键字校验测试。

**AGX v2.3（门禁不能被自己的分母掩盖）**：继续审其余六道门禁，抓到两处自欺逻辑：考试门禁只比"通过数==总数"，删一道题变 17/17、删几条断言变 210/210 都照样全绿；考生答案门禁只遍历当前目录，基线里有但被删掉的答案静默消失，通过率还从 10/11 变 9/10"变好看"。修复：考试门禁加显式期望 `EXPECTED_GAMES=18` / `EXPECTED_MIN_CHECKPOINTS=211`（加题加断言必须显式改常量）；考生门禁反向遍历 baseline，缺失即退化。新增 `tests/test_verify_all.py` 5 个负向测试，Python 套件 18 → 19 个——门禁自己也在被门禁检查。

**AGX v2.4（基线自身纳入校验）**：v2.3 之后最后一类"事实来源自己骗人"的漏洞。① 考生基线文件一旦丢失，`gate_candidates` 原来会用当前状态静默重建，退化被一起洗白——现在直接失败，重建必须显式传 `--reset-candidate-baseline`。② 渲染基线原来只遍历当前 `CASES`，从 `CASES` 里删掉一个场景、旧基线条目留着照样"全部一致"——`render_baseline.py --check` 加反向遍历，`gate_render_baseline` 另查基线文件存在与条目数 ≥ 15。`tests/test_verify_all.py` 加到 9 个测试（丢失/缩水/显式重建全覆盖）。

**AGX v3.0（考场统一入口）**：验收体系收口后转向考生可用性。发现 `BRIEF.md` —— 考生唯一入口文档 —— 只列了 1~10、17~18 题，**漏了 11~16 六道题**（评分器里明明有），已补齐并嵌入统一命令用法。新增 `tools/exam_cli.py`：`list / brief / grade / render / capabilities` 五条子命令，直接 import `grade_exam.py` 保证与评分同源，`grade` 退出码 PASS=0 / 其余=1 可接脚本。`tests/test_exam_cli.py` 5 个测试固化"考生看见的题目不能比评分器少"。Python 套件 19 → 20。

**裸考生 18 题全实测**：6 个隔离子代理只凭 BRIEF + 对应 brief + AGX_LANG + CLI 自查（禁读答案/评分实现/禁改仓库），**18/18 全 PASS、211/211 检查点**，17 题首轮过、仅 event_ability 自查后第 2 轮过。同时挑出 21 条题干矛盾（breakout 底部既反弹又重置、raycast 正前方没定义轴、tetris 过时的"无法表达"提示、siege dt 打架、lru 称 LRU 实为 FIFO、AGX_LANG 标题 v1.3 却有 v1.9 特性……）——已修主要项并写入 REPORT 第 46 节。**评分全绿和题干自洽是两条独立质量线**：前者证明系统有效，后者决定新人会不会白费功夫。
18 份裸考生答案已固化进 `tests/game_exam/bare_answers/` 并成为第 8 道常驻门禁——以后改评分器/VM/题干，"新人还能不能全过"会被逐份守住。

**AGX v3.1（网上找来的两道压轴题）**：用户："去网上找找考题，来几个高难度的当压轴题"。搜到三类真硬题源——CS184 HW4 布料模拟、BVH/空间哈希加速、Shadertoy SDF raymarch，外加 ICPC WF 等高线寻路。AGX 没有运行时递归，BVH 建树落不了地；选了两道**迭代算法**压轴：第 19 题 Verlet 布料（16 质点 / 约束松弛 / 球碰撞 / 摩擦耗散，12 检查点）、第 20 题 SDF 光线步进（距离场并集 / 自适应步长 / 中心差分法线 / 软阴影，12 检查点）。两题都逼出真语言缺口：`arr[i].x` 被 parser 当实体索引、向量除标量不支持、Vector3 内一元负号——前两项修了 VM（数组分量读写回退），后两项写进 brief 提示。考试 20/20、235/235；新增 4 个区分度测试（去约束/松钉/写死法线/SDF 常数）。

**AGX v3.2（压轴裸考生实测）**：补上上轮留的边界——两个隔离子代理只凭 brief 实测压轴两题：**第 20 题 SDF 首轮 PASS 12/12**，第 19 题布料 8 轮迭代后 PASS 12/12。至此 20 题全部通过裸考生验证。抓到真 False Negative：布料评分器硬编码找 id 前缀 `node`，而 brief 让考生用 `p0`~`p15`——按 `shape=cube` 识别质点修掉，并要求至少 6 个质点真的落下以证明写回发生。又修 4 处题干矛盾（SDF"逐帧推进起点"与验收冲突、两题函数边界与语言文档冲突、软阴影参数缺失、布料误称读 trace 实体位置）。两份答案并入 bare_answers（20 份），考试 20/20、235/235。

**AGX v3.3（压轴题出图抓假阳性）**：给布料压轴题出画面证据，看到的是一整块竖直板子悬在小球上方——而 trace 12/12 全过。两个真问题：① 16 个 cube 默认 scale=1.0 比间距 0.5 大，挤成板子；② 球 radius 默认 0.8 但物理/评分按 1.2 算，布根本没碰到球，而评分只查"没穿球+落下"→ **悬空也 PASS 的假阳性**。修复：答案/brief 写明 radius 用小 scale 用；评分器改为从最终 scene 读球的实际 position/radius 并新增"至少 2 质点贴近球面"检查；新增 test_cloth_gate_rejects_floating_cloth 钉住。SDF 题也出图确认。**方法论：trace 全绿 ≠ 画面语义正确——物理/空间题交付前必须出图看一眼**，这是"机器满分≠真游戏"的第二次实证。8/8 全绿。

**AGX v3.4（画面审计工具化）**：第 50 节出图抓假阳性后，把方法论固化成 `tools/exam_gallery.py`——一条命令给全部 20 题出图 + contact sheet + 证据清单，支持审计考生答案目录。全量审计 20/20 出图成功；逐格检查未见新的语义假阳性（flappy 的"巨大绿柱"是相机取景被 subject 带偏，非评分问题；tetris 的悬空块与"最近一层落定"的简化实现一致）。新增 `test_exam_gallery_renders_all_games`。8/8 全绿。

**AGX v3.5（清理死元数据 subject）**：画面审计曾怀疑 flappy 的取景异常来自 `subject eiffel-tower`——先验证再动手：`Scene` 结构体无 subject 字段、全仓渲染代码不读它、删后三张代表画面哈希完全不变。确认 subject 是纯死元数据（编译期只校验合法性，渲染器不消费），flappy 真因是 camera.distance 太近。文档明确标注 + 清掉 18 份答案的 subject 残留 + 测试钉住。**方法论：画面异常先定位真因，别拿可疑的相似项开刀**（避免软粒子式试错回退重演）。8/8 全绿。

**AGX v4.0（硬件光追接入主管线）**：此前 `raytracing.rs`/`rt_demo.rs` 是独立 bin，主场景只有 shadow map + SSGI。本轮把 RayScene 接进 `Renderer`：mesh 构建时顺手烘世界空间顶点进 BLAS（跳过动画 mesh），main.rs 透传 RT limits（默认 max_blas_geometry_count/primitive_count=0 会 Validation Error）、buffer 补 BLAS_INPUT usage；新增 RT 阴影诊断 pass（默认关闭，`post.rt_shadow_debug=true` 开启）。实测 M4 Pro：7 geometry / 2551 顶点 / 4646 三角形建树成功，`AGX_NO_RT=1` 回退无 RT，`rt_shadow_demo.json` 出图有几何阴影。**诚实边界**：这是诊断可视化，ray query 结果尚未乘进 BRDF 替换 shadow map；骨骼动画 mesh 不进 AS。8/8 全绿，渲染基线一致。

**AGX v4.1（RT 阴影真正进入 BRDF）**：v4.0 的 RT 只是灰度覆盖层。本轮改为独立 R8 visibility 纹理：RT pass 输出到 `targets.rt_shadow_view`，Lighting 加 binding 13 采样，`csm_params.w` 作开关（默认 0 零回归）。关键修正——出图发现**直接替换 shadow map 会丢掉投射到地面的阴影**（ray query 只判该点能否看到光源，不含投影），改成 `min(shadow_vis, rt_v)` 取更暗者后投影恢复。RT pass 从 Particle 后移到 Lighting 前（保证同帧可见）。实测：默认场景哈希与 v4.0 完全一致、渲染基线 15 场景全一致、RT 开启画面阴影更丰富。新增 test_rt_shadow_integrated_into_lighting 钉住 min 合成。8/8 全绿。

**AGX v4.3（RT 运行时门禁）**：此前 RT 只有静态 shader 源码检查——若有人改坏 RT limits（`max_blas_*` 默认 0）或 buffer 缺 `BLAS_INPUT` usage，8/8 门禁照样绿但 RT 运行时 panic。新增 `tests/test_rt.py`（跑真实引擎）：① 支持 RT 时必须建树成功（RT_BLAS_JSON.instances>0）；② `AGX_NO_RT=1` 优雅回退（ray_query=false、不建树、仍出图）；③ RT 阴影画面哈希基线稳定（钉住 v4.1 的 min 合成）。故意破坏 limits 验证过门禁会 fail、恢复后全过。Python 测试 20→21 文件，8/8 全绿。

---

## LLM 配置（让对话真能听懂需求）

```bash
# 方式1：环境变量（推荐，token 不落盘）
export LLM_API_KEY=sk-...
export LLM_BASE_URL=https://tokenhub.tencentmaas.com/plan/v3   # 腾讯云 Token Plan
export LLM_MODEL=hy4-flash                                      # 支持看图片
# 方式2：项目根 llm_config.json（已 gitignore）
```

LLM 输出**结构化执行计划**（JSON），只准调真实存在的 MCP 工具且参数名校验——
不会幻觉出不存在的工具/参数。无 key 时自动降级到规则版，App 照样能跑。
