# fast-anything 对本项目适用性调研

**日期**：2026-11-28
**项目**：[EL4CTEO/fast-anything](https://github.com/EL4CTEO/fast-anything) v0.9.0（MIT，2,700+ star）
**问题**：能不能用它优化我们的引擎？

## 结论先行

**不适合直接优化我们的引擎，但方法论有价值。**

原因很硬：
1. 我们的引擎主体**已经是 Rust**（`src/*.rs`），fast-anything 是把 Python/JS/Ruby 等动态语言的热点函数移植成 Rust——对我们没有移植目标。
2. 实测引擎渲染 **user CPU 仅 0.06s / 总 0.45s**（`native-engine` 离屏渲染 10 帧），瓶颈在 GPU/驱动等待和系统调用，不在 CPU 函数。
3. 实测 Python 工具层的测试套件，**没有可移植热点**：最大函数 38.5% 是 `subprocess.run`（I/O 被拒），其余是 class method（工具不支持）。

## 工具实测

```bash
npm i -g @el4cteo/fast-anything
fast-anything doctor                # 环境 OK（Python/Node/Java/Go/clang 都有）
fast-anything scan --duration 25 -- python3 -m unittest discover -s tests
```

结果：
```
#  function                        total    self    calls  verdict
1  tools.grade_exam.grade_game       0.3%    0.0%        7  · too small to matter
2  tests.test_mcp.run_requests      38.5%    0.0%       35  ✗ does I/O: subprocess.run
3  …test_all_models_render          16.1%    0.0%        1  ✗ method（工具只支持 top-level 函数）
...
! your biggest function takes only 39% of the run: the rest is outside your functions
Nothing portable takes a real share of the run yet.
```

**解读**：Python 侧慢在 I/O（调子进程跑引擎二进制）和 GPU 测试，不是纯计算——没有可移植热点。

## 构造性实测：找到热点，但证明不值得移植

写一个压测脚本反复调用 `tools/camera_path.py:sample_path`（运镜采样，top-level 纯计算函数），scan 正确识别：

```
1  tools.camera_path.sample_path   ████████▉  98.9%  13.0%  400,600  ✓ port it
   ! calls _auto_tangent, _hermite, normalize_path, they get ported together with it
4  …camera_path.normalize_path     █████▋     62.4%  32.5%  400,601  ↳ ported inside sample_path
```

**它的关键洞察值得学**：只移植内层 `_hermite` 会被跨语言调用开销吃掉收益；连带外层 `sample_path` 一起移植，才是正确粒度。

但我**没有真的 port**，因为：
- 真实调用频率：MCP 渲染视频每帧一次，单次 `sample_path` 只要 **4.8µs**，不是瓶颈。
- 压测里的 40 万次是人造的，不代表真实负载。

## 方法论迁移：一次"反向教训"

scan 指出 `normalize_path` 在 `sample_path` 里被重复调用（占 62.4%）。我尝试加缓存优化：

```python
# 用 json.dumps 指纹缓存 normalize 结果
fingerprint = json.dumps(keys, sort_keys=True, default=str)
```

**实测反而变慢**：20k 次采样 0.097s → 0.124s（**0.8×，负优化**）——序列化开销大于归一化本身。

立刻回退，并在代码里留注释记录这个教训。这恰好印证 fast-anything 的原则：**"结果正确但单次调用变慢的移植，同样拒收"**。加速必须用真实基准证明，不能靠推测。

## 真正能借鉴的东西

| fast-anything 机制 | 我们怎么用 |
|---|---|
| `scan` 按"耗时 × 可移植度"排序 | 下次怀疑性能问题时，先 profile 再动手，不凭感觉优化 |
| 录制真实调用回放验证（含边界 NaN/±inf/空输入） | 我们已经有题库 + 幻觉注入 + 文档自检，思路一致：**规格来自真实行为，不是自信** |
| held-out 每 5 次调用不给 AI 看 | 可加到 AI 生成代码的评测里（防过拟合样例） |
| A/A 噪声控制 + 负优化拒收 | 任何优化必须有 before/after 基准，变慢就回退（这次已实践） |
| 外科手术式"只改 5%" + 可逆开关 | 我们已有 MCP 工具的 undo 快照（`patch_scene`），类似思路 |

## 若要真正优化引擎，方向在哪

实测数据指向的不是 CPU 函数移植：
- **GPU/后处理链**：SSAO/SSR/SSGI/TAA 多 pass 是主要耗时——优化应针对 shader 采样数、分辨率缩放、pass 合并。
- **启动/驱动**：sys 0.25s 说明系统调用/驱动初始化占比高——缓存 surface/pipeline、复用 device。
- **Python ↔ 引擎的 subprocess 开销**：MCP 每次调工具都起子进程——可考虑常驻服务或批量接口（这是 I/O 优化，不是 CPU 移植）。

## 产物与复现
- 安装：`npm i -g @el4cteo/fast-anything`
- 环境检查：`fast-anything doctor`
- 实测命令见上文；临时压测脚本和 `.fast/` 已清理，不留污染。
- 负优化尝试已回退，`tools/camera_path.py` 留有注释记录原因。
