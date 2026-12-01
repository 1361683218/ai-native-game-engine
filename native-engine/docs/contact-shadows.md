# Contact Shadows（UE5 屏幕空间接触阴影）

**日期**：2026-11-28
**目标**：补足 shadow map 在物体接触处缺失的近距离柔和阴影——UE5 标志性特性之一。

## 实现

对标 UE `ScreenSpaceShadows.usf` 的**随机抖动（Stochastic Jittering）版**核心算法，合进 lighting shader（**零额外 pass**）：

1. 从 shading point 沿光方向在世界空间步进（ray length 典型 0.1–0.5m，UE 同样是短距离）
2. 每步用 `view_proj` 把射线点投回屏幕，采样场景 depth
3. 用 `reconstruct_world` 从 depth 重建场景点，比较沿光方向的投影距离 `diff`
4. 命中条件：`0.4 * tol < diff < tol`（UE 的 `CompareTolerance` 思路——depth buffer 没有厚度信息，需要一个假定厚度窗口）
5. 抖动起点 + TAA 平滑；与 shadow map 取更暗者合成（`visibility = shadow_vis * contact_vis`）

**关键参数**（Scene JSON）：
```json
{
  "post": {
    "contact_shadow_enabled": true,
    "contact_shadow_length": 0.5,
    "contact_shadow_steps": 16,
    "contact_shadow_strength": 0.7
  }
}
```
默认 `false`——存量场景零影响（8 个基线场景哈希不变）。

## 与 UE 的差异（有意的简化）

- UE 5.4 已换用 Bend Studio 的深度方差优化算法（wavefront 沿光线方向共享采样，LDS 加速）；我们用的是老版随机抖动算法，无 compute shader 优化。
- UE 的抖动靠 frame index 逐帧变化 + TAA 平滑；我们用像素坐标 hash（静态），TAA 平滑效果有限。
- **零额外 pass**（合进 lighting）vs UE 的独立 compute pass——牺牲了一些灵活性换性能。

## 已知局限

- **掠射角/屏幕边缘伪影**：在 demo 场景的大平面远端边缘，ray march 会产生一条横向锯齿带。这是屏幕空间接触阴影的固有问题（UE 文档也提到 "prone to artifacts at screen edges"）。缓解手段：
  - 下界 `diff > 0.4*tol` 排除贴面浮点抖动
  - `NoL < 0.15` 跳过掠射角像素
  - `cam_dist > 30` / `depth >= 0.999` 跳过远景（depth 精度不足）
  - 仍不能完全消除——演示场景 `scenes/contact_shadow_demo.json` 选用室内场景，无此问题
- **不能替代 shadow map**：depth buffer 没有厚度信息，空洞物体可能投实心阴影、大物体可能投镂空阴影（UE 同样）。它和 shadow map 是厘米级 vs 米级的互补关系。

## 验证

- 室内演示场景：97.3% 像素完全一致，1.2% 像素差异 >2（接触处变暗），max Δ=32——球体/圆柱底部阴影明显增强，无伪影
- 默认关闭：8 场景基线哈希不变
- 全量回归：Python 133、Rust 50、题库 5/5、文档 2/2、零警告
