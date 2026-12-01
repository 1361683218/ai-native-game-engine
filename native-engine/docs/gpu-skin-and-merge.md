# GPU 骨骼蒙皮 + glTF submesh 合批

**日期**：2026-11-29
**目标**：解除 CPU 逐顶点蒙皮和 glTF 多 primitive 提交的上限，补齐 GPU-driven 路线最后两块。

## GPU 骨骼蒙皮

**原路径**：`skin_vertices()` 每帧在 CPU 采样关键帧 → 算 joint 矩阵 → 逐顶点混合（1728 顶点 × 4 骨骼）→ `write_buffer` 回 GPU。

**新路径**（`src/shaders/skin.wgsl`）：
- CPU 只做节点层级采样和 joint 矩阵计算（几十个 mat4 ≈ 几 KB），相比逐顶点变形数据量降两个数量级
- compute shader 逐顶点读 joints/weights + joint 矩阵 → 混合 → **直接写回原 vertex_buffer**
- 关键技巧：vertex_buffer 加 `STORAGE` usage，现有 gbuffer/shadow pipeline 完全不用改——最小侵入接入

**两个 WGSL 布局陷阱**：
1. `vec3<f32>` 在 storage 里是 16 字节对齐，而 Rust `Vertex` 是紧密打包 32 字节（12+12+8）。直接声明 struct 会错位——改用 `array<f32>` 手动索引（每顶点 8 f32），严格匹配 Rust 布局。
2. joints 是 `Vec<[u32;4]>`、weights 是 `Vec<[f32;4]>`，与 WGSL `vec4<u32>` / `vec4<f32>` 布局一致（16B），可直接 cast。

**验证**：`fox-run` 场景，无 TAA 时 97.8% 像素完全一致、p99=4（浮点运算顺序差异，肉眼不可见）；狐狸姿势/形状无错位。单测验证 `joint_matrices` 抽出的矩阵与 CPU 路径一致、无 NaN。

开关：`post.gpu_skinning` 默认 true，false 回退 CPU 蒙皮做对照。

## glTF 多 submesh 合批

**问题**：FortModule 有 45 个 primitive，每个独立 draw call；但只用 3 种材质。

**实现**（`merge_submesh_parts`）：按材质身份（纹理 uri / 内嵌字节签名 / 材质因子）分组，把同材质 submesh 的节点变换**烘进顶点**、索引整体偏移，合并成一个大 mesh。变换烘进顶点后合并结果用单位矩阵，材质取组内第一个。

- 动画 mesh 不合并（`AnimState.sub_index` 会失效）
- 无材质差异的 primitive 才合并；单 member 组不合并
- 开关：`post.merge_submeshes` 默认 true

**验证**：`eiffel-asset-day`（4 submesh / 无 primitive 筛选）mesh 数 5→4，99.9998% 像素完全一致（1 像素 max=8 差异，矩阵乘法顺序）。Fortress 场景每实体只选 1 个 primitive（`e.primitive` 字段），合批帮不上——那是场景设计，不是引擎问题。

## 验证

- GPU 蒙皮：fox-run 像素 97.8% 一致（p99=4），单测验证 joint 矩阵正确性
- submesh 合批：eiffel mesh 5→4，像素 99.9998% 一致
- 13 场景基线全部不变（基线场景不含 fox/eiffel 合批路径）
- 全量：Python 133、Rust 30 lib + 27 bin、题库 5/5、文档 2/2、编译零警告

## 剩余边界

- GPU 蒙皮的 CPU 端仍做节点层级采样（几十个矩阵，开销很小）；完整 GPU skinning 要把动画采样也搬到 GPU，收益有限
- 合批对"每实体选一个 primitive"的场景无效（Fortress 就是这种设计）
- 多材质模型如果材质各不相同，合批退化为原路径
