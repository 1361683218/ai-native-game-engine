# Clustered Lighting（解除 4 光源上限）

**日期**：2026-11-29
**目标**：把延迟光照的 4 点光源硬上限，改为屏幕分簇——支持数十到数百光源。

## 实现

- **`src/clusters.rs`**：`build_clusters()` 按光源球投影范围分簇。CLUSTER_X/Y/Z = 16×9×16（屏幕 tile + 深度 slice），每簇 32 slot（slot0=计数，slot1..=索引），最多 256 光源。
  - 屏幕半径用**投影球心 ±radius 的 6 个世界轴向点**取 NDC 最大偏移——比从 view_proj 提取 focal 稳健（不受相机旋转影响）。调试中发现提取 focal 得到负值 `ndc_r`，导致所有光源都没进簇。
- **光源数据**：从 `LightUniforms` 的 `[[f32;4];4]` 改为 storage buffer（每光源 2 个 vec4，32B），shader 用 `@group(0) @binding(10)`。
- **簇索引表**：3D 纹理 `R32Uint`（512×9×16），CPU 每帧 `write_texture` 上传，shader 用 `textureLoad` + `@binding(11)`。
- **lighting shader**：按像素 uv + 深度算 cluster index，只遍历该簇的光源列表（而非全部光源）。
- **Scene 解析**去掉 `.take(4)`。

## 验证

- 3 个单测：簇表维度正确、中心簇包含光源、12 光源全部进入某簇
- 12 光源场景渲染成功；前 6 vs 后 6 光源画面有 9.7% 像素差异——证明 5-12 号光源确实被着色（4 上限解除）
- 0 光源场景：13 场景基线全部不变
- 全量：Python 133、Rust 30 lib + 30 bin、题库 5/5、文档 2/2、零警告

## 后续

- 当前分簇在 CPU（光源少时开销可忽略）；数百光源时可搬进 compute
- 每簇 32 光源上限：超密集区域会截断，可按光源强度排序优先保留
- 深度 slice 用 NDC 均匀划分；对数划分可改善近处精度
