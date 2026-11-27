# 引擎源码阅读笔记 · 从源码看"质感"是怎么做出来的

不是看别人的感受文章。本笔记直接读三个开源引擎的源码：
- **Filament**（Google）— `Renderer.cpp` / `surface_brdf.fs` / `ToneMapper.cpp`
- **Bevy**（Rust ECS）— `bevy_pbr/src/lib.rs`
- **Godot Sponza** — 基准场景案例（已知你不喜欢其质感，作为对照）

源码已克隆到 `engine-study/{filament,bevy}/`（部分克隆）。

---

## 一、Filament：一帧的完整 pass 链（源码实证）

`filament/src/details/Renderer.cpp` 的 `renderJob()` 按这个顺序构建 FrameGraph：

```
view.renderShadowMaps(...)           阴影贴图
ppm.structure(...)                   深度/结构 pass（给 SSAO/接触阴影用）
ppm.transparentPicking(...)          透明物体拾取
ppm.screenSpaceAmbientOcclusion(...) SSAO
ppm.ssr(...)                         屏幕空间反射
fg.addPass("Prepare Color Passes")   准备颜色 pass
RendererUtils::colorPass(...)        主颜色 pass（合成阴影/AO/SSR）
ppm.resolve("Resolved Depth Buffer") 深度解析（给 TAA/DoF）
ppm.motionVectors(...)               运动向量
ppm.taa(...)                         时序抗锯齿
ppm.dof(...)                         景深
ppm.bloom(...)                       泛光
ppm.colorGrading(...)                tone mapping + 色彩分级 + 暗角
ppm.fxaa(...)                        FXAA
ppm.upscale(...)                     动态分辨率放大
ppm.blit(...)                        最终 blit
fg.compile() → fg.execute()          FrameGraph 依赖裁剪后执行
```

**关键洞察**：
1. 用 FrameGraph 组织 pass，依赖驱动的自动裁剪，不是写死顺序。
2. 大量效果在 Color Pass 之前先生成辅助纹理（阴影/AO/SSR/结构），再合成——这是"层次感"的来源。
3. Tone mapping 不在 Color Pass 里单独做，而是合进 color grading；满足条件时甚至作为 Color Pass 的 subpass（`ppm.colorGradingSubpass`），省一次全屏绘制。
4. 雾不是独立 pass，而是 Color Pass 的 EPILOGUE 自定义命令 `ppm.fog(driver)`，或材质 dynamic spec const。

---

## 二、Filament PBR BRDF 源码（`shaders/src/surface_brdf.fs`）

真正的 Cook-Torrance 实现，关键函数：

```glsl
float D_GGX(float roughness, float NoH, vec3 h) {
    // 用 Lagrange 恒等式 ||N×H||² = 1-NoH² 避免高光处浮点抵消
    vec3 NxH = cross(shading_normal, h);
    float oneMinusNoHSquared = dot(NxH, NxH);
    float a = NoH * roughness;
    float k = min(roughness / (oneMinusNoHSquared + a*a), 453.5); // 防 fp16 溢出
    return k * k * (1.0/PI);
}

float V_SmithGGXCorrelated(float roughness, float NoV, float NoL) {
    // Heitz 2014，相关 Smith 遮蔽-阴影
    float a2 = roughness*roughness;
    float lambdaV = NoL * sqrt((NoV - a2*NoV)*NoV + a2);
    float lambdaL = NoV * sqrt((NoL - a2*NoL)*NoL + a2);
    return 0.5 / (lambdaV + lambdaL);
}

vec3 F_Schlick(vec3 f0, float f90, float VoH) {
    return f0 + (f90 - f0) * pow5(1.0 - VoH);
}
```

**为什么这叫"质感"**：
- 移动端用 `V_SmithGGXCorrelated_Fast`（Hammon 2017 近似），高端用完整版——画质/性能分级。
- 材质分支：clearcoat 用 Kelemen、布料用 Charlie NDF + Neubelt、各向异性用 GGX Anisotropic。
- 大量 `PREVENT_DIV0`、`clamp`、fp16 保护——这些细节才是工业级渲染器和玩具 demo 的差距。
- 漫反射默认 Lambert（`1/PI`），可选 Burley（Disney）——能量守恒。

---

## 三、Filament Tone Mapping 源码（`filament/src/ToneMapper.cpp`）

ACES 实现不是简单套公式，而是一整套色彩管线：

```cpp
float3 ACES(float3 color, float brightness) {
    float3 ap0 = Rec2020_to_AP0 * color;
    // Glow 模块：根据饱和度和 YC 加入发光补偿
    float saturation = rgb_2_saturation(ap0);
    float ycIn = rgb_2_yc(ap0);                    // YC = ~Y + 1.75*Chroma
    float s = sigmoid_shaper((saturation - 0.4f)/0.2f);
    float addedGlow = 1.0f + glow_fwd(ycIn, 0.05f*s, 0.08f);
    ap0 *= addedGlow;
    // 红通道修正 + AP0→AP1 + 全局去饱和
    ap1 = mix(dot(ap1,LUMINANCE_AP1), ap1, 0.96f);
    // RRT+ODT 拟合（100nit 显示器）
    constexpr float a=2.785085f, b=0.107772f, c=2.936045f,
                    d=0.887122f, e=0.806889f;
    float3 rgbPost = (ap1*(a*ap1+b)) / (ap1*(c*ap1+d)+e);
    // 暗环境gamma补偿 + ODT去饱和
    ...
}
```

还提供 PBR Neutral / AgX / Filmic / GT7 / Generic 等多种映射器。
**这解释了为什么"自己写的 ACES"看起来不对**——完整 ACES 有色域变换、glow、红修正、暗环境补偿，不是一条曲线。

---

## 四、Bevy：现代 Rust 引擎的渲染能力清单（源码实证）

`crates/bevy_pbr/src/lib.rs` 的 `PbrPlugin::build()` 注册的插件就是它的能力表：

```rust
.add_plugins((
    MeshRenderPlugin, MaterialsPlugin, MaterialPlugin,
    ScreenSpaceAmbientOcclusionPlugin,   // SSAO
    FogPlugin,                            // 距离雾
    LightmapPlugin, LightProbePlugin,     // 烘焙光照 + 光照探针
    GpuMeshPreprocessPlugin,
    VolumetricFogPlugin,                  // 体积雾（God Ray）
    ScreenSpaceReflectionsPlugin,         // SSR
    ScreenSpaceTransmissionPlugin,        // 透射
    ClusteredDecalPlugin, ContactShadowsPlugin,
))
.add_plugins((
    ScatteringMediumPlugin, AtmospherePlugin,  // 大气散射
    GpuClusteringPlugin,                       // 簇光照
));
// deferred 渲染 + meshlet（类 Nanite）
if self.add_default_deferred_lighting_plugin { app.add_plugins(DeferredPbrLightingPlugin); }
#[cfg(feature="meshlet")] MeshletPlugin  // 虚拟几何体，类 UE5 Nanite
```

还内置三张关键 LUT：`Bluenoise`（时空蓝噪）、`AreaLightLuts`（LTC 面光）、`DfgLut`（split-sum 近似）。

**关键洞察**：
1. Bevy 已经具备接近 UE5 的核心渲染特性：meshlet（Nanite 类）、SSR、体积雾、大气、SSAO、接触阴影、簇光照、deferred。
2. 这些都是**插件化**的，可以按需开关——这是"引擎给 AI 调用"的理想形态。
3. 用 WGSL（`.wesl`）着色器 + wgpu 后端，跨平台（Metal/Vulkan/DX12），Rust 编译成 exe/dmg 天然支持。

---

## 五、结论：引擎底座建议（基于源码，非感受）

| 候选 | 源码质感能力 | 打包 | AI 可改引擎 | 结论 |
|---|---|---|---|---|
| Filament | PBR/IBL/SSAO/SSR/TAA/ACES/AgX 顶级 | C++ lib，可做 exe/dmg | 中（C++ 复杂） | **渲染质感参考首选**，读它的 shader/管线 |
| Bevy | meshlet/SSR/体积雾/大气/SSAO/簇光照/deferred | Rust → exe/dmg 原生 | 高（ECS 插件化、Rust 可验证） | **引擎底座首选**：质感特性齐全 + 能打包 + AI 易驱动 |
| Godot | 有 SDFGI/VoxelGI/SSR，但你不喜欢其质感 | 能导出 exe/dmg | 中 | 排除（用户明确不喜欢） |
| UE5 | 最强质感 | 能打包 exe | 低（下载不了、C++ 重） | 排除（环境限制） |

**下一步**：用 Bevy 做引擎底座，把 Filament 的 BRDF/tone mapping 源码移植成 Bevy 的自定义材质/后处理，
基准场景用 Sponza（有现成 glTF 资产）。先跑通"能渲染 + 能测帧数 + 能打包 exe/dmg"，再补战斗手感/模型/音效。

这不是看视频猜的，是读完 `renderJob()`、`surface_brdf.fs`、`ToneMapper.cpp`、`PbrPlugin::build()` 得出的。
