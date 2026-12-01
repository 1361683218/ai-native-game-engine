# 考题 17：视觉构图（v1.2/v1.3 自由相机 + 画面评分）— 输出 visual_composition.agx

## 考点：写的不是逻辑，是"能看见的画面"——评分器这次看的是渲染出来的 PNG

前面 16 题评分器只读 trace。这道题不同：**评分器会真的把你写的 `.agx` 跑 VM、
渲染成一张图，然后分析这张图的像素统计来打分**。逻辑对了但画面不对，照样扣分。

## 需求

用 AGX 写一个**暖色调主体特写**场景：

- `scene "visual-composition"`，`quality draft`；暖色氛围用 `mood sunset`（v1.8 起真生效）或自己写 `sky.procedural=true` + `sky.time_of_day=18.5`——**画面统计客观判暖色，不限定手段**
- `_ready()` 里：
  1. 用 `add_entity()` 放一个**暖色主体**（红/橙/琥珀，color 的 R 分量明显大于 B）
     形状用 cube，尺寸放大到醒目（scale 4 左右）
  2. 用 `frame_subject("主体id")` 让相机对准它，使主体**占据画面中心**
- `_update(dt)` 里：
  1. `persist t = 0`，每帧 `t += dt`
  2. `post.exposure = 1.1 + 0.25 * sin(t)`（曝光脉动，VM 逐帧驱动画面）
  3. `camera.yaw = 6 * t`（相机缓慢环绕）

## 验收标准（评分器会检查）

**画面部分（真的渲染 PNG 后分析）**：
1. 渲染成功，画面非黑屏
2. **主体显著**：画面中心区域与四角的亮度差足够大（主体确实在中心且醒目）。**若主体填满画面、四角也是主体，对比天然低——评分器还有"暖色占比 ≥ 0.8"的等价通过分支**，特写构图走暖色即可，不必强求亮度差
3. **色彩丰富**：不是纯色屏或雾蒙蒙一片（量化颜色数足够多）
4. **暖色存在**：画面里有明显的暖色区域（红色分量显著高于蓝色的像素占一定比例）

**逻辑部分**：
5. 静态编译通过（**不限定实现手段**：`mood sunset` 或 `sky.procedural=true` + `sky.time_of_day=18.5` 都行，画面统计会客观判暖色）
6. 有 add_entity + frame_subject（主体被正确取景）
7. `persist t` 跨帧递增（trace 里 t 有变化）
8. `post.exposure` 与 `camera.yaw` 都由 VM 逐帧写（不是写死的常量）
9. VM 空闲 30 帧无错误

## 提示

- 画面评分用的是引擎输出的 `STATS_JSON`（avg_luma / color_bins / grid_luma 3×3 /
  dominant 色彩）——跟 `tools/render_exam.py` 出的证据同源。
- **注意**：引擎有自动曝光，`post.exposure` 写极小值不一定让画面变黑——
  所以别用"调暗曝光"来出题设陷阱，评分看的是结构（中心对比、色彩数、暖色占比），不是平均亮度。
- 想自测画面：`python3 tools/render_exam.py <你的答案> --frames 5 --dt 0.1 --name 自定义名`
  然后看 `output/exam/自定义名.png`。
