# Post Processing 尾部链：FXAA + Color Grading

**日期**：2026-11-28
**目标**：逐步逼近 UE 的 PostProcessing 尾部链，从"能渲染"到"电影级出片质感"。

## 实现

### 1. Color Grading（ASC CDL，对标 UE AgX Look）

UE 5 的 AgX Look 用标准 ASC CDL：
```hlsl
val = pow(val * slope + offset, power);
return luma + sat * (val - luma);
```
我们的实现（`src/shaders/post.wgsl` 的 `color_grade()`）在 ACES tonemap **之后**、gamma **之前**的线性显示空间做：
- **Slope / Offset / Power**：逐通道 ASC CDL
- **Contrast**：绕中灰 0.5 缩放
- **Temperature**：暖（提 R 压 B）/ 冷（压 R 提 B）简化模型
- **Saturation**：Rec.709 luma 混合

**零额外 pass**：合进 `fs_composite`，因为它是逐像素操作，不需要邻域采样。

**默认值恒等**：slope=[1,1,1]、offset=[0,0,0]、power=[1,1,1]、sat=contrast=1、temp=0 → 像素验证 100% 完全一致（个别 ±1 舍入）。存量场景零影响。

### 2. FXAA（对标 UE FXAAShader.usf / FXAA_PRESET=3）

关键约束（来自 NVIDIA Fxaa3_11.usf 源码注释）：
- 必须在 **tonemap 之后、LDR 非线性空间**做——我们的 composite 已输出 gamma 2.2，正好符合
- 亮度用**感知空间**：`sqrt(dot(rgb, [0.299,0.587,0.114]))`
- UE preset 3 参数：subpix=0.75, edgeThreshold=0.166, edgeThresholdMin=0.0833

实现（`src/shaders/fxaa.wgsl`）：亮度极值检测 → 边缘方向判断 → 4 步 span 搜索 → subpix 混合。

**独立 pass**：FXAA 需要邻域采样，无法合进 composite。为省开销：
- `fxaa_enabled=false`（默认）→ composite 直出 final_view，零额外开销
- `fxaa_enabled=true` → composite 写 LDR 中间纹理 → FXAA 读它写 final_view

复用 `post_bgl` 布局（FXAA shader 只声明前 3 个 binding），不新增 layout 类型。

## Scene 参数

```json
{
  "post": {
    "fxaa_enabled": true,
    "color_slope": [1.08, 1.0, 0.92],
    "color_offset": [0.01, 0.0, -0.01],
    "color_power": [0.95, 1.0, 1.05],
    "color_saturation": 1.15,
    "color_contrast": 1.1,
    "color_temperature": 0.12
  }
}
```

全部已加入 `tools/scene_model.py` 的 PARAM_DEFAULTS，AI 可通过 `patch_scene` 调整。

演示场景：`scenes/cinematic_grade.json`——暖金色调 + 提升对比度 + FXAA，avg_luma 152.48→150.35，color_bins 39→47。

## 验证

- **默认恒等**：8 场景基线中 7 个存量场景像素 100% 一致（±1 舍入），基线已更新
- **FXAA 开关**：同场景 `fxaa_enabled` true/false 哈希不同，0.25% 像素变化（仅边缘），max Δ=50——符合 FXAA 只在边缘平滑的预期
- **全量回归**：Python 133、Rust 50、题库 5/5、文档 2/2、零警告

## AgX Tonemapper（UE5 默认，对标 Unreal-AgX-Tonemapper.usf / MIT）

UE 5 默认用 AgX 替代 ACES，核心优势是高光滚降和色相保持。实现（`src/shaders/post.wgsl`）：

- **完整数值**：input/output 3×3 矩阵、6 项 sigmoid 多项式（`15.5x⁵ − 40.14x⁴ + 31.96x³ − 6.868x² + 0.1191x − 0.00232`，mean error² 3.67e-6）、log2 EV 编码。全部来自 Troy AgX OCIO config。
- **矩阵方向**：UE HLSL 用行主序 `mul(v, M)`；WGSL 用显式 `dot(v, row)` 实现，避免主序歧义。
- **EV 范围**：源码里 UE 为"零曝光补偿"把 `max_ev` 从默认 4.026 改成 0.526——但我们的 auto_exposure 已把场景提到中灰，用 0.526 会严重过曝（实测 avg_luma 231 / color_bins 7）。**改用 AgX 默认范围 -12.47393 / 4.026069** 后正常。
- **gamma 处理**：UE `AgxEotf` 的 `pow 2.2` 是为配合 sRGB render target（硬件再做 gamma 编码还原）；我们是非 sRGB 的 Rgba8 target，故**只保留 outset 矩阵、跳过 pow 2.2 和通用 gamma**——AgX 输出已是 display-referred。
- **三档 Look**：default / golden / punchy（UE 预设的 slope/power/sat），叠加用户的 CDL 参数。

**可切换**：`post.tone_mapper = "aces" | "agx"`（默认 aces，存量场景零影响），`post.agx_look = "default"|"golden"|"punchy"`。零额外 pass（同一个 composite shader 分支）。

**视觉对比**（demo 场景）：ACES 偏青绿冷调；AgX default 偏暖灰；AgX punchy 对比更强、色温更暖，高光球体不再被洗白。演示场景 `scenes/agx_cinematic.json`。

## 已知问题

GPU profiling（`docs/gpu-profiling.md`）的报告里不显示 FXAA Pass——条件执行的 pass 在 timestamp 上报中缺失，但功能正常（像素差异证明已执行）。推测与 `final_view` 的 timestamp 写入有关，待查。
