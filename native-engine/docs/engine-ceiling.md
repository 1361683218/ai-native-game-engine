# 引擎上限：差距、判断与路线

**日期**：2026-11-28
**问题**：这个引擎的上限不如 UE，对么？怎么解决？

## 结论

**是的，但差距不在"画质"，在"规模"。** 过去十余轮补的 AgX / LUT / Contact Shadows / FXAA / HZB 都属于画质层，这一层已相当接近 UE。真正的上限差距是架构性的：

| 维度 | 当前引擎 | UE5 | 性质 |
|---|---|---|---|
| 几何规模 | CPU 逐实体 draw call，MAX_DRAWS=4096 | Nanite 十亿三角形 | 架构 |
| 光源 | 4 个硬编码点光源 | Clustered，数千动态光源 | 架构 |
| 剔除 | 新增视锥剔除；HZB 金字塔刚生成 | HZB + GPU-driven indirect draw | 架构 |
| 世界 | 单场景全常驻 | World Partition 流式加载 | 架构 |
| 画质 | ACES/AgX/LUT/SSGI/Contact Shadow 基本齐 | 同类特性 | 已接近 |

## 判断：不要全追

- **Nanite / World Partition**：几千人年工程，且不是"对话中快速出片"场景的瓶颈——不追。
- **画质层**：边际收益递减，够用即可。
- **规模层**：有选择地攻，按性价比排序。

这个引擎的定位是 **AI 出片工具链**（对话中秒级迭代、MCP 工具驱动），不是通用商业引擎。UE 做不到"一句话生成场景并出片"——这是优势，不要为了追平 UE 而丢掉它。

## 已解决：CPU 提交瓶颈的第一步

**视锥剔除**（`post.frustum_culling`，默认开启）：
- 从 viewProj 用 Gribb-Hartmann 提取 6 个视锥平面
- 每个 mesh 创建时算局部 AABB，每帧经 model 矩阵变换到世界，做 AABB-视锥测试
- 视锥外的 mesh 不提交到 GBuffer pass（Shadow pass 保持全量，避免截断阴影）

**实测**（`scenes/cull_stress.json`，301 个散布球体）：
- 剔除 194 / 301（64.5%），`CULL_JSON` 报告可见 107
- GBuffer pass：0.21ms → 0.094ms（**2.2× 加速**）
- 像素完全一致（视锥外物体本就不可见，12 场景基线哈希不变）

**顺带发现的硬上限**：`MAX_DRAWS` 原为 256，301 实体时 uniform buffer 溢出崩溃。已提到 4096（4MB buffer）——这是"抬高上限"而非"消除上限"，真正的解除需要 GPU-driven。

## 后续路线（按性价比）

1. **GPU-driven rendering**（compute + indirect draw）——✅ **已完成（2026-11-28）**：引擎首个 compute pipeline，compute 直接 atomicAdd 到 indirect args 的 instance_count，一个 dispatch 完成剔除+参数生成。301 球体从 301 次 draw call 降到 1 次，GBuffer 3× 加速。第一版接管无纹理 sphere，其余机械扩展中。详见 `docs/gpu-driven.md`。
2. **HZB 遮挡剔除** —— ✅ **已完成（2026-11-29）**：cull compute 读上一帧 HZB 做屏幕空间 AABB 遮挡测试，与视锥剔除互补。保守 bias=0.05 保证零误剔。详见 。
3. **Clustered lighting** —— ✅ **已完成（2026-11-29）**：16×9×16 分簇 + 光源 storage buffer + 3D 簇索引纹理，4 光源上限解除（256 上限）。详见 。
4. **Instancing**：相同 geometry 的实体合并 draw call，与视锥剔除叠加收益。

前两项解除几何规模，第三项解除光源规模，第四项是低成本优化。

## 验证

- 视锥剔除：301 实体场景 GBuffer 2.2× 加速，像素零变化
- 12 场景基线哈希不变
- 全量回归：Python 133、Rust 50、题库 5/5、文档 2/2、零警告
