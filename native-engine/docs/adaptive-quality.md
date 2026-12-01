# 运行时自适应画质（Dynamic Quality）

**日期**：2026-11-29
**目标**：帧率掉了自动关闭高成本 pass，恢复了再逐级开回来。补齐 `docs/engine-ceiling.md` 里"运行时降级"这一项。

## 设计

`src/adaptive.rs` 的 `AdaptiveQuality`，借鉴 UE Dynamic Res / Screen Percentage 思路，但作用在 **pass 开关**而非分辨率：

- **滑动窗口**：60 帧平均帧时间，避免单帧抖动误触发
- **迟滞（hysteresis）**：降级阈值 33ms（<30fps）、升级阈值 16ms（>60fps），中间带 16~33ms 完全不动
- **持续确认**：连续 30 帧满足阈值才切换
- **冷却期**：切换后 90 帧（@60fps 约 1.5 秒）内不再切，防止震荡
- **baseline 记忆**：首次 apply 时捕获场景原始开关值，升级时恢复到它（不硬编码默认值——场景可能本来就关了 SSR）

三档：
| tier | 关闭内容 |
|---|---|
| 0 full | 全部 pass（场景原始设置） |
| 1 medium | SSGI + DOF + 自动曝光（实测省 ~4ms，最大单项） |
| 2 low | 再关 SSR + Motion Blur + Contact Shadow + Bloom（实测再省 ~8ms） |

**档位依据（2026-11-29 GPU 实测）**：`gpu_profile.py scenes/demo.json` 显示
Luminance 2.9ms + Exposure 2.85ms + Bright/BlurH 2.6ms + BlurV 2.54ms
= **10.9ms / 20ms 总时间（54%）**——自动曝光 + bloom 链路才是最大头，
原档位却只关 SSGI/DOF（demo 里根本没开）。
`fs_adapt` 在 `auto_exposure=false` 时提前返回固定曝光、不读 luminance；
composite 在 `bloom_intensity=0` 时短路 bloom 采样。两条都可安全跳过 pass。

## 接入范围

**只接入窗口模式**（`window.rs` 的 RedrawRequested）——离屏渲染是单帧累积，自适应会破坏回归确定性。降级只在 tier 变化时写 scene，不覆盖 VM 每帧更新。

- `ADAPTIVE_QUALITY=0` 环境变量可关闭
- tier 变化时打印 `ADAPTIVE_JSON` 供诊断
- MCP `gpu_capabilities` 返回 adaptive 配置（阈值/各档位内容/说明），AI 可查询

## 验证

6 个单元测试覆盖：
- 快帧不降级
- 持续慢帧触发降级
- 冷却期防震荡
- 中间带不触发
- 禁用时不切换
- 升级恢复 baseline（场景原本 SSR=0.35，medium 档保留该值）

全量回归：Python 133、Rust 30 lib + 26 bin、题库 5/5、文档 2/2、编译零警告、13 场景基线不变（离屏不受影响）。

## 后续

- 更多降级手段：分辨率比例（Screen Percentage）、阴影贴图尺寸、纹理 mip bias
- 显存压力降级：按 `caps.max_buffer_size` 与场景资源占用动态裁剪

## 追加优化：跳过无效 post pass（2026-11-29）

GPU profiling 实测发现 `Luminance / Bright+BlurH / BlurV` 三个 pass 在关闭对应效果时**照跑不误**：
- `auto_exposure=false`：`fs_adapt` 直接返回固定曝光，不读 luminance → Luminance pass 输出无用
- `bloom_intensity=0`：composite 里 `bloom * 0` 丢弃采样 → 两个 bloom pass 输出无用

修复：renderer 按开关跳过 pass；composite shader 在 `bloom_intensity<=0` 时短路采样（避免读未初始化纹理）。

**实测收益**（`gpu_profile.py --compare scenes/demo.json <关掉两效果>`）：
- Luminance / Bright+BlurH / BlurV 各从 ~4ms 降到 0（完全跳过）
- 关掉两效果的场景总 GPU 时间 ~20ms → ~8ms（**-60%**）
- 画面保真：14 场景基线哈希不变；`bloom=0` vs `bloom=0.0001` 像素一致率 99.995%

同步更新自适应档位：medium 加关自动曝光、low 加关 bloom；baseline 记录扩展为 7 项含二者，升级时精确恢复原值。

## 追加优化：AO 关闭时跳过 SSAO pass（2026-11-29）

系统扫描 pass 调度条件发现：`SSR / SSGI / Glass / Fog / MotionBlur / DOF` 都有开关守卫，
唯独 `SSAO Pass` 无条件执行——但 `ao_intensity=0` 时 shader 的 `mix(1.0, ao, 0)` 恒输出 1.0，
整条地平线搜索白跑（实测 1.83ms）。

修复：`ao_intensity>0` 才跑 SSAO；关闭时用空 render pass 把 ao_view 清成 1.0
（lighting shader 照常读到"无遮挡"，画面等价）。

验证：`ao=0` vs `ao=0.0001` 像素一致率 99.57%（最大差 1，浮点舍入）。
新增 `scenes/ao-disabled-demo.json` 并加入基线 CASES（第 15 个场景），守住这条跳过路径。

## 追加优化：TAA 关闭时跳过 pass（架构重构，2026-11-29）

上一轮判断"收益/风险比不划算不做"，这轮按架构思路做了：

**问题**：`taa_enabled=false` 时 TAA shader 早退（`params.y<0.5`）只做直通拷贝，
但全屏 pass 固定开销实测 2.9ms 白花。下游 exposure/bloom/composite 的 bind group
在 create_targets 时硬绑 `taa_view`，导致无法跳过。

**重构**：新增 `make_post_input_bgs(source)`——按运行时 `current`（链末端，可能是
hdr_view 或 chain_views[slot]）重建三个下游 bind group，沿用 `make_chain_bg` 的
运行时创建模式（每帧 3 个 bg，开销可忽略）。`taa_enabled=false` 时跳过 TAA pass，
下游直接读 `current`；`true` 时走原路径（预建 bg 绑 taa_view）。

**验证**（严格）：临时把源码改回旧路径编译、渲染存档，再恢复源码重编译、渲染对比——
**100% 像素一致**（exact_ratio=1.0, mean_abs=0），15 场景基线哈希全不变。
性能：TAA Pass 2.92ms → 0（完全跳过）。

**踩坑**：`cp` 恢复源码后 mtime 没变，cargo 不重编译，导致第一次"对比"其实是
两个旧路径渲染（假阳性）。必须 `touch src/renderer.rs` 强制重编译——
验证架构改动时，先确认二进制真的更新了（用 gpu_profile 看 pass 是否消失）。
