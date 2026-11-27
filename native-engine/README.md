# Native Engine — 从零用 Rust 写的 3D 引擎底座

**不是游戏。不是 Bevy/UE 的封装。是逐行自己写的渲染管线。**

Rust + wgpu + winit。所有渲染代码自主可控，AI 能读、能改、能迭代。

---

## 为什么要从零

- UE5.6 源码在本机（189 Runtime 模块），但 Lumen 单文件依赖 17 个 UE 内部模块，无法剥离移植
- Bevy 是黑盒底座，AI 不理解它的管线思想就没法改
- 从零写，每一行都是我们自己的，AI 完全掌控

**管线结构参考 UE5.6 源码（`engine-study/UE56_SOURCE_READING.md`），但不提取代码。**

---

## 当前实现（原型 0.1）

| 模块 | 文件 | 说明 |
|---|---|---|
| 数学库 | `src/math.rs` | 从零实现 Vec3/Mat4，不依赖 glam |
| 程序化几何 | `src/geometry.rs` | 立方体/平面/球，无外部模型 |
| PBR 着色器 | `src/shaders/pbr.wgsl` | Cook-Torrance BRDF，公式来自 Filament 源码 |
| 渲染器 | `src/main.rs` | wgpu 管线、MSAA、动态 uniform、旋转场景 |

**着色器里的公式（源码实证）**：
```wgsl
// Filament surface_brdf.fs 的 D_GGX / V_SmithGGXCorrelated / F_Schlick
// Filament ToneMapper.cpp 的 ACES RRT+ODT 拟合常量
a=2.785085, b=0.107772, c=2.936045, d=0.887122, e=0.806889
```

---

## 迭代路线（按 UE 源码提炼的 pass 顺序）

- [x] Base Pass（PBR 直接光照 + 半球环境光）
- [x] 深度测试 + 4x MSAA
- [x] ACES tone mapping + gamma
- [ ] Depth Prepass（UE `RenderPrePass`）
- [ ] 阴影贴图（UE `RenderShadowDepthMaps`）
- [ ] FrameGraph（依赖驱动的 pass 编排，UE `FRDGBuilder`）
- [ ] SSAO / SSR
- [ ] 体积雾 + 天空大气（UE `RenderSkyAtmosphere`）
- [ ] 后处理链（TAA / Bloom / Eye Adaptation，按 UE `EPass` 枚举顺序）
- [ ] Nanite 式虚拟几何体（可见性→光栅化→着色三阶段）
- [ ] Lumen 式 GI（Screen Probe 思想，不抄代码）
- [ ] AI 工具层（MCP，声明式场景）
- [ ] 打包 dmg/exe

---

## 运行

```bash
cargo run --release -- output/render.png 1.5   # 离屏渲染，输出 PNG
bash tools/package_mac.sh                      # 打包成 .app + .dmg
```

**已验证**：
- 从零 wgpu 渲染管线编译通过（Rust 1.100 + wgpu 30）
- 输出 1280x720 PNG：三个程序化物体，PBR 明暗正确，金属球有环境反射
- 截图自测抓到并修复 3 个 bug：光照方向反了、相机太低、地面三角形绕序反了（背面剔除）
- **dmg 打包成功**：`dist/NativeEngine.dmg`（3.4MB），ad-hoc 签名

当前是离屏渲染（输出 PNG），用于验证渲染正确性。下一步接 macOS 原生窗口做交互。

## 诚实状态

原型 0.1 是**灰模级**——PBR 正确，但离 Fable 5.2 质感差：无阴影/雾/天空/后处理层次。
这些是按 UE 源码 pass 顺序接下来要逐层补的。不假装达标。

## 设计原则

1. **从零实现**：不依赖引擎框架，代码全自主
2. **源码提炼**：公式和管线结构来自 UE/Filament 源码，但代码自己写
3. **可验证**：每个渲染特性加进来都能截图对照 QUALITY_SPEC
4. **AI 可迭代**：结构化模块，AI 能定位、修改、验证
