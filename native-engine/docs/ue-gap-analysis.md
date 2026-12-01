# UE 与我们：模块级差距分析

> 动机：UE5.8 的 `Engine/Source`（不含第三方）约 860 万行，我们引擎核心 18,103 行，差约 475 倍。
> 这个数字本身没意义——**要看多出来的 858 万行到底在干什么**。本文按 UE 的 Runtime 模块
> 分类逐项对照，指出哪些是结构性缺失、哪些是有意不做、哪些是最高杠杆的补全方向。
>
> 数据来源：UE Runtime 模块清单来自 Epic 官方文档（`docs.unrealengine.com/.../API/Runtime`，150+ 个模块）。
> 860 万行为维护 UE5.8 源码库的开发者对 `Engine/Source` 的实测估算，非官方数字。

---

## 总览：UE 的 Runtime 分十大类

| 类别 | UE 代表模块 | 我们 | 差距性质 |
|---|---|---|---|
| 1 基础设施 | Core, CoreUObject, Projects, AssetRegistry, PakFile, Json, TraceLog | `math.rs` + wgpu 自带 | **结构性缺失**（反射/GC/资产系统全无） |
| 2 对象与世界 | CoreUObject, Engine(Actor/Component/UWorld), GameplayTags | `scene.rs`（纯数据） | **有意不做**（我们数据驱动，不要 Actor 树） |
| 3 渲染 | RHI, RenderCore, Renderer, MaterialShaderQualitySettings | `renderer.rs` + 22 个 wgsl | **窄而深**（只做一条延迟管线，无 RHI 抽象） |
| 4 物理 | Chaos, ChaosCore, PhysicsCore, ChaosVehicles | 无 | **完全缺失** |
| 5 动画 | AnimationCore, AnimGraphRuntime, ClothingSystem | `gltf.rs` 骨骼蒙皮 + GPU skin | **部分**（能播动画，无状态机/混合树/布料） |
| 6 音频 | AudioMixer, AudioExtensions, AudioLink | 无 | **完全缺失** |
| 7 网络 | NetCore, Networking, Sockets, Iris, OnlineSubsystem | 无 | **完全缺失**（且离屏渲染不需要） |
| 8 输入/UI | InputCore, ApplicationCore, Slate, UMG | `window.rs`（winit 键鼠） | **最小化**（无编辑器/无 UI 框架） |
| 9 脚本/游戏逻辑 | BlueprintRuntime, VerseCompiler, GameplayTasks | `agx/` 语言 + VM | **我们的强项**（别人没有的可验证 DSL） |
| 10 工具/编辑器 | Editor 全域 + UBT/UHT/ShaderCompileWorker | `tools/`（Python MCP 工具层） | **不同形态**（CLI/MCP 替代 GUI 编辑器） |

结论先行：**858 万行里，绝大部分是"游戏引擎作为产品"的东西（对象系统、编辑器、跨平台、网络、音频、物理），不是"渲染画面"的东西。** 我们有意只做第 3 类（渲染）+ 第 9 类（可验证脚本），所以差距是选择性的，不是落后的全部。

---

## 逐类细看

### 1. 基础设施层 — 最大的结构性缺失

**UE 有**：
- `Core`：容器、字符串、内存、线程、日志、配置、模块加载（几十万行）
- `CoreUObject`：UObject/UClass/反射/序列化/**GC**（这是 UE 的基石，几十万行）
- `AssetRegistry` / `PakFile` / `IoStore`：资产索引、打包、流式加载
- `Json` / `XmlParser` / `Cbor`：多格式序列化
- `TraceLog` / `TelemetryUtils`：性能追踪

**我们有**：`math.rs`（Vec3/Mat4/Frustum，从零写）、serde_json、wgpu 自己管资源生命周期。

**差距本质**：UE 的反射 + GC 让它能做到"任何对象都能在编辑器里编辑、序列化、网络复制"。我们是 Rust 静态结构体 + JSON 场景文件——**没有运行时反射，但有类型安全和零 GC**。这个取舍是对的：AI 生成 JSON 比操作 UObject 树简单得多，也是 AGX 能成立的前提。

**要不要补**：不要。补了就是重造 UE，且会破坏"AI 可读可改"的核心优势。

---

### 2. 对象与世界 — 有意不做

**UE 有**：`UWorld` / `AActor` / `UActorComponent` / `UGameInstance` 的继承树，Tick 调度，组件系统。

**我们有**：`Scene.entities: Vec<Entity>`，纯数据，没有继承、没有组件、没有 Tick 生命周期。

**差距本质**：这是"游戏引擎"和"渲染器"的分界线。UE 的世界模型是为了支撑通用游戏逻辑；我们的场景是**一份可序列化的静态描述 + VM 逐帧求值**。做游戏逻辑靠 AGX VM，不靠 Actor 树。

**要不要补**：不补。20 道考题（贪吃蛇、FPS、塔防、布料）已经证明这套数据模型能表达游戏逻辑。

---

### 3. 渲染 — 我们唯一深入的一类

**UE 有**：`RHI`（D3D12/Vulkan/Metal/OpenGL 抽象）、`RenderCore`、`Renderer`（Nanite/Lumen/虚拟阴影/TSR…）。

**我们有**：
- 16 pass 延迟管线（Shadow→GBuffer→SSAO→Lighting→Particle→SSR→SSGI→Glass→Fog→MotionBlur→DOF→TAA→Exposure→Bloom→Tonemap）
- 自研 glTF 2.0 解析（含骨骼动画、多 primitive、节点层级）
- Clustered lighting、GPU-driven cull/indirect draw、GPU skinning、HZB 遮挡
- 硬件 RT ray query 阴影（静态几何）、ACES、3D LUT、GMF 自适应质量

**差在哪**：
- **无 RHI 抽象层**：直接绑 wgpu，只支持 wgpu 覆盖的平台。UE 的 RHI 是几十万行，换来的是一套 shader 跨多 API 编译。
- **无材质系统**：我们的材质是 JSON 里的 metallic/roughness/color 几个数。UE 的材质是节点图 + shader 编译 + 质量级别。这是画面表现力的最大瓶颈——没法写自定义 shader。
- **无 Nanite / Lumen / 虚拟阴影**：已确认短时间做不到（见「诚实状态」）。

**要不要补**：**材质系统是这里唯一值得补的**——不是补到 UE 那样，而是加一个"有限节点材质"：允许 AI 用 AGX 描述简单的材质参数组合（tiling、emissive mask、程序化噪声），编译成 uniform 传给 shader。这比追 Lumen 实在。

---

### 4. 物理 — 完全缺失

**UE 有**：Chaos 物理引擎（刚体、碰撞、约束、车辆、布料、破坏）。

**我们有**：零。

**要不要补**：看目标。20 道考题里的 FPS/追击/包围战都是**逻辑层移动**（VM 写坐标），不需要刚体物理。如果要做"真实物理游戏"才需要——但那是一个独立的大工程（至少 5 万行起步）。**当前不做**。

---

### 5. 动画 — 部分覆盖

**UE 有**：AnimGraph 状态机、混合树、IK、Clothing、Motion Warping。

**我们有**：glTF 关键帧采样 + JOINTS/WEIGHTS 蒙皮（CPU + GPU 两条路径）、骨骼层级 TRS。Fox 模型能跑。

**差在哪**：没有状态机（idle→walk→run 混合）、没有 IK、没有动画事件。考题里的 `motion_capture` 和 `cloth_simulation` 是用 VM 手算的，不是动画系统。

**要不要补**：混合树是性价比最高的一块——两个动画之间按速度 lerp，几百行能做出明显更自然的角色移动。可选。

---

### 6. 音频 — 完全缺失

**UE 有**：AudioMixer、空间音频、混音总线、Sound Cue。

**我们有**：零。

**要不要补**：如果只是"让游戏有声音"，集成一个开源音频库（如 rodio）几十行就能播 wav。但空间音频 + 混音总线是另一个子系统。**当前不做**——因为离屏渲染出片不需要声音，窗口模式才需要。

---

### 7. 网络 — 完全缺失

**UE 有**：复制系统、RPC、会话、Iris、OnlineSubsystem。

**我们有**：零。

**要不要补**：**永远不补**。我们的核心场景是"AI 离线生成画面并验证"，不是多人游戏。补网络对项目目标没有帮助。

---

### 8. 输入/UI — 最小化

**UE 有**：Slate（完整 UI 框架）、UMG、InputCore、ApplicationCore。

**我们有**：winit 窗口 + 键鼠拖拽/WASD/滚轮（`window.rs`），没有 UI 框架。工具层是 Python MCP + HTML 运镜编辑器（浏览器里跑），不是引擎内 UI。

**要不要补**：不补引擎内 UI。AI 通过 MCP 工具操作，人通过浏览器工具微调——这个分工已经成立。

---

### 9. 脚本/游戏逻辑 — 我们的强项

**UE 有**：Blueprint 可视化脚本、Verse 语言、GameplayTasks。

**我们有**：AGX 声明式语言（lexer/parser/codegen/expand/VM，5 千行）+ 158 个 MCP 工具 + 20 道考题验证闭环。

**这是 UE 没有而我们有的东西**：一套**可被 AI 稳定生成、可被客观评分**的游戏逻辑语言。Blueprint 是给人拖的，Verse 是给 UE 内部用的；AGX 是专门为了让 AI 写出可验证代码而设计的。附带能力（`list_capabilities(field=...)` 字段级自查、方法签名可发现性、错误自愈）都是围绕 AI 考生做的。

**要不要补**：继续加强。这是护城河，不是差距项。

---

### 10. 工具/编辑器 — 不同形态

**UE 有**：UnrealEd、蓝图编辑器、材质编辑器、UBT/UHT/ShaderCompileWorker、数十个资产编辑器。

**我们有**：`tools/` 下 67 个 Python 文件——MCP 工具服务器、场景模型、运镜编辑器（HTML）、考试系统、一键验收、画面审计、场景医生（语义 QA）、引擎能力目录。

**差距本质**：UE 的编辑器是 GUI，我们的工具层是 CLI + MCP。形态不同，但覆盖的功能（搭场景、布光、运镜、验证、打包）是对等的。**对 AI 而言 MCP 比 GUI 更好用**——这是有意的选择。

---

## 结论：真正值得补的三件事（按杠杆排序）

1. **材质表达能力**（第 3 类里唯一值得补的）：现在材质只有 metallic/roughness/color/emissive 几个数，限制了画面表现力。加一个有限节点材质系统（AGX 描述 → uniform），比追 Lumen 实在得多。
   - **v4.5 已落地第一步：贴花**（UE `DecalRendering` 缩小版）：scene JSON 的 `decals` 数组在 Lighting 阶段按法线过滤混入 albedo（`src/shaders/lighting.wgsl` binding 14/15），最多 32 个、无贴花零开销，`scenes/decal-demo.json` 演示、`tests/test_decal.py` 门禁。已验证：朝上表面被染色、侧面不受影响。
2. **动画混合树**（第 5 类）：两个动画按速度 lerp，几百行，角色移动立刻自然很多。
3. **一个门面展示场景**：用现成的 Sponza / 雕像资产 + 布光 + 构图，出一能当门面的图。引擎能力已经够，缺的是内容侧的美术活。

**明确不补**：网络、音频总线、物理引擎、UObject/GC、完整编辑器、Nanite/Lumen。这些都是"引擎作为产品"的东西，与"AI 生成可验证游戏画面"的核心目标无关。

**475 倍的代码量差距，拆开看是 90% 的有意不做 + 10% 的真实短板。** 搞清楚哪 10% 是短板，比盯着 475 这个数字有意义。
