# 引擎里已落地的计算机优化知识（证据清单）

写报告"哪些优化知识已在引擎里"时参考这份，不要重复查代码。每条附代码位置。

## ✅ 已有

| 优化 | 证据 | 位置 |
|---|---|---|
| LTO + 单码元 + strip | `opt-level=3, lto=true, codegen-units=1, strip=true` | `Cargo.toml:16-19` |
| 粒子实例化 | `Particle Instance Buffer` | `src/renderer.rs:629` |
| 背面剔除 | `cull_mode: Some(wgpu::Face::Back)` | `src/renderer.rs:1254,1287` |
| 确定性粒子（可复现、免累积状态） | `emitter 序号+粒子序号 hash`，PCG 风格整数 hash | `src/particles.rs:3,19` |
| GLB 内嵌纹理零外部 IO | bufferView+mimeType 抽内存字节直建纹理 | `src/gltf.rs:7,160-166,220-225` |
| 离屏/窗口双模式复用同一 pass 链 | 同一 renderer 两种入口 | `src/main.rs`, `src/window.rs` |
| 编译期场景展开（把运行时分支消灭在编译期） | if/for 摊平成确定 scene JSON | `src/agx/expand.rs` |
| 编译缓存 LRU（重复迭代近零开销） | 按源码 hash 缓存，4ms→0.8µs | `tools/agx.py` |

## ❌ 尚未落地（报告里如实说明）

- 空间划分：四叉树 / 八叉树 / BVH / 网格哈希 —— 无
- 视锥剔除（frustum culling）—— 无（只有 GPU 背面剔除）
- LOD（层次细节）—— 无
- 遮挡剔除（occlusion culling）—— wgpu 里有 `occlusion_query_set: None`，未启用
- 对象池 —— 无
- SIMD / 缓存友好布局 —— 无显式 SIMD；bytemuck 做字节布局但未做 AoS→SoA 优化
- 固定时间步 —— 无明确的 fixed timestep 循环

这些是"题库测试后如果要补引擎能力"的候选方向。

## 题库压测中发现的 AGX 语言缺口（待处理）

- ~~**无通用 `add_entity`**~~ **已修复**：新增 `add_entity(id, shape, pos, ...)`，支持 for 循环编译期生成网格/弹孔阵列（实测 4×3 网格生成 12 实体）。题库里 SLG 网格、RTS 编队类题目现在有 L1/L2 表达手段。
- 无数组/字典操作、无用户自定义函数、无 while：A* 开放集、四叉树查询、仇恨表等运行时算法必然是 L3。
