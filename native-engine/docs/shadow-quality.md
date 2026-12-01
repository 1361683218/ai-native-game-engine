# 阴影质量探索（2026-11-29）

## 尝试一：CSM 级联阴影 —— 已完整回退

**动机**：单张 2048² shadow map 覆盖 extent 最大 120m，近处 texel 密度不足、阴影糊。

**尝试**：2 级 CSM，4096×2048 atlas（左右各 2048²），近景以相机 target 为中心小范围、远景全场景；shader 按到相机距离选级联，采样 atlas 对应半边。

**结果**：完整回退。原因：
1. 小场景（demo）两级 extent 接近（10 vs 8），级联边界产生**条纹/摩尔纹伪影**
2. 大场景（fortress）近景级联覆盖不到主要可见物体，收益不明显
3. **最致命**：连 CSM 关闭时 13 场景基线都变了——atlas + comparison sampler 半边映射存在系统性坐标错配，未能定位到零误差

教训：shadow atlas 的 uv 半边映射 + PCF 边界 + depth 范围，三者耦合比预期棘手。在拿不出零回归的实现前，不留在默认路径。

## 尝试二：PCSS 软阴影 —— 已落地

**实现**（`src/shaders/lighting.wgsl` 的 `pcss_visibility()`）：
1. **blocker search**：5×5 邻域用 `textureLoad` 读 shadow map 真实深度，收集比接收面更近的遮挡物平均深度
2. **penumbra 估计**：标准 PCSS 公式 `(z_receiver - z_blocker) / z_blocker * light_size`
3. **变半径 PCF**：12 点黄金角盘采样，半径按 penumbra 自适应

`LightUniforms` 加 `soft_shadow_params`（x=开关, y=最大半影 texel, z=blocker 搜索半径, w=保留）。

**开关**：`post.soft_shadow`，**默认 false**——保持 13 场景基线不变。需要柔和阴影的场景显式开启。

**验证**：
- 默认关闭：13 基线全部不变
- 开启 vs 关闭：0.9% 像素变化，集中在阴影边缘（柱子投影变柔和），无伪影
- 全量：Python 133、Rust 30 lib + 30 bin、零警告

**诚实评价**：当前场景尺度小，半影本来就短，视觉差异细微。PCSS 的价值在大尺度/强光源场景更明显。这是"能力就位"，不是"颠覆性画质提升"。

## 后续

- PCSS 的 blocker search 目前固定 5×5；可探索可变搜索窗 + 早退优化

## 尝试三：CSM texture_2d_array —— 重做成功（2026-11-29）

上次 atlas 失败后换个思路：每层一个独立 depth attachment，用 texture_2d_array 而非 atlas 半边映射。

**实现**：
- 新增 csm_texture（Depth32Float，2 层 D2Array）+ 每层独立 D2 view（render attachment）+ full D2Array view（shader 采样 binding 12）
- 原单张 shadow map 路径完全不动：CSM 多一套独立 uniform buffer（每 mesh 一个 slot 存近景 VP）+ 独立 shadow bg；关闭时 shader 走原路径、render 不跑 CSM pass
- shader shadow_visibility_csm()：按到相机距离选层，textureSampleCompare(csm_shadow_array, sampler, uv, layer, z)，PCF 3×3
- 近景 extent 取 min(far_extent × 0.45, switch_dist × 1.2)——必须明显小于远景，否则两级等价无意义
- post.csm_enabled 默认 false

**结果**：
- 13 场景基线零变化（原路径完全没碰）
- CSM 开关对照：demo 小场景像素完全一致（两级覆盖重叠，等价）；fortress 大场景 0.5% 像素变化、差异集中在城堡阴影边缘、无条纹/块状伪影（对比 atlas 版的条纹，array 方案正确）
- 全量：Python 133、Rust 30 lib + 30 bin、零警告

**诚实评价**：技术上正确、零回归、无伪影，但当前场景集（相机远、尺度大）下近景级联覆盖有限，视觉收益细微。默认关闭，需要时可开启。真正的大收益需要场景里有靠近相机的投射物。

**踩坑**：第一次重做时 near_extent 写成 csm_switch_dist × 1.2（demo 下 14.4）反而大于 far extent（11.2）→ 两级等价、像素完全一致——是个无声的假成功，靠对比开关才发现。

**展示场景**：`scenes/csm-near-showcase.json`（相机贴近地面 distance=8、强斜向光、高对比地面），CSM 开启。开/关对照 1.7% 像素变化、放大后可见阴影边缘更锐利，无伪影。已加入 `render_baseline.py` 的 CASES（第 14 个场景），原 13 个基线哈希不变。

**切换距离调优**：从 `clamp(camera_distance × 0.55, 12, 60)` 改为 `clamp(camera_distance × 1.2, 4, 60)`——原公式最小 12 对小场景太大，物体全被判为"近景"但近景 shadow frustum 又 covering 不到，两级分工失效。

**最终诚实结论**：CSM array 版技术上正确、零回归、无伪影，可测差异存在（小场景 1.7%、大场景 0.5% 像素），但**在当前渲染配置下肉眼收益细微**——单张 2048² 在 extent~11m 时 texel 密度已够高（~93/m），PCF 3×3 又平滑了锯齿。CSM 的价值在更大尺度/更近投射物的场景才显著。保留为按需开启的能力。
