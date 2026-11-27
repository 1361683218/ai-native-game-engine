# UE 5.6 引擎源码阅读笔记（本机完整源码）

源码位置：`/Users/Shared/Epic Games/UE_5.6/Engine/Source`
规模：189 个 Runtime 模块 / Runtime 内 7015 .cpp + 10134 .h（全局含 Editor/Plugins 更多）

**全部结论来自实际源码文件，不是视频/文章。**

---

## 一、一帧怎么渲染：`FDeferredShadingSceneRenderer::Render()`

文件：`Runtime/Renderer/Private/DeferredShadingRenderer.cpp:1442`（3793 行）

函数开头就有源码注释标出的顺序：
```cpp
// 1. Update sky atmosphere
//    This needs to be done prior to start Lumen scene lighting to ensure
//    directional light color is correct, as the sun color needs atmosphere transmittance
// 2. Update lumen scene
```

我从源码里逐条提取的 pass 调用顺序（按行号）：

| 阶段 | 源码调用（行号） |
|---|---|
| 大气/太阳预计算 | `PrepareSunLightProxy` (1544) |
| Lumen 场景更新 | `BeginUpdateLumenSceneTasks` (1566)、`BeginGatherLumenLights` (1569) |
| Nanite 可见性 | `NaniteVisibility.BeginVisibilityFrame` (1588) |
| 距离场场景 | `PrepareDistanceFieldScene` (1614) |
| 深度预通道 | `RenderPrePass` (2089) / `RenderPrePassHMD` (2094) |
| Nanite 光栅化 | `RenderNanite` (2110) |
| 遮挡剔除 | `RenderOcclusion` (2320) |
| 阴影深度图 | `RenderShadowDepthMaps` (2520, 2546, 2792) |
| 头发 | `RenderHairPrePass/BasePass` (2530-2531) |
| Lumen 场景光照 | `RenderLumenSceneLighting` (2596) |
| **Base Pass** | `RenderBasePass` (2602) |
| 云 | `RenderVolumetricCloud` (2774, 3052, 3141, 3472) |
| 速度缓冲 | `RenderVelocities` (2858) |
| **延迟光照** | `RenderDeferredLighting` block (2901) |
| - Lumen GI 第一次 | `RenderDiffuseIndirectAndAmbientOcclusion(bCompositeRegularLumenOnly=false)` (2910) |
| - 直接光 | `RenderLights` (2959)、`RenderMegaLights` (2963) |
| - Lumen GI 合成 | `RenderDiffuseIndirectAndAmbientOcclusion(bCompositeRegularLumenOnly=true)` (2976) |
| - 反射/天光 | `RenderDeferredReflectionsAndSkyLighting` (2986) |
| - 次表面散射 | `AddSubsurfacePass` (2993) |
| 天空大气 | `RenderSkyAtmosphere` (3102) |
| 雾 | `RenderFog` (3113)、`RenderLocalFogVolume` (3127) |
| 半透明 | `RenderTranslucency` (3167, 3302)、`RenderDistortion` (3317) |
| 单层水 | `RenderSingleLayerWater` (3171) |
| 光束 | `RenderLightShaftBloom` (3382) |
| 后处理 | `AddPostProcessingPasses` (3578) |

一句话：**阴影/Nanite/Lumen 先准备辅助数据 → BasePass 出 GBuffer → Lumen GI + 直接光 + 反射 → 大气/雾 → 半透明 → 后处理**。

---

## 二、质感的核心机制（源码实证）

### 1. Lumen 跑两次 + 异步重叠（关键工程细节）

`DeferredShadingRenderer.cpp:2910-2986`：
```cpp
RenderDiffuseIndirectAndAmbientOcclusion(..., bCompositeRegularLumenOnly=false, ...);
// ... 中间做 RenderLights / RenderMegaLights / 半透明体积 ...
// Do DiffuseIndirectComposite after Lights so that async Lumen work can overlap
RenderDiffuseIndirectAndAmbientOcclusion(..., bCompositeRegularLumenOnly=true, ...);
```
源码注释直说："在 Lights 之后做 composite，让异步 Lumen 工作能重叠"——这是质感与帧数兼得的秘密。

Lumen 模块有 65 个文件，核心算法：
- `LumenScreenProbeGather.cpp`（2691 行）— 屏幕探针采集，主力 GI
- `LumenReflectionTracing.cpp` / `LumenReflections.cpp` — 反射
- `LumenSceneLighting.cpp` — 场景光照
- `LumenIrradianceFieldGather.cpp` / `LumenReSTIRGather.cpp` — 其他 GI 路径

Screen Probe 关键参数（源码 CVar）：
```cpp
GLumenScreenProbeTracingOctahedronResolution = 8;  // 八面体追踪分辨率，clamp 4-16
GScreenProbeIntegrateTileSize = 8;                  // 积分 tile 8x8
CVarLumenScreenProbeIntegrateDownsampleFactor      // 1-2，降采样省性能
```

### 2. Nanite 虚拟几何体（"模型太简单"的源码答案）

`DeferredShadingRenderer.cpp` 里 Nanite 流程：
```cpp
NaniteVisibility.BeginVisibilityFrame();       // 1588 可见性
NaniteVisibility.BeginVisibilityQuery(...);    // 1591 可见性查询
RenderNanite(GraphBuilder, ..., NaniteRasterResults, ...);  // 2110 光栅化
RenderBasePass(..., Scene->NaniteShadingCommands[...], NaniteRasterResults);  // 2602 着色
```
核心文件：`NaniteCullRaster.cpp`（剔除+光栅化）、`NaniteShading.cpp`（着色）、`NaniteVisibility.cpp`（可见性）。
源码里有 `GDynamicNaniteScalingPrimary` — 动态预算缩放，按 GPU 负载自动调 Nanite 细节。

**含义**：UE 用"可见性→光栅化→着色"三阶段 + 动态预算，实现海量几何体。"模型太简单"的根因不是模型本身，是没有这套管线。

### 3. 后处理链：`PostProcessing.cpp:440`

源码里的 EPass 枚举就是后处理顺序（权威定义）：
```cpp
enum class EPass : uint32
{
    MotionBlur,
    PostProcessMaterialBeforeBloom,
    Tonemap,
    FXAA,
    PostProcessMaterialAfterTonemapping,
    ...
};
```
入口 `AddPostProcessingPasses()` 在 347 行。57 个 include 涵盖：
`DiaphragmDOF`（电影级景深）、`PostProcessBloomSetup`、`PostProcessEyeAdaptation`（自动曝光）、
`PostProcessTonemap`、`PostProcessBokehDOF`、`TemporalAA`、`FFTBloom`（FFT 泛光）、`PostProcessMotionBlur`。

关键开关（源码 680-739 行）：
```cpp
bDepthOfFieldEnabled = DiaphragmDOF::IsEnabled(View);
bMotionBlurEnabled  = IsMotionBlurEnabled(View) && bMotionBlurValid && !bVisualizeTSR;
bTonemapEnabled     = !bVisualizeMotionBlur;
bBloomEnabled       = View.FinalPostProcessSettings.BloomIntensity > 0.0f;
bEyeAdaptationEnabled = ...Histogram...;
```

### 4. 大气透视：源码注释说明为什么必须最先做

`DeferredShadingRenderer.cpp:1534-1536`：
```cpp
// 1. Update sky atmosphere
// This needs to be done prior to start Lumen scene lighting to ensure directional
// light color is correct, as the sun color needs atmosphere transmittance
```
太阳颜色要先经过大气透射率计算，Lumen 光照才正确——这就是"有大气"和"雾蒙蒙"的质感差别。源码里 `RenderSkyAtmosphere` 在 3102 行应用空气透视到场景。

---

## 三、对引擎决策的影响

1. **UE 质感 = 多 pass 协作 + 异步重叠 + 动态预算**，不是单一效果。之前 web 引擎只做了几个独立 shader，缺的就是这套"管线编排"。
2. **Nanite 不是"加载高模"**，是可见性/光栅化/着色三阶段 + 动态预算。要复刻质感，必须复刻管线结构，而不只是加模型。
3. **Lumen 的两次调用 + async overlap** 说明：GI 计算贵，工程上靠"早启动、晚合成"藏延迟。
4. 后处理顺序是源码硬编码的 EPass 枚举，不是随便堆效果。

**下一步**：本机有 UE5.6 完整源码 + Godot 4.7，但 UE5.6 编辑器本身可能就在本机（源码路径说明装了 UE）。
先确认能否直接用本机 UE5.6 打包 exe/dmg——如果能，就不用自己造引擎，直接用 UE 源码级可控 + AI 通过工具驱动。
如果不能，再考虑从源码提炼管线到 Bevy/自研。

---

## 四、源码证据索引（可复查）

| 结论 | 文件:行号 |
|---|---|
| 一帧渲染主函数 | `Renderer/Private/DeferredShadingRenderer.cpp:1442` |
| 大气先于 Lumen（源码注释） | 同上 `:1534-1536` |
| Nanite 可见性 | 同上 `:1588` |
| Lumen 场景光照 | 同上 `:2596` |
| Base Pass | 同上 `:2602` |
| Lumen 两次调用 + async 注释 | 同上 `:2910` / `:2975-2983` |
| 雾 | 同上 `:3113` |
| 后处理入口 | 同上 `:3578` |
| 后处理 EPass 顺序 | `PostProcess/PostProcessing.cpp:440-446` |
| Lumen Screen Probe | `Lumen/LumenScreenProbeGather.cpp`（2691 行） |
| Nanite 剔除光栅化 | `Nanite/NaniteCullRaster.cpp` |
| Nanite 着色 | `Nanite/NaniteShading.cpp` |
