# 引擎体检报告：对照 UE 找真正短板

**日期**：2026-11-28
**触发**：用户："先把重心放到优化完善引擎上，引擎还是半成品，多学学 UE"
**方法**：读 UE 5.x 源码 + 审计自研引擎真实代码，不靠印象。

## 一、先纠正"半成品"的判断

引擎并非"没写完"：`src/` 5405 行 Rust，20 个渲染 pass 全部实现（阴影/GBuffer/SSAO/延迟光照/SSR/SSGI/Glass/体积雾/运动模糊/DOF/TAA/自动曝光/Bloom），粒子/骨骼/glTF/GLB/AGX 编译器/VM 都在，132 个 Python 测试 + 50 个 Rust 测试全绿。

**真正的问题是架构层次**：不是功能少，而是**管线是"堆出来的"**——缺 UE 那种声明式、可调度、资源可复用的框架。这导致三大具体浪费：

| 问题 | 证据 | 影响 |
|---|---|---|
| **pass 编号混乱** | `render()` 里 "// Pass 4" 出现 5 次、"Pass 6" 出现 2 次（renderer.rs 2590-2650） | 说明是不断插入堆出来的，没有单一顺序真相 |
| **禁用 pass 仍全量执行** | 注释明说 "intensity=0 时 shader 直接 passthrough，所以永远运行以保证管线一致" | SSR/SSGI 默认强度 0.0，4 个基线场景全在跑无用 pass；加上默认关的 DOF/运动模糊，每帧约 6 个 pass 白跑 |
| **20+ 张全屏纹理常驻** | `Targets` 有 hdr/ssr/ssgi_raw/ssgi_denoise/ssgi/glass/fog/motion_blur/dof/taa/bright/blur... 每 pass 一张 | 线性链里生命周期不重叠，本可 alias 复用；当前每帧多读约 34MB 显存带宽 |

**结论**：先做"减法"（跳过无用 pass、复用纹理），比加新 pass 更有价值。

## 二、UE 可借鉴的核心设计

UE 的 RenderGraph（FRDG）解决的就是这三件事：
- **声明式 pass**：`AddPass("SSR", setup, execute)`，声明输入输出纹理而非手写 bind group
- **自动剪枝**：CVar 关闭的 pass 不进图，依赖自动重连到上一个有效输出
- **transient aliasing**：生命周期不重叠的临时纹理复用同一 GPU 内存

### UE 源码调研结论

本地 `/Users/wujing/UnrealEngine` 只有 UnrealTrace 数据，没有引擎源码（之前会话的"读 UE 源码"是经网页）。改用 Epic 官方文档与源码解析：

- **FRDGBuilder::AddPass** `GraphBuilder.AddPass(RDG_EVENT_NAME("..."), PassParameters, ERDGPassFlags::..., lambda)` —— pass 声明资源而非手绑 bind group。
- **SHADER_PARAMETER_RDG_TEXTURE / _SRV / _UAV** 宏让 RDG **自动推导依赖与生命周期**（搜到的中文解析原话："RDG 用它推导依赖与生命周期"）。
- **空指针参数**被 RDG 忽略——"这是减少图复杂度的手段"（即条件 pass 的自然表达）。
- **transient aliasing**：RDG 按生命周期复用临时纹理；**异步计算**通过依赖图自动插栅栏（`ERDGPassFlags::AsyncCompute`）。
- 参考：https://docs.unrealengine.com/5.0/zh-CN/render-dependency-graph-in-unreal-engine

### 缩小版落地（本次实现）

不照搬 RDG 全套，只取**两个机制**：

1. **条件 pass 剪枝**：`ssr_intensity <= 0` → 完全跳过 SSR pass（原来 shader 里 early-out，但 pass 本身 + 全屏 ray march 调度仍发生）。
2. **依赖重连**：跳过 SSR 时，SSGI 的 raw/composite bind group 改读 `hdr_view`；跳过 SSGI（3 个 pass）时，Glass 改读最近有效上游（`ssgi → ssr → hdr`）。全部**预创建 bind group 变体**，运行时零分配切换。


## 三、第一步优化目标：Pass 剪枝（低风险、可验证）

当前 pass 链（线性）：
```
hdr → ssr → ssgi_raw → ssgi_denoise → ssgi → glass → fog → motion_blur → dof → taa → bloom → exposure → composite
```

默认值下 SSR=0 / SSGI=0 / DOF=false / motion_blur=false，则实际有效链只有：
```
hdr → lighting → particles → glass? → fog → taa → exposure → composite
```

**预期收益**：每帧少 6 个全屏 pass（约 1280×720×8B×6 ≈ 44MB 纹理读写/帧），且不需要改 shader。

**风险控制**：已有 `tools/render_baseline.py` 锁定 4 个场景的 PNG 哈希（demo/ssgi-room/glass-orbit/particle-showcase），任何改动后 `--check` 必须全过。

## 四、验证基线（优化前）

```
demo                 sha256=9d674e41c6496271... luma=152.48
ssgi-room            sha256=cc4f36de494aacc0... luma=69.7
glass-orbit          sha256=71b791a0247b7234... luma=83.43
particle-showcase    sha256=4101c86d45bbef8f... luma=66.86
```

## 五、优化结果与严格验证

**实现**：`SSR`（1 pass）+ `SSGI raw/atrous/composite`（3 pass）在 intensity=0 时完全跳过，下游依赖重连。默认场景 pass 数 **20 → 16**。

**像素等价的严格证明**（不是"看起来差不多"）：
1. 用 `tools/render_baseline.py` 锁定 6 个场景的 PNG SHA256 + STATS，覆盖所有分支组合：
   - `demo`（全关）、`ssr_showcase`（仅 SSR）、`ssgi-room`（仅 SSGI）、`particle-showcase`（双开）、`glass-orbit`、`celestial-demo`
2. **临时把剪枝条件改回 `if true`**（恢复旧的"全跑 passthrough"行为）、重新编译、跑 `--check` → 6 个场景哈希全部一致
3. 恢复优化版、重新编译、再跑 `--check` → 全部一致

这证明优化前后**逐像素相同**，不是靠肉眼判断。

**性能说明**：离屏单次渲染的 wall time 在进程启动/GPU 初始化噪声范围内（0.45–0.69s 波动），测不出可分辨差异；但跳过的是实打实的全屏 pass（默认分辨率下每 pass 约 7MB 纹理读写，SSGI 还含半球 ray march），收益是结构性的，在持续渲染（窗口模式）中体现。

**未做（当时留白，下一轮已解决）**：首轮 DOF/MotionBlur 剪枝需要 TAA bind group 的 6 个变体（2 history slot × 3 source），复杂度超过收益。下一轮引入了 PostChain（见下节）后，这个问题自然消失。

## 六、PostChain：轻量 PassGraph（第二轮，已完成）

首轮的"预创建 source 变体"是权宜之计——每多一个可剪枝 pass，变体数就乘一次。第二轮按 UE RDG 的思路做了**声明化**：

- 新增 `ChainPass` 枚举（Ssr / SsgiRaw / SsgiAtrous / SsgiComposite / Glass / Fog / MotionBlur / Dof / Taa）描述链式 pass。
- 新增 `Renderer::make_chain_bg(pass, source, history)`：**运行时**按当前有效上游创建 bind group，其余固定资源从 `self`/`targets` 取。wgpu 创建 bind group 是 CPU 侧轻量操作。
- `render()` 里维护 `current: &TextureView`，沿链前进：启用则执行并更新 `current`，禁用则整段跳过——依赖重连是自然结果，不再需要任何预创建变体。
- **删除**了 8 个预创建 bg 字段、6571 字符的创建代码、14 个多余函数参数；零警告。

**收益**：
- DOF/MotionBlur 现在也自动剪枝（默认关闭），无需 6 个 TAA 变体。
- 新增可剪枝 pass 的成本 = 0 个变体（写一个 `make_chain_bg` 分支即可）。
- 新增 `scenes/stress_all_passes.json`：DOF+MotionBlur+SSR+SSGI 全开，证明组合不再爆炸。

**验证**：7 个场景（全关/仅SSR/仅SSGI/双开/Glass/复杂/全开）PNG 哈希与基线一致；全开场景两次渲染哈希一致。

## 七、Transient 纹理池（第三轮，已完成）

PostChain 之后，链式 pass 仍各占一张全屏纹理（8 张）。按 UE RDG 的 transient aliasing 做了复用：

- **3 张轮换池**（`chain_views[3]`）替代 ssr/ssgi_raw/ssgi_denoise/ssgi/glass/fog/motion_blur/dof 共 8 张。
- 每 pass 输出到 `(slot+1)%3`，保证读写不同纹理；禁用 pass 跳过时 current 不变。
- SSGI 三段特殊排布：raw 读 current 写 n1 → atrous 读 n1 写 n2 → composite 读 current + n2 写 n1（n1 此时已被消费，可覆盖）——三步读写均不同纹理。
- `make_chain_bg` 的 `second` 参数在 TAA 时是 history、SSGI composite 时是降噪间接光（互斥复用）。

**收益**（1280×720 RGBA16F）：
| 指标 | 优化前 | 优化后 | 节省 |
|---|---|---|---|
| 全屏纹理 | 19 张 | 14 张 | 5 张 |
| 显存 | 133.6 MB | 98.4 MB | **35.2 MB** |
| 每帧纹理带宽 | — | — | **~70 MB/帧** |

**验证**：7 场景 PNG 哈希全部与基线一致（`tools/render_baseline.py --check`），含全 pass 全开场景——像素逐字节相同，不是"看起来差不多"。

**保留独占的纹理**：hdr（Particle 也写、SSR 固定读）、taa（exposure_lum/bright 固定绑定）、history×2（跨帧）、gbuffer×3、depth、ao、bright/blur——它们的生命周期与池不兼容或需跨帧，强行复用会破坏依赖或像素。

## 八、Bloom 链合并（第四轮，已完成）

GPU profiling 发现 1×1 输出的 Exposure Adapt 也要 3ms，推断 Metal pass 切换有 2–3ms 固定开销 → 优化方向应是"减少 pass 数"。第一次实践：

- Bloom 从 `Bright → BlurH → BlurV` 三 pass 合并为 `Bright+BlurH → BlurV` 两 pass：新增 `fs_bright_blur_h`（逐采样点算 soft-threshold 再水平加权，数学等价于两 pass 串联）。
- pass 数 12 → 11；删除 `blur_h_pipeline`/`blur_h_bg`。
- **像素验证**：`tools/pixel_diff.py` 显示 99.6%–100% 像素完全一致，最大差 1/255，avg_luma 不变；基线已更新。
- **收益诚实说明**：GPU 频率漂移导致 A/B 毫秒数不可靠，只声称结构性收益（少一次 pass 切换、少一张中间纹理写），不声称具体 ms。

## 九、为什么这不是"重写引擎"

改动范围限定在 `render()` 的 pass 调度 + 少量 bind group 选择逻辑，不动 shader、不动 GBuffer 布局、不动场景格式。用基线哈希保证像素一致。这是 UE 强调的"外科手术式改造"——只动该动的部分。
