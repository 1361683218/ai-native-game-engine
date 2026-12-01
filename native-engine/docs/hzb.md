# HZB（Hierarchical Z-Buffer）深度金字塔

**日期**：2026-11-28
**目标**：落地 UE 渲染管线的核心基础设施——层级深度缓冲（Lumen/TSR/遮挡剔除都建立在它之上）。本轮先完成**金字塔生成 + 可视化**，SSR 层级步进留待后续。

## 实现

对标 UE `FHZBOcclusionTester`：

- **mip0**：从场景 `Depth32Float` 取 2×2 **最大值**（标准 depth 越大越近，取 max 作保守遮挡；UE 用 reversed-Z 故取 min）
- **mip N**：从上一级 R32Float 取 2×2 max，逐级降采样到 1×1
- 纹理：`R32Float`，mip 链长度 = `floor(log2(max(w,h))) + 1`（1280×720 → 11 级）
- 两个 render pipeline（from_depth / downsample），不用 compute——引擎目前是纯 render pass 架构
- WGSL 用 `textureDimensions()` 取源尺寸，避免每级更新 uniform

**Scene 参数**：`post.hzb_debug = true` 时生成金字塔并把 mip0 显示为灰度（`pow(1-depth, 0.18)` 拉伸，天空黑/近处亮）。默认 false——**存量场景零影响**（11 场景基线哈希不变）。

演示场景 `scenes/hzb_debug.json`。可视化验证：天空黑、地面灰、柱子/球体/平台轮廓清晰——证明 mip0 从 depth 正确生成。

## 为什么不做完整遮挡剔除

UE 的完整 HZB 遮挡剔除链路：
1. compute shader 一次构建 4 级 mip（GroupMemoryBarrier）
2. 包围盒中心/尺寸写入两张 RGBA32 纹理
3. PS 投影包围盒 8 顶点 → 选 mip 级 → 16 点采样判可见
4. 结果写 RGBA8 RT → **下一帧 CPU 回读** → 决定剔除

这需要引入 compute pipeline + 跨帧回读，与当前纯 render-pass 架构冲突，一次改动风险过大。本轮先交付可验证的基础设施（金字塔生成），后续可在此基础上逐步加：
- SSR 层级步进（粗 mip 快速跳过、细 mip 精确命中）——像素影响可控
- GPU-only 遮挡剔除（不回读，用 indirect draw）

## 已知限制

- 金字塔只在 `hzb_debug` 开启时生成——后续 SSR 接入时需要独立 `hzb_enabled` 开关
- R32Float 纹理非 filterable，调试用 nearest sampler
- 标准 depth 非线性，可视化需要 gamma 拉伸才能看清结构（这是 depth 本身特性，非 HZB 问题）

## 验证

- 默认关闭：11 场景基线哈希不变
- hzb_debug 开启：金字塔生成 + mip0 可视化正确（轮廓清晰）
- 全量回归：Python 133、Rust 50、题库 5/5、文档 2/2、零警告

---

## 追踪：SSR 接 HZB 层级步进为什么不能直接做（2026-11-29）

用户选了这个方向，实测后**主动回滚**——以下是诚实的技术结论，避免后来者重复踩坑。

### 尝试与失败

1. 第一版：用现有 HZB（max pyramid）做"射线段保守跳过"，按世界空间投影距离判断。
   结果 `ssr_hzb` 开/关像素一致率 92.8%、max_abs=91——少数像素反射丢失。
   根因：世界空间投影判断不成立（区域最近几何在屏幕另一位置，投影到射线上
   不代表区域覆盖射线）。

2. 第二版：改成直接比较 NDC depth（`coarse_depth < s.z - margin` 才跳过）。
   结果更糟：一致率 46.9%、max_abs=150。

### 根因：现有 HZB 是 max pyramid，SSR 需要 min pyramid

- **WebGPU depth 是 0=近、1=远**（天空=1.0）。现有 `hzb.wgsl` 取 2×2 **max**，
  得到的是区域内**最远**的东西（天空主导=1.0）。这对遮挡剔除是保守的
  （"最远都不遮挡"→ 不误剔），所以剔除功能正常。
- 但 SSR 判断"射线能否安全跳过某屏幕区域"需要知道区域**最近**几何
  （min depth）：若最近几何都在射线当前点之后，才可跳过。
- 用 max pyramid 做这个判断 → 天空区域恒为 1.0 → 疯狂跳过 → 反射大面积丢失。
  第二版的方向甚至反了（`coarse_depth > s.z` 才该跳过，却写成 `<`）。

### 正确路径（未做，需要独立工程）

1. **新增 min pyramid**：独立 R32Float mip 链 + 2 个 pipeline（from depth 取 min、
   downsample 取 min）。不能改现有 max pyramid——遮挡剔除依赖它。
2. **SSR 绑 min pyramid**，判断改为 `min_depth > s.z + margin` 才跳过
   （区域最近几何仍在射线之后 = 安全）。
3. **temporal 延迟**：min pyramid 也是上一帧 depth。UE 用 temporal HZB 但配合
   reprojection + 保守 bias；本引擎若直接读会有反射拖影风险，需要验证。
4. **验证闭环**：开关两路像素对比 + GPU profiler 的 SSR pass 耗时（软件渲染环境
   噪声大，可能只能靠 ray march 步数作为确定性指标——需要 shader 暴露统计）。

### 判断：暂不追

- 价值：SSR 从 24 步几何级数降到 ~8 步，是真实收益。
- 成本：新增整套 min pyramid 基础设施 + temporal 正确性验证 + 软件渲染下的
  收益测量方案。不是几行改动，是独立工程。
- 风险：本轮两次尝试都产生可见画质退化（max_abs 91/150），说明推导极易出错。
- 结论：**记录在案，不在当前轮硬做**。引擎的 SSR 已是可用的 24 步实现，
  画质层接近 UE；这个优化属于"进一步"，不是"补齐缺口"。

### 回滚验证

所有 SSR-HZB 改动已回滚（Scene 字段 / shader 绑定 / bgl / bg / uniform / HZB 条件）。
15 场景基线哈希全部一致，确认零残留。
