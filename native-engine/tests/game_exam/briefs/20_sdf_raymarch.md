# 考题 20：SDF 光线步进（Shadertoy / PBRT 经典）— 输出 sdf_raymarch.agx

## 考点：不建网格也能求交——距离场 + 自适应步长

来源：Shadertoy 社区标准 ray marching 模板 / PBRT 距离场章节（公开资料）。
前面 19 题的射线题（第 6 题）是**解析求交**（射线-球公式），这题换成**数值步进**：
- **SDF 定义**：点到表面的带符号距离，球 = `length(p-c)-r`，平面 = `p.y+h`
- **自适应步长**：每步前进当前 SDF 值——离表面远就大步跨，近就小步挪，不会穿透
- **法线 = 梯度**：中心差分求 SDF 的梯度，不用解析法线
- **软阴影**：从命中点向光源二次步进，途中最小距离越小越暗

## 需求

用 AGX 实现**一条固定射线**对 SDF 场景的步进。射线起点与方向都固定不变——
每帧重新从同一起点步进一次（`t` 只作为跨帧状态累加，**不要拿 t 去移动 ray_origin**，
否则射线离开球体，验收的 `hit=1` / `hit_dist≈1.5` 必挂）。
`_ready()` 搭场景：`ground`（plane）+ `viewer`（cube，射线起点可视化）+ `hit_marker`（sphere，命中点）。

`_update(dt)` 每帧（`dt=0.1`）：

1. **persist 状态**：`persist t = 0`（每帧 `t += dt`）、`persist ray_origin = Vector3(0, 1.5, 0)`、
   `persist ray_dir = Vector3(1, 0, 0)`（沿 +X 直行，固定方向）。
   `viewer.position = ray_origin`。

2. **场景 SDF 函数**（内联表达式，不能写 func）：两个物体的**并集**用 `min`：
   - 球 A：中心 `Vector3(2.5, 1.5, 0)`、半径 1.0 → `length(p - cA) - 1.0`
   - 球 B：中心 `Vector3(5.0, 1.5, 0)`、半径 0.8 → `length(p - cB) - 0.8`
   - 地面平面：`p.y`（y=0 平面）
   - `sdf(p) = min(min(sphereA(p), sphereB(p)), plane(p))`

3. **光线步进**：从 `ray_origin` 出发，最多 64 步：
   - `d = sdf(p)`；若 `d < 0.01` → 命中，`hit=1`，记 `hit_dist = 累计步长`、`steps_used = 步数`，跳出
   - 若累计距离 > 20 → 未命中，`hit=0`，跳出
   - 否则 `p = p + ray_dir * d`、`travel += d`、`steps += 1`
   - 用 `while` 循环 + `break`

4. **法线中心差分**（命中后）：`eps = 0.001`，
   `n = normalize(Vector3(sdf(p+ex)-sdf(p-ex), sdf(p+ey)-sdf(p-ey), sdf(p+ez)-sdf(p-ez)))`

5. **软阴影**（完整的确定性参数，别自己猜）：
   - 光方向 `ldir = normalize(Vector3(0.3, 1, 0))`
   - 从命中点 `p` 出发，**不做法线偏移**；`shadow_t` 初值 0.05，每步 +0.1，最多 16 步
   - 每步算 `ratio = clamp(sdf(sample) * (1 / shadow_t), 0, 1)`，`shadow` 取所有 ratio 的最小值
   - `sample = sample + ldir * 0.1`
   - 球面上 sdf≈0，第一步就给出很小比值——这是要验证的遮挡信号，不用追求连续渐变梯度

6. **写回实体**：`hit_marker.position = p`（命中点），未命中时放 `Vector3(0,-100,0)`。

7. **暴露 vars**（名字必须一致）：
   - `hit`（0/1）、`hit_dist`、`steps_used`
   - `nx/ny/nz`（法线三分量）
   - `shadow`
   - `sdf_at_start`（起点处的 SDF 值，用于验证 SDF 函数本身）

## 验收标准（评分器会检查）

1. 静态编译通过，实体 ≥ 3
2. 用了 persist 存 t / ray_origin / ray_dir
3. VM 跑 30 帧无错误（while 有步数上限，不能死循环）
4. **命中正确**：`hit` 全程 = 1（射线沿 +X 穿过两个球）
5. **距离合理**：`hit_dist` 首帧在 1.4~1.7 之间（球 A 表面在 x≈1.5 处）
6. **步长自适应生效**：`steps_used` 在 1~20 之间（完美 SDF 可以一步跨到表面；暴力固定 0.01 步长要 150 步）
7. **法线正确**：首帧 `nx < -0.8`（命中球 A 左侧，法线指向 -X），`ny/nz` 接近 0
8. **软阴影有效**：`shadow` 在 0..1 范围内且至少一帧 < 0.99
9. **SDF 函数正确**：`sdf_at_start` ≈ 1.5（起点 (0,1.5,0) 到球 A 表面距离 1.5）

## 提示与已知语言边界

- **向量除以标量不支持**：写 `d * (1/l)`，不要写 `d / l`。
- Vector3 构造参数只接受**数字表达式**，一元负号要写成 `0 - x`。
- `while cond:` 在 `_update` 里可用（1024 次保护），配合 `break` 提前退出。
- `min/max/abs/sqrt/length/normalize/distance/dot/clamp` 都是运行时函数。
- 数组/向量分量读取：v3.1 起 `pos[i].x` / `v.y` 已支持（原先会当实体索引报错），
  也可继续用 `v[0]/v[1]/v[2]`，两种写法都合法。
- **函数边界说清楚**：v0.5 起 `_update` 确实能调用"单条 return 表达式"的用户函数
  （`func damage(base): return base*2` 这类）。但本题的 SDF 是对 Vector3 参数做
  `min(length(...)-r, ...)` 的复合表达式——**可以**写成单表达式函数，两条路都行；
  为了少踩参数传递的坑，参考答案选择原地内联重复写。评分器不检查源码是否重复，
  只看行为，所以按你最顺手的方式写即可。
