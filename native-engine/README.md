# Native Engine — 从零用 Rust 写的 3D 引擎底座

**不是游戏。不是 Bevy/UE 的封装。是逐行自己写的渲染管线。**

Rust + wgpu（离屏渲染，无窗口依赖）。所有渲染代码自主可控，AI 能读、能改、能迭代。

---

## 为什么要从零

- UE5.6 源码在本机（189 Runtime 模块），但 Lumen 单文件依赖 17 个 UE 内部模块，无法剥离移植
- Bevy 是黑盒底座，AI 不理解它的管线思想就没法改
- 从零写，每一行都是我们自己的，AI 完全掌控

**管线结构参考 UE5.6 源码（`engine-study/UE56_SOURCE_READING.md`），但不提取代码。**

---

## 当前实现（原型 0.2 — 多 pass 管线）

| 模块 | 文件 | 说明 |
|---|---|---|
| 数学库 | `src/math.rs` | 从零实现 Vec3/Mat4（含 inverse/orthographic），不依赖 glam |
| 程序化几何 | `src/geometry.rs` | 立方体/平面/球，无外部模型 |
| **场景数据模型** | `src/scene.rs` | **AI 写 JSON 就能搭场景，不改 Rust 代码** |
| 阴影 Pass | `src/shaders/shadow.wgsl` | 光源视角深度图，PCF 3x3 采样 |
| 天空 Pass | `src/shaders/sky.wgsl` | 全屏三角形程序化天空 + 太阳盘 |
| PBR Pass | `src/shaders/pbr.wgsl` | Cook-Torrance + 阴影 + 高度雾 + 自发光 → 线性 HDR |
| 后处理 Pass | `src/shaders/post.wgsl` | 亮度提取 → 分离式高斯模糊 → bloom 合成 → ACES |
| 渲染器 | `src/main.rs` | 6 pass 编排、动态 uniform offset、HDR/LDR 目标、readback |

**多 pass 链**（对齐 UE5.6 `DeferredShadingRenderer.cpp` + `PostProcessing.cpp:440`）：
```
ShadowDepths → SkyAtmosphere → BasePass(HDR) → Bright → BlurH → BlurV → Tonemap
```

**着色器公式（源码实证）**：
- Filament `surface_brdf.fs`：D_GGX / V_SmithGGXCorrelated / F_Schlick
- Filament `ToneMapper.cpp`：ACES RRT+ODT 拟合 `a=2.785085, b=0.107772, c=2.936045, d=0.887122, e=0.806889`
- UE `ExponentialHeightFog`：基于距离+高度的指数雾
- UE `SkyAtmosphere`：天顶→地平线渐变 + Mie 太阳光晕近似

---

## 迭代路线（按 UE 源码提炼的 pass 顺序）

- [x] Base Pass（PBR 直接光照 + 半球环境光）
- [x] 深度测试
- [x] 阴影贴图（UE `RenderShadowDepthMaps`，PCF 3x3）
- [x] 天空大气（UE `RenderSkyAtmosphere` 简化版）
- [x] 高度雾（UE `ExponentialHeightFog` 简化版）
- [x] 后处理链：Bloom + ACES tone mapping（按 UE `EPass` 枚举顺序）
- [x] 数据驱动场景（JSON → 实体，AI 写 JSON 搭场景）
- [x] 打包 dmg（验证过）
- [ ] FrameGraph（依赖驱动的 pass 编排，UE `FRDGBuilder`）
- [ ] SSAO / SSR
- [ ] TAA / Eye Adaptation
- [ ] Nanite 式虚拟几何体（可见性→光栅化→着色三阶段）
- [ ] Lumen 式 GI（Screen Probe 思想，不抄代码）
- [ ] 原生窗口（macOS AppKit）+ 交互
- [ ] MCP 工具层（AI 通过工具调引擎）

---

## 运行

```bash
# 数据驱动渲染：输出 PNG + 场景 JSON + 时间参数
cargo run --release -- output/render.png scenes/demo.json 1.5
bash tools/package_mac.sh                      # 打包成 .app + .dmg
python3 -m unittest discover -s tests          # 5 项管线回归测试
```

**场景 JSON 格式**（AI 通过写这个文件搭场景）：
```json
{
  "camera": {"distance": 14, "height": 7, "target_y": 2, "fov": 50, "orbit_speed": 0},
  "light":  {"direction": [0.5, 0.85, 0.3], "intensity": 4.2, "sun_disc": 1.8},
  "fog":    {"color": [0.68, 0.77, 0.84], "density": 0.018},
  "post":   {"bloom_threshold": 0.7, "bloom_intensity": 1.4, "exposure": 1.0},
  "entities": [
    {"id": "orb", "shape": "sphere", "radius": 0.9,
     "position": [0, 1.6, 1.5], "color": [0.85, 0.88, 0.92],
     "metallic": 1.0, "roughness": 0.12, "spin": 0.3}
  ]
}
```
`shape` 支持 `plane`/`cube`/`sphere`；`emissive > 0` 的实体会触发 bloom。

**已验证**：
- 从零 wgpu 多 pass 管线编译通过（Rust 1.100 + wgpu 30）
- 输出 1280x720 PNG：7 实体场景，阴影/天空/雾/PBR/bloom 全部生效
- 截图自测抓到并修复的 bug：光照方向反了、相机太低、地面绕序反了、uniform stride 重叠（256→512）、shadow view_proj 错位
- **dmg 打包成功**：`dist/NativeEngine.dmg`（3.4MB），ad-hoc 签名
- 回归测试 5/5 通过

当前是离屏渲染（输出 PNG），用于验证渲染正确性。下一步接 macOS 原生窗口做交互。

## 诚实状态

原型 0.2 是**渲染管线骨架到位、内容仍是灰模**：
- ✅ 管线层：6 pass 全链路（阴影→天空→PBR→bloom→tonemap），HDR 中间目标，数据驱动场景
- ❌ 内容层：只有基本几何体，无真实 3D 模型、无纹理、无草地/水面、无角色动画
- ❌ 高级特性：Nanite/Lumen/SSAO/SSR/TAA/体积雾都还没实现

**离 Fable 5.2 或 UE 的质感还差得远**——差距不在管线骨架，在资产精细度和高级渲染特性。
这是接下来逐层要补的，不假装达标。

## 设计原则

1. **从零实现**：不依赖引擎框架，代码全自主
2. **源码提炼**：公式和管线结构来自 UE/Filament 源码，但代码自己写
3. **可验证**：每个渲染特性加进来都能截图对照 QUALITY_SPEC
4. **AI 可迭代**：结构化模块，AI 能定位、修改、验证
