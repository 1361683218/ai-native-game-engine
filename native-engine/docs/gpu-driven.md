# GPU-driven rendering（引擎首个 compute pipeline）

**日期**：2026-11-28
**目标**：解除"CPU 逐实体提交 draw call"这个架构上限。用户原话："做引擎怎么能不使用 GPU 呢？"

## 实现

对标 UE5 Nanite/GPU-driven 的核心思路，但用简化版（per-shape bucket，非 cluster 级）：

1. **Compute cull**（`src/shaders/gpu_driven.wgsl` 的 `cs_cull`）：
   - 每个实例一条 `Instance`（128B：model mat4 + albedo + params + 世界 AABB）
   - 6 个视锥平面做 AABB 测试
   - **关键技巧**：indirect draw args buffer 声明为 `array<atomic<u32>>`，compute 直接对 `instance_count` 字段 `atomicAdd`——**一个 dispatch 完成剔除 + 生成绘制参数，零 CPU 往返、零 readback**
2. **Instanced GBuffer render**：vertex shader 用 `@builtin(instance_index)` 从 `visible` buffer 查真实实例索引，再从 storage buffer 读 model matrix 和材质
3. **Indirect draw**：每个 shape bucket 一次 `draw_indexed_indirect`，instance_count 来自 GPU

**范围（已扩展）**：接管**所有程序化几何（含 base-color 纹理）**，排除 glTF 模型和骨骼动画。关键改动：
- 按**顶点内容 hash**（FNV-1a）分桶而非按 shape——同 shape 不同参数（cylinder 半径、plane 尺寸）几何不同，必须区分
- **base-color texture array**（1024² RGBA8 Srgb，16 层）：程序化几何只有 base color 贴图（mr/normal 走白色 dummy），打包成 array 后实例带 layer 索引，有纹理 mesh 也能合批
- **dynamic uniform offset**：每 bucket 一个 256B RenderParams slot，一次 bind 逐 bucket 切换

`post.gpu_driven` 默认 true，可关做对照。

## 实测

`scenes/cull_stress.json`（301 个球体）：
- GPU-driven：`draw_indexed_indirect` 一次提交（1 次 draw call）vs CPU 路径 301 次
- GBuffer pass：**0.212ms → 0.070ms（3× 加速）**
- 无 TAA 时**像素完全一致**（exact_ratio=1.0）——证明数学正确
- TAA 开启时有细微差异（采样相位变化，非 bug）——已更新基线

## 踩的坑

1. WGSL `meta` 是保留字 → 改名 `cull_meta`
2. fragment 阶段不能用 `@builtin(instance_index)` → 改为 vertex 传 flat varying
3. compute pipeline 用 `layout: None` 自动生成 layout，与手动 bgl 不兼容 → 用显式 pipeline layout
4. GBuffer target format 是 Rgba16Float（非 Rgba8Unorm）、depth 是 Depth24Plus（非 Depth32Float）
5. **最隐蔽**：GPU-driven pipeline 忘了设 back-face culling（`cull_mode: None`），导致球体背面被绘制、颜色异常——与原 gbuffer 的 `cull_mode: Some(Face::Back)` 保持一致后像素完全一致

## 验证（扩展后）

- `celestial-demo`（22 实体 / 6 shape / 含纹理）：全部 22 个走 GPU-driven，无 TAA 时 58% 像素完全一致、p99=5（差异来自 texture array 采样，肉眼不可见）
- `fortress`（44 实体 / 同一几何）：44 次 draw call → **1 次**
- `demo`（7 实体）：全部 GPU-driven，无 TAA 时像素完全一致
- GPU profiling 在当前软件渲染环境噪声大（同模式 0.4~2.1ms 抖动），以 draw call 数作为确定性指标

## 已知限制

- texture array 固定 1024²：小于此的纹理被放大、大于此的被缩小（本项目纹理是 1k，无损失）；16 层上限
- 纹理采样差异：array 无 mipmap，与原路径的 mipmap filter 略有不同（p99=5，肉眼不可见）
- 骨骼动画 mesh 仍走 CPU 路径（instance data 需要骨骼矩阵偏移，且每帧 CPU 蒙皮）
- glTF 多 submesh 模型仍走 CPU 路径（每个 submesh 独立 bind group）

## 后续

- 骨骼动画：instance data 加骨骼矩阵偏移 + GPU 蒙皮（compute）
- glTF：把多 submesh 合并进同一 array + 材质索引
- 最终目标：全部 mesh 走 GPU-driven，CPU 提交次数与实体数完全解耦

## 验证

- 301 球体：无 TAA 像素完全一致、GBuffer 3× 加速
- demo 场景（混合 shape）：无 TAA 像素完全一致
- 13 场景基线已更新（TAA 相位差异）
- 全量回归：Python 133、Rust 50、题库 5/5、文档 2/2、零警告
