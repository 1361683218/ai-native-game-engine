# 性能与持续运行预算：架构师级设计

> 2026-12-03。用户两点补充：① 架构要"强大的架构师"设计、要像昨天那样查证、要有硬性能保证；
> ② **游戏是持续运行的，和出片做 mp4 不一样，运行资源要特别注意**。
>
> 本文件是 `docs/distribution_architecture.md` 的性能与资源补充，把形容词换成数字和失效回退。
> 三路查证：轻量 runtime 案例 / 内容寻址与 LangSec / 长会话资源管理，均已核对一手来源。

## 零、根区别：出片是有限批处理，游戏是长驻进程

| 维度 | 出片（render_video / produce） | 游戏（持续运行） |
|---|---|---|
| 终点 | 有限 N 帧，导出 mp4 即结束 | 无终点，60fps 可跑几小时 |
| 资源 | 申请 → 渲染 → 编码 → 释放 | 长期占用，必须回收复用 |
| 正确性 | 每一帧对不对 | 第 10000 帧还稳不稳 |
| 失败 | 重跑一遍 | 不能重跑，必须热恢复 |
| 预算 | 一帧几秒可接受 | 16.7ms 硬预算，超时掉帧 |
| 状态 | 固定种子可复现 | 输入驱动、状态跨帧累积 |

**这个区别已在代码层实证**：`vm::Runtime.step()` 原本不清 `events/errors/prints`，
调用方靠 `filter(frame == 当前帧)` 取本帧事件——队列跨帧累积。窗口/daemon
跑 1 小时、每帧一次音效就是 20 万条 JSON 常驻。已修（见第五节）。

## 一、实测基线（本机 2026-12-03）

- `native-engine` release **10MB**，`studio` **12MB**，`agxc` **878KB**（dmg 117MB 主要是 assets 模型）。
- shader **无 pipeline cache**（grep 确认）——调研显示 shader 编译通常占冷启动 ~85%，是真瓶颈。
- VM `persist` 数组定长（越界明确报错），但 `events/errors/prints` 原为累积队列。
- 已有自适应降级三档（SSGI+DOF → 再关 SSR/MotionBlur/ContactShadow/Bloom），窗口模式生效。
- 已有能力探测 `engine-capabilities`，可做能力协商而非版本兼容层。

## 二、双峰性能预算（硬指标）

调研事实基线：Godot 裁到纯 2D 后 release template 压缩 ~3.2MB（原始 62–70MB）；
PICO-8 卡带 32KB 玩法完整；PlayCanvas 同场景首帧 0.3s vs Unity WebGL 12.9s。
**结论：启动慢不是引擎必然，是"把创作期能力装进玩家端"的结果。**

### 启动（桌面 native）—— 实测已达标

**v9.1 实测修正**：下面表格上半部是调研阶段的推测预算；下半部是 2026-12-04
用 `tools/startup_probe.py` 在本机（macOS / Metal）实测的**玩家路径**数据。
关键结论：**调研里"shader 编译占冷启动 85%"在本引擎不成立**——全部 16 个
shader + pipeline 构造只要 **14ms 量级**，远低于 80ms 预算。因此 P0a 原计划
的"shader 预编译 + pipeline cache"没有收益，已撤销。

特别说明两个坑：
1. wgpu 30 的 `PipelineCache` **只支持 Vulkan 后端**，打包目标是 macOS(Metal)，
   接了是拿不到收益的假优化。
2. 离屏 `render_to_png` 会跑 TAA/自动曝光 **1~32 帧累积**，测出来的"首帧"
   其实是出片耗时（实测 296ms），与玩家启动无关。测量必须走 `daemon` 到
   `DAEMON_READY` 为止——`startup_probe.py` 锁死了这条路径。

| 阶段 | 推测预算（调研） | 实测（daemon，5 次 p50/p95） |
|---|---|---|
| GPU adapter | — | 7.7 / 7.9ms |
| device 创建 | — | 2.7 / 3.6ms |
| Renderer 构造（全部 shader + pipeline） | 冷 400–800 / 热 <80ms | **14.3 / 14.7ms** |
| 到可操作（DAEMON_READY） | 热 ≤300ms | **24.6 / 25.6ms** |
| 二进制 mmap + 资源解码 | 30–80 / 100–300ms | 未单独测（native 静态资源，无解码阶段） |

**验收**：`python3 tools/startup_probe.py --runs 5` → renderer p95 < 80ms、
ready p95 < 300ms 双 PASS（实际 14.7 / 25.6ms）。`tests/test_startup_probe.py`
4 条单测锁死解析/预算/测量路径。继续优化启动已无收益，应转向首帧渲染和稳态帧时。

**runtime 最小 crate 集**：`engine-agx` / `engine-scene` / `engine-renderer` /
`engine-geometry` / `engine-audio` / `engine-hud` / `engine-input` / `engine-window`。
**明确排除**：studio(egui) / llm / mcp / fitness / map_elites / 编译器前端 / 知识库。
验证方法：`cargo tree -e normal` + `nm` 断言 player 二进制 ≤ 20MB 且无 egui/tokenizer 符号。

### 每帧 16.7ms 预算

| 项 | 预算 |
|---|---|
| 输入采样 | 0.3ms |
| VM + 脚本 | 2.0ms |
| ECS / 物理 | 1.5ms |
| 渲染 pass（CPU 提交 2 + GPU 6） | 8.0ms |
| HUD | 1.0ms |
| 余量（spike） | 3.9ms |

**降级顺序**（复用 adaptive-quality）：分辨率 → 阴影 → 后处理 → 粒子 → LOD → 实体密度。
每级切换必须 p99 帧时回落 <16.7ms。CI 回放固定场景断言 p99，注入 2× 负载验证恢复。

## 三、持续运行资源契约（用户重点）

调研确认的失效模式与对策（每条都有真实案例）：

| 失效 | 真实案例 | 对策 |
|---|---|---|
| 队列/数组单调增长 | winit-wgpu 37h 会话每组件漏 100+ buffer | 每帧回收（已修 VM）、池上限、超限返错不扩容 |
| 状态漂移 | dt 累加误差、四元数不归一 | 时间 f64、渲染才 f32；persist 类型锁 |
| GPU 句柄延迟释放 | wgpu `drop` 非阻塞，队列仍在用 | 世代句柄 + fence 后释放；禁 `_update` 内建纹理 |
| 追帧死亡螺旋 | fixed-step 无限追帧 | dt 钳制 + `maxStepsPerFrame≈8` |
| 多游戏互相饿死 | 无隔离的全局 VM | 独立 VM + 内存配额 + 令牌桶；超预算 yield / 暂停 |

### 胶囊声明 + runtime 执行 + 准入验证（三分法）

1. **胶囊声明**：`max_entities` / `max_gpu_mb` / `max_persist_bytes` / 能力白名单 / 不变量断言。
2. **runtime 执行**：每帧资源记账、多游戏隔离、`catch_unwind` 隔离 panic、
   看门狗连续超时降级、切换游戏强制回收、快照排除 GPU 资源按清单重建。
3. **准入验证**：`long_run_check` 升级为资源稳态契约——虚拟 dt 跑百万帧 +
   随机输入/暂停/切换，采样 RSS/GPU/实体数/事件队列/persist 斜率，
   断言 N 帧后增长 <10%、p99 <16.7ms、**斜率≈0** 才准入。

**恢复细节**：resume 时清零 dt（否则暂停后的巨大 dt 会让物理爆炸）、校验不变量。

## 四、信任层（查证结论）

- **CAS + 血缘**：`capsule_id = sha256(AGX源码 ‖ 行为证书 ‖ 版本锁 ‖ 血缘DAG)`。
  内容寻址让"身份=内容哈希"，验证不依赖位置/持有者；同一 digest 只验一次。
  参照 Nix store / Sigstore（签名钉在不可变 digest 而非可变 tag）。
  现有 `gene.py:source_sha12` 升为完整摘要即可。
- **行为证书 vs 星级**：签名只证"谁发布"，星级可通胀；行为证书把信任从断言变成可复算执行结果。
  边界诚实：证明执行 ≠ 证明正确。`certify()` 已是雏形（固定种子+版本钉死+双向绑定）。
- **LangSec/OCap**：AGX 无 IO/网络/shell 动词 → 输入语言停在低 Chomsky 层，
  "良性"可判定，这正是"封闭词汇表即安全边界"的理论依据；
  运行时不给环境权限，只注入显式 capability，`host` 接口是唯一审计面。
- **能力协商优于兼容层**：胶囊头声明 caps，宿主用 `GpuCapabilities::detect()` 做交集、fail-closed；
  兼容层会把旧假设固化为永久分支，复杂度单调累积（ALPN 是正面案例）。
- **工具按工位注入**：Anthropic 实测 58 工具 ≈55k token，建议每任务 5–20 个；
  渐进发现降 85% token。`TOOL_GROUPS` 升级为状态机输出即可。

## 五、已落地（本次）

- `vm.rs`：新增 `recycle_frame_logs()` / `resource_signature()`——双峰在 VM 层的第一次落地。
  离线评分（run_frames / 考试）保持累积快照零回归；窗口和 daemon 长驻模式每帧回收。
- 单测：`long_running_logs_do_not_grow` / `offline_trace_keeps_cumulative_snapshot` /
  `resource_signature_exposes_growth`；engine-agx **106 测试全过**。
- 验证：dev_loop 5/5、考试 20 题 235 检查点、渲染基线全部通过。

## 六、下一步（按依赖顺序）

| 阶段 | 做什么 | 验收 |
|---|---|---|
| P0a | ~~pipeline cache + shader 预编译~~ → 启动可观测性 | 已完成：实测 renderer 14.7ms / ready 25.6ms 双达标；原优化因 Metal 后端无收益而撤销 |
| P0b | 胶囊格式 + CAS 哈希 + 血缘 DAG | 篡改一字节拒收；同基因跨游戏同哈希 |
| P1 | 瘦 runtime crate 集 + 能力协商 | binary ≤20MB，无 egui 符号 |
| P2 | 稳态准入（资源斜率采样） | 百万帧斜率≈0；泄漏游戏拒载 |
| P3 | 工位状态机 + 工具注入 | 每工位工具 ≤8；失败可单独重跑 |

## 七、验证清单（CI 守门）

1. 启动分段 trace（spawn → 首帧 present），真机 100 次取 p95。
2. 帧时 histogram，p99 ≤16.7ms；注入 2× 负载验证降级恢复。
3. `cargo-bloat` + `nm` 断言 player 包体与符号。
4. 长跑资源斜率：RSS/GPU/实体/事件/persist 五条曲线，斜率超阈值 fail。
5. 缓存命中率 >90%（含 shader 版本 + 顶点布局 + 输出格式 + 设备指纹）。
