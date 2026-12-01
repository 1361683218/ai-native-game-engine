# 平台适配：谁做什么

**日期**：2026-11-29
**问题**：不同平台 GPU 不同、驱动不同，UE 用统一 API 是引擎的功劳——我们也要做适配吗？

## 分工

| 层 | UE | 当前引擎 | 谁负责 |
|---|---|---|---|
| 渲染管线 / 材质 | 自研 | 自研 | 我们 |
| API 抽象层 | RHI（自研） | **wgpu（现成库）** | 已解决 |
| Shader 跨平台 | HLSL→各后端 | **WGSL 自动转译** | 已解决 |
| 底层 API | D3D12/Vulkan/Metal | D3D12/Vulkan/Metal | wgpu |
| 驱动 → 硬件 | 各厂商驱动 | 各厂商驱动 | 厂商 |

**核心认知**：你抓的脉络对，但"统一 API"这层我们不用自己做——wgpu 就是我们的 RHI。UE 花几千人年写 RHI，我们直接用现成的跨平台抽象库。这不是偷懒，是站在巨人肩上。

**真正的缺口在上层策略**：以前引擎对平台差异"假装不存在"——`DeviceDescriptor::default()` 什么 feature 都不请求，全代码只在 timestamp query 做一处检测。同一场景在 M 系列 Mac、Windows 独显、集显上可能行为不一致甚至崩。

## 本轮实现

`src/capabilities.rs` —— GPU 能力探测与适配策略：

- 读 adapter 的 backend / device name / device_type / features / limits
- 判定 quality tier（low / medium / high）：
  - low：CPU 设备 / GL / WebGL / 纹理上限 <4096
  - medium：存储 buffer 上限不足 / 集成显卡标识
  - high：其余
- 特性开关按实际能力裁剪：
  - `timestamp`：无 `TIMESTAMP_QUERY` feature 时关闭 profiling（不崩）
  - `gpu_driven`：low 档自动关闭，回退 CPU 路径
  - `texture_array_layers = min(16, limits.max_texture_array_layers)`
  - `gpu_texture_size`：纹理上限 ≥2048 用 1024，否则 256
- `device_features()` 只请求 adapter 实际支持的 feature——避免跨平台创建 device 失败

**实测（当前机器）**：
```
backend=metal, device=Apple M4 Pro, device_type=IntegratedGpu, tier=medium
max_texture_dimension=16384, max_storage_buffer_binding=4GB, max_bind_groups=8
timestamp=true, indirect=true, float32_filterable=true
texture_array_layers=16, gpu_driven=true, gpu_texture_size=1024
```

M 系列虽标 IntegratedGpu，但 16k 纹理上限完全吃得下 1k——所以 texture size 用**实际 limits** 判断而非 device_type，避免误降级。

## MCP 工具

`gpu_capabilities`：`tools/mcp_server.py` 调 native-engine 跑一次极简渲染，解析 `GPU_CAPS_JSON` 返回。AI 可据此判断"这台机器能跑什么档位"。结果缓存，不重复探测。

## 仍需注意

- **feature 请求要克制**：只请求真正会用的 feature，每多请求一个就多一个平台不支持的风险
- **limits 是硬约束**：buffer size、texture dimension、bind groups 都要按 limits 裁剪，不能假设
- **档位是启发式**：当前 tier 判定较粗，后续可细化（如按显存大小、compute 单元数）
- **未做**：运行时动态降级（帧率掉了自动关 pass）——需要帧时间统计 + 迟滞逻辑

## 验证

- 当前平台能力报告正确（Metal/M4 Pro/medium）
- GPU-driven / texture array 按 caps 裁剪，渲染结果不变
- MCP `gpu_capabilities` 工具可查询
- 全量回归：Python 133、Rust 50、MCP 工具 52、题库 5/5、文档 2/2、零警告、13 场景基线不变
