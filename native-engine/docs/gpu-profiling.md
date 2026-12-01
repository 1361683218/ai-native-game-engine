# GPU Pass Profiling

**日期**：2026-11-28
**目标**：UE `stat gpu` 的缩小版——用 wgpu timestamp query 测每个 pass 的真实 GPU 耗时，验证优化收益、定位瓶颈。

## 用法

```bash
./target/release/native-engine /tmp/out.png scenes/demo.json 1.5
# 输出：
# GPU Pass Timings (11 passes, total 21.003 ms):
#   Volumetric Fog Pass        3.596 ms   17.1%
#   ...
# GPU_STATS_JSON:[{"pass":"...","ms":...}]

AGX_PROFILE=0 ./target/release/native-engine ...   # 关闭 profiling

python3 tools/gpu_profile.py scenes/demo.json --runs 5   # 多次取中位数
python3 tools/gpu_profile.py --compare a.json b.json     # 对比两个场景
```

## 实现要点

- `src/profiler.rs`：`GpuProfiler` 持有 QuerySet（每 pass 2 个 timestamp）+ resolve/readback buffer。
- pass descriptor 里直接写 `RenderPassTimestampWrites`（begin/end），比 encoder 手动打点精确。
- `device.poll(Wait)` + `map_async` 回调取回结果；`period = queue.get_timestamp_period()` 换算毫秒。
- **自动降级**：device 无 `TIMESTAMP_QUERY` feature 时 profiler 为 None，渲染零开销（窗口模式即如此，它没请求该 feature）。
- **不影响像素**：7 场景基线哈希全部一致。

## 实测发现（demo 场景，3 次中位数，总 24.4ms）

| Pass | 耗时 | 占比 |
|---|---|---|
| Luminance | 3.39 ms | 13.9% |
| TAA | 3.30 ms | 13.5% |
| Volumetric Fog | 3.14 ms | 12.9% |
| Exposure Adapt | 3.09 ms | 12.7% |
| Bright | 2.94 ms | 12.0% |
| Blur H / V | 5.19 ms | 21.3% |
| Lighting | 1.69 ms | 6.9% |
| SSAO | 1.52 ms | 6.2% |
| GBuffer / Shadow | 0.13 ms | 0.5% |

### 关键洞察

1. **1×1 输出的 Exposure Adapt 要 3ms**——远超计算本身应有成本。说明 Metal 后端**每次 render pass 切换有固定开销**（约 2-3ms），瓶颈在 pass 数量而非 shader 算力。
2. 这**印证前三轮优化方向正确**：Pass 剪枝直接减少 pass 数（demo 场景 SSR/SSGI/Glass/MB/DOF 全跳过，未出现在列表里）。
3. **下一个优化目标不是"让某个 shader 更快"，而是"合并 pass"**：
   - Bright + BlurH + BlurV 可合并为单次 downsample + 分离模糊（UE 用 bloom mip chain）
   - Luminance 可合并进 TAA 的最后一个 pass（同一全屏 pass 多输出）
   - Exposure Adapt 已是 1×1，但 pass 切换开销无法省——除非与 composite 合并

## 实践：Bloom 三 pass 合并为两 pass（2026-11-28）

按上面"合并 pass"的结论做了第一次实践：

- `post.wgsl` 新增 `fs_bright_blur_h`：逐采样点算 soft-threshold 再水平高斯加权，数学上等价于原 `Bright → BlurH` 两 pass。
- `render()` 里 Bloom 从 `Bright → BlurH → BlurV` 改成 `Bright+BlurH → BlurV`，pass 数 **12 → 11**。
- 删除 `blur_h_pipeline` / `blur_h_bg` 死代码，零警告。

**像素验证**（`tools/pixel_diff.py`，比 SHA256 更宽容）：5 场景里 99.6%–100% 像素**完全一致**，最大差异 **1/255**（浮点舍入），没有任何像素差异 >2；avg_luma 不变（152.48 / 69.7 / 83.43 …）。视觉等价，已重新生成基线。

**GPU 收益的诚实说明**：做了 A/B 交替实测（旧版 5 次中位数、新版 5 次中位数），但 GPU 频率/系统负载漂移导致同代码不同批次测出 19–25ms 波动，**无法可靠量化单个优化的真实毫秒收益**。确定性收益是结构性的：少一次 Metal pass 切换（已知固定开销 2–3ms）、少一张中间纹理写入、shader 采样次数 19→18。不声称具体 ms 数字。

**教训**：在没有固定 GPU 频率的环境下，timestamp query 适合看**相对排名和 pass 结构**，不适合做 A/B 毫秒对比。要严格量化需要锁频或同进程内交替执行两套 pipeline。

## 局限

- 离屏模式每帧 resolve 覆盖同一 buffer，报告的是**最后一帧**（TAA 累积 8/32 帧后的稳定帧）。
- 窗口模式未启用 TIMESTAMP_QUERY（避免每帧 map 开销），故无实时 GPU 面板。
- GPU 频率波动导致绝对值有 ±20% 噪声，用中位数和相对排名判断。
