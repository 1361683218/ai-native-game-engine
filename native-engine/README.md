# Native Engine — 从零用 Rust 写的 3D 引擎底座

**不是游戏。不是 Bevy/UE 的封装。是逐行自己写的渲染管线。**

Rust + wgpu（离屏渲染，无窗口依赖）。所有渲染代码自主可控，AI 能读、能改、能迭代。

---

## 为什么要从零

- UE5.6 源码在本机（189 Runtime 模块），但 Lumen 单文件依赖 17 个 UE 内部模块，无法剥离移植
- Bevy 是黑盒底座，AI 不理解它的管线思想就没法改
- 从零写，每一行都是我们自己的，AI 完全掌控

**管线结构参考 UE5.6 源码（本地读源笔记，不入库），但不提取代码。**

---

## 当前实现（原型 0.2 — 多 pass 管线）

| 模块 | 文件 | 说明 |
|---|---|---|
| 数学库 | `src/math.rs` | 从零实现 Vec3/Mat4（含 orthographic），不依赖 glam |
| 程序化几何 | `src/geometry.rs` | 立方体/平面/球/圆柱/圆锥/圆环（带 UV），支持柱廊、尖塔、光环等布景 |
| **glTF 解析器** | `src/gltf.rs` | **从零解析 glTF 2.0：多 buffer / 多 mesh / 多 primitive / 节点层级 TRS / 逐材质纹理 / **骨骼动画（JOINTS_0/WEIGHTS_0 + skin + animation 关键帧）**，不依赖 gltf crate；u16/u32 索引统一升 u32；无 NORMAL 时自动算法线** |
| 模型资产 | `assets/models/` | **7 个 PBR 模型 + 1 套建筑模块**（SciFiHelmet / Corset / WaterBottle / BoomBox / Avocado / DamagedHelmet / **Fox 骨骼动画** / FortModule），纹理压到 1024px，每个目录附 `LICENSE.txt` |
| **场景数据模型** | `src/scene.rs` | **AI 写 JSON 就能搭场景，不改 Rust 代码**；含 `camera.path` 运镜轨道求值 |
| 阴影 Pass | `src/shaders/shadow.wgsl` | 光源视角深度图，PCF 3x3 采样；正交范围按场景尺寸自适应（大场景不再截断） |
| **GBuffer Pass** | `src/shaders/gbuffer.wgsl` | **延迟渲染**：3 张 MRT 存材质（A=法线+valid / B=金属度·粗糙度·自发光 / C=BaseColor+AO），含 glTF 纹理采样 |
| **SSAO Pass** | `src/shaders/ssao.wgsl` | **接触阴影**：简化版 GTAO（8 方向×4 步），复用 GBuffer 法线+深度，输出单通道 AO |
| **Lighting Pass** | `src/shaders/lighting.wgsl` | **全屏延迟光照**：从深度重建世界坐标 → Cook-Torrance BRDF → 方向光 + **点光源数组** + **SSAO** + 阴影 + 天空 + 雾 → 线性 HDR；天空含**程序化大气渐变 / 晨昏 / 太阳月亮盘 / 星空 / FBM 云层**，日夜循环同步驱动方向光与雾色 |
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
| **AI 工具层** | `tools/mcp_server.py` | 26 个 MCP 工具，AI 不写 Rust 就能建场景/运镜/调天空/撒粒子/渲染/打包 |
| 场景模型 | `tools/scene_model.py` | Python 侧场景 schema、预设、校验（对齐 Rust scene.rs） |
| **数据化运镜** | `tools/camera_path.py` | 三次 Hermite 自动切线（UE Sequencer 简化版）+ 5 个运镜预设 + 俯视轨迹 SVG |
| **可视化编辑器** | `tools/camera_editor.html` | 浏览器里拖动关键帧/看通道曲线/导出 `camera.path`，AI 生成初稿后人工微调 |

**多 pass 链**（对齐 UE5.6 `DeferredShadingRenderer.cpp` + `PostProcessing.cpp:440`）：
```
ShadowDepths → GBuffer(MRT×3) → SSAO → Lighting(延迟+程序化天空) → Particle(billboard) → SSR(反射) → SSGI(间接光) → Glass(折射) → VolumetricFog(体积雾) → MotionBlur(速度模糊) → DOF(景深) → TAA(时序) → Exposure(自动曝光) → Bright → BlurH → BlurV → Tonemap
```

**为什么是延迟渲染**（读 UE5.6 源码后的架构决策，笔记在本地 `engine-study/`）：
- UE 的 `EncodeGBuffer()`（`DeferredShadingCommon.ush:843`）把材质拆进 A/B/C 三张 RT，光照放到全屏 pass 做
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

**AI 不写一行 Rust，通过 26 个结构化工具 + 3 个 prompt 调完整引擎**：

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

**接入 WorkBuddy**：在 `~/.workbuddy/mcp.json` 的 `mcpServers` 里加：
```json
"native-engine": {
  "command": "python3",
  "args": ["/Users/wujing/WorkBuddy/2026-11-27-10-57-54/native-engine/tools/mcp_server.py"]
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

插值内核来自 UE5.6 Sequencer 源码：`MovieSceneInterpolation.h:237` 的三次 Hermite、`MovieSceneFloatChannel.cpp:24` 的 `RCIM_Cubic`、`MovieSceneCurveChannelImpl.cpp:604-657` 的 `CalcSmartTangent` 自动切线（极值压平防过冲）。`easing` 支持 `cubic`（默认，最顺）/ `smooth`（零切线）/ `linear` / `hold`（硬切）。**Rust 引擎与 Python 工具共用同一套公式**——`render(time=...)` 和 `render_video.py` 看到的是同一条轨道。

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

**v11：交付前一键验收运镜 + 协议健壮性**。用户反复遇到"视频中段主体被裁才发现"，这轮把验收做成 AI 可调用的工具：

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

原型 0.3：**管线骨架完整，资产与高级特性仍是主要差距**：
- ✅ 管线层：16 pass（阴影→GBuffer→SSAO→延迟光照→粒子→SSR→SSGI→玻璃→体积雾→运动模糊→景深→TAA→自动曝光→bloom→tonemap），点光源解耦，HDR 中间目标，数据驱动场景
- ✅ 交付层：原生窗口 + 实时交互 + dmg 双击启动（120 FPS 实测）
- ✅ 内容层：8 个 CC0 PBR 模型（含 CC0 铁塔地标）+ 22 组件城堡模块 + Fox 骨骼动画；程序化天空（日夜/云/星空）+ 粒子；但无草地/水面，多数旧模型仍偏摆件级
- ⚠️ 高级特性：Nanite / 完整 Lumen 未实现；SSGI 无时域累积 / HiZ / PMREM，噪点高于 Lumen；屏幕空间玻璃中心有单层折射暗核；粒子无软粒子深度差混合；运动模糊无 per-object velocity（靠深度重投影近似）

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
| `.spec` | 声明式意图（短，语义化，如 `{subject,mood,shot}`） | AI / 人 | 编译器 + 人 |
| `.json` | 编译后的完整引擎场景（67 字段展开） | 编译器 | Rust 引擎 |

`.spec` 存 `specs/` 目录，`.json` 存 `scenes/` 目录——**一眼分清"意图"和"产物"**。`.spec` 用 JSON 语法（只是后缀不同），编辑器直接能改。

落盘工具：`save_spec(name, spec)` / `load_spec(name)` / `list_specs()` / `validate_spec(spec)`。保存前**干跑编译校验，坏 spec 拒绝落盘**——保证 `specs/` 里每个文件都能编译成可渲染场景。`compile_scene(spec_file=name)` 直接从 `.spec` 编译，完成"存→取→编译→执行"闭环。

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

**v2 多维扩展**：用户指出 JSON 承载不了"多维度"——确认要四类维度后（变体继承、时间分镜、场景图约束、推理元数据），加 `version: 2` 结构，仍用 `.spec` + JSON 语法（换 YAML 也解决不了继承和关系）。`tools/spec_v2.py` 复用 v1 编译器只负责"展开维度"：

- `base` + `variants.extends` 深合并继承（子只写差异，检测继承循环）
- `timeline[]` 分镜序列（引用变体 + 时长 + 转场，检测悬空引用）
- `graph.entities/relations/constraints` 场景图（ref 逻辑别名 → 真实实体；**确定性才自动翻译**——`look_at` 设 target_y、`supports` 校验位置、`keep_in_frame` 确认已满足；其余进 `unresolved` 不假装生效）
- `meta` 推理元数据（目标/理由/置信度/来源/未知项，原样透传，让 AI 审计自己的决策）

版本路由在 `compile_auto()`，调用方透明；v1 继续工作。**上下文保护**：v2 默认不回传完整 scene（变体多了会撑爆），`handle_request` 统一递归剥离所有 `_` 前缀内部键。

**边界**：`timeline` 只产出分镜计划，`execute` 当前只渲染单个变体（多段合成未实现）；graph 的关系/约束只支持少数确定性类型，其余仅作语义记录。

Python 85 → 87；工具数不变（复用现有工具）；Rust 20/20、零警告。

## 设计原则

1. **从零实现**：不依赖引擎框架，代码全自主
2. **源码提炼**：公式和管线结构来自 UE/Filament 源码，但代码自己写
3. **可验证**：每个渲染特性加进来都能截图对照 QUALITY_SPEC
4. **AI 可迭代**：结构化模块，AI 能定位、修改、验证
