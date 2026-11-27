# 高质量引擎渲染技术拆解 · "他们是怎么渲染的"

来源：Godot 4 渲染文档、UE5 技术拆解、GAMES104 渲染管线课、HIMIL/宣传片技术解析、
Sponza 基准案例。这是从画面出色的引擎演示视频里反推的可执行技术清单。

---

## 一、一帧画面是怎么渲染出来的（管线总览）

```
场景剔除（遮挡剔除 / 可见距离 / LOD）
  → 阴影通道（级联阴影 CSM）
  → 深度预通道
  → 不透明物体（前向渲染 + 簇光照 / 延迟渲染 G-Buffer）
  → 天空大气（SkyAtmosphere LUT + 空气透视）
  → 全局光照（Lumen / SDFGI / VoxelGI）
  → 反射（SSR + 平面反射 + 天空 IBL）
  → 半透明物体
  → 屏幕空间效果（SSAO / SSIL / SSR / SSS）
  → 体积雾（3D 纹理 + 光线步进 + 时间重投影）
  → 景深
  → 色调映射 + 泛光 + 色彩分级
  → TAA / TSR / FSR 超分
  → 输出
```

质感差距 = 上面这些层缺了几层。我之前的 web 引擎只做了其中 5 层（雾/光照/ACES/bloom/vignette），
缺了 GI、SSR、SSAO、体积雾、超分——这就是"精细度不行"的原因。

---

## 二、关键效果：怎么做的 + 参数

### 1. 全局光照（GI）—— 摆脱"塑料感"的核心
- **UE5 Lumen**：完全动态，无需烘焙；场景光照变化实时响应。依赖 GPU 重。
- **Godot 4**：SDFGI（有符号距离场，适合大场景）/ VoxelGI（适合中小室内）/ 烘焙光照图（低端设备）。
- 参数经验（来自实际项目）：太阳 energy 10、indirect 0.5、bias 0.008、blur 4、shadow max distance 400。
- **注意**：雾会压暗画面，必须用曝光和 GI 回补。

### 2. 体积雾 + God Ray —— "氛围感"来源
- 原理：3D 纹理存雾密度/散射，从光源注入光照，相机光线步进累加。
- HG 相位函数控制光柱方向：g=0.6~0.8 模拟大气散射，太阳光柱自然。
- 性能：1/4 或 1/8 分辨率渲染 + 时间重投影降噪上采样。
- UE 参数：`r.VolumetricFog.GridPixelSize` 默认 8，精细镜头设 4 + TAA。
- Godot：DirectionalLight3D 的 Volumetric Fog Energy + Environment fog。

### 3. 间接光与阴影细节
- **SSAO/HBAO/GTAO**：接触处柔和阴影。GTAO 是数学上较完备的版本。
- **SSIL**：屏幕空间间接光，提亮暗部。
- **CSM 级联阴影**：远处分段低分辨率，省性能。
- 阴影过滤：PCF5/PCF13/VSM，越柔越贵；VSM 可能光渗。

### 4. 反射
- SSR（屏幕空间反射）用于光滑地面/水洼。
- 平面反射（镜面）+ 天空卷积 cubemap 作为 IBL。
- UE 用上一帧结果生成 SSR 纹理，叠加到直接光照上。

### 5. 色调与电影感
- ACES / Filmic tone mapping 防过曝。
- 冷暖分离：Adjustments color-correction 渐变，亮部偏暖、暗部偏冷。
  量化：`warm_cool_split` = 亮部20%的(R−B)均值 − 暗部20%的(R−B)均值 > 0。
- Bloom 阈值控制，避免全屏发白。
- 色彩分级：主色 ≤3，有明确倾向。

### 6. 几何细节（"模型太简单"的解法）
- **Nanite**（UE5）：虚拟化微多边形，数百万面直接导入，自动 LOD，只渲染可见细节。
  限制：顶点动画/变形支持有限。
- **Godot**：自动网格 LOD / HLOD / 遮挡剔除（Embree）。
- 资产流程：文字直接生成 3D 质量差 → **先出设定图再图转 3D**（Tripo/Meshy）质量大幅提升。
- 草的正确做法：不是几根线段，而是 InstancedMesh + 风动 shader + 密度/朝向变化 + LOD。

### 7. 抗锯齿/超分
- MSAA（边缘）/ FXAA（快）/ TAA（时序，需运动向量）/ TSR / FSR。
- 低分辨率渲染 + 高质量超分 = 性能与画质兼得。

---

## 三、基准场景案例（找到的可用范本）

### A. Godot Sponza（Calinou/godot-sponza）★ 推荐作为基准
- Godot 4.4+，MIT 协议，Crytek Sponza 资产公有领域
- F1 切 FPS、可漫游、速度调节、全屏
- 用途：性能测试 / 基准对比 / 学习复杂 3D 渲染
- 本机 Godot 4.7.2 可直接跑
- 场景特征：中世纪柱廊、彩色旗帜（测色彩渗透）、大量几何与材质

### B. ElectroBench（deadbeef7）
- OpenGL 2.1/3.3，C++ 单 exe，4 场景（110 UZI / 海洋体积云 / 泳池焦散 / 电线走廊）
- 自动播放、FPS+评分 HUD、可静态链接单 exe
- 3DMark 精神续作，适合测"引擎能不能出分"

### C. SoulCombatLab（UE5.8 C++）— 战斗手感范本
- GAS 技能系统、Montage+NotifyState 动画驱动命中、连击窗口、无敌帧、武器 Sweep
- 弹反同步重入用 Trace 代次校验、Montage 实例 ID 隔离旧回调
- 敌人 AI：Perception + Blackboard + BehaviorTree + EQS，Boss 六攻击评分
- 锁定：距离/视角/屏幕中心评分 + 滚轮切换
- 有打包成 exe 的完整脚本（Cook/Stage/Pak/Archive）

### D. Fragment（LordofBone）
- 3DMark 启发的 Python+OpenGL benchmark，6 种场景（粒子/反射/视差/BRDF）
- matplotlib 图表、FPS/CPU/GPU 监控 — 可作为评分 UI 参考

---

## 四、现状差距与下一步

当前 web-engine 只有：天空渐变、fbm 地形、水面 shader、风动草、雾、定向光+半球光、ACES+bloom+vignette。
**缺**：GI（SDFGI/VoxelGI）、SSR、SSAO、体积雾、TAA/FSR、真实模型资产、骨骼动画、音效。

结论：不要继续在 web 上堆效果。转而用 Godot 4.7 + GDScript 作为引擎底座，
先把 Sponza 基准跑起来测帧数与画质，再逐层补上 GI/SSR/体积雾/模型/战斗/音效。
每补一层都跑同一个基准场景对比，这就是引擎的"可测量迭代"。
