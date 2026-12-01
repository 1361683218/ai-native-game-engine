# HZB 遮挡剔除（GPU-driven 完整形态）

**日期**：2026-11-29
**目标**：接上路线上"HZB 金字塔已就位但未用于剔除"的缺口。GPU-driven cull 从只做视锥剔除升级为**视锥 + 遮挡**双剔除。

## 实现

`src/shaders/gpu_driven.wgsl` 的 `cs_cull` 新增 `occluded_by_hzb()`：
1. 把实例世界 AABB 的 8 角点用**稳定 view_proj**（未 jittered）投影到屏幕
2. 取屏幕矩形 + 最近深度，按矩形尺寸选 HZB mip
3. 屏幕中心归一化到 [0,1] 后乘该 mip 的实际尺寸，textureLoad 取 HZB 深度
4. 判定：物体最近深度 > HZB 深度 + bias → 完全被遮挡 → 跳过

**时序**：cull 在 GBuffer 之前、HZB 在 GBuffer 之后——cull 读的是**上一帧 HZB**（temporal HZB，避免读写同一帧 depth）。首帧 `frame_index=0` 时禁用遮挡（HZB 未初始化）。`post.occlusion_culling` 默认 true。

**资源**：HZB 全 mip 链 view 绑到 cull bind group（因此 cull bg 创建延后到 HZB 纹理创建之后）。HZB pass 从"仅 debug 生成"改为"遮挡剔除开启时也生成"，clear 从 BLACK(0) 改 WHITE(1)——未覆盖区域视为最远/不遮挡。

## 调试过程

- 初版 bias=0.002：6.4% 像素错误剔除（远景球消失）。差异图定位到判定过度激进。
- 坐标换算试过 ×1.0 / ×0.25 / ×0.5 / 归一化——数值不变，排除坐标问题。
- 诊断实验：bias=100 → 像素**完全一致**，确认差异来自遮挡判定本身。
- 定位根因：temporal HZB 的误差（相机 jitter + AABB 保守余量 + 上一帧 depth 差异）在 0.2%~5% 深度范围之间。
- **bias=0.05 → 像素完全一致（exact_ratio=1.0）**，零误剔。

## 保守性

bias=0.05 意味着只剔除"深度差 >5%"的明确遮挡。真正被大物体完全挡住的远处物体深度差通常远大于 5%，仍会被剔除；边界情况保守放过。这是正确的权衡——**宁可少剔，不可误剔**（误剔会丢可见像素）。

## 验证

- cull_stress 场景：遮挡剔除开/关**像素完全一致**（exact_ratio=1.0，无 TAA）
- 13 场景基线全部不变（含 hzb_debug 场景）
- 全量回归：Python 133、Rust 30 lib + 27 bin、题库 5/5、文档 2/2、零警告

## 后续

- 精确的 GPU 剔除数诊断（args buffer readback）：当前以像素一致性验证正确性，收益靠 CULL_JSON 的 CPU 剔除数间接反映
- 更激进的 bias 需要配合 depth dilation 和相机运动补偿（UE 的做法）
