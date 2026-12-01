# 考题 15：事件驱动技能系统（v0.9 综合）— 输出 event_ability.agx

## 考点：位掩码状态 + 事件驱动 + 定时器 + when 守卫——UE Ability System 的简化内核

UE 的 Gameplay Ability System 核心是：技能用位掩码标记就绪状态、事件触发、冷却计时器、
按条件分发效果。这题一次性用上 AGX v0.9 的全部新能力。

## 需求

用 AGX v0.9 实现一个事件驱动的技能系统：

- `_ready()` 搭场景：`player`（青色 cube）+ `enemy0`（红色 cube）
- **顶层声明事件**：`signal cast`
- **默认参数函数**：`func damage(base, bonus=1): return base ** 2 + bonus`
  （用 v0.9 的幂运算 `**` 和默认参数）
- `_update(dt)` 每帧：
  1. 类型注解风格变量：`var slot: int = 0`（下面第 5 步 match 前要按触发结果把它改成 `3 if fired else 0`，否则 `match slot: 3` 永远进不去，`dmg=11` 不可达）
  2. `persist flags = 0` 用位掩码记录 4 个技能槽就绪状态（bit0-3，1=就绪）。
     **flags 只声明一次 `persist`，不要同时写 `var flags: int = 0`**（同名会被后者覆盖，类型注解用 `slot` 展示即可）
     每帧 `flags |= 1`、`flags |= 2`、`flags |= 4`、`flags |= 8`（4 个槽全就绪）
  3. **技能触发**：当 `after(1.0)` 成立且未触发过时（用 `persist fired = 0` 做守卫，触发后置 1，保证 emit 只发生一次）：
     - `emit("cast", 3)` 触发施法事件，payload = 技能槽编号 3
     - 清除对应位：`flags &= ~8`（位取反 `~` + 位与）
  4. **冷却定时器**：`if pending("cast"): timer("cooldown", 0.5)`
  5. **when 守卫分发**：用 match 按能量守卫算伤害
     ```
     var energy = 8
     var dmg = 0
     match slot:
         3 when energy >= 5:
             dmg = damage(3, 2)
         3:
             dmg = damage(3)
         _:
             dmg = 0
     ```
  6. **数组方法**：`var scores = [3, 1, 4, 1]` + `var hi = scores.sorted().max()`（v0.9 链路）
  7. **查询**：`var hits = emit_count("cast")`、`var cooling = timer_done("cooldown")`
     （验收只看 20 帧里**曾有一帧 cooling 为真**；若冷却在第 12 帧以后才到期，回显的前 14 帧仍全是 0，别误以为没触发）
  8. **暴露 vars**：`flags`、`dmg`、`hits`、`hi`、`cooling`、`slot`

## 验收标准（评分器会检查）

1. 静态编译通过，实体 ≥ 2
2. 源码用了：signal / emit / 位运算 `|= & ~` / 幂 `**` / 默认参数 func / when 守卫 / 类型注解 / 数组 sorted（各 1 静态检查）
3. VM 跑 20 帧无错误
4. **事件触发**：trace.events 里出现 cast 事件（after 1 秒后），payload = 3
5. **位掩码生效**：flags 曾达到 15（4 位全 1），触发后清除 bit3 → flags 变 7
6. **when 守卫**：dmg 出现 `damage(3,2)` 的结果 = 11（3²+2），不是默认 10
7. **幂运算**：dmg=11 证明 `3 ** 2` 生效（不是 3*2=6）
8. **数组链路**：hi = 4（sorted 后 max）
9. **查询**：hits 最终 = 1（只触发一次）、cooling 曾为真
10. **事件进 trace**：trace.events 非空且带 event/payload 字段

## 提示与已知语言边界

- v0.9 signal 必须先声明：`signal cast` 写在顶层；未声明就 emit 会报错
- v0.9 `emit("cast", 3)` 写进 trace.events，同时设 `sig_cast = 3` 变量
- v0.9 位运算 `~x` 是一元取反，`flags &= ~8` 清 bit3；操作数截断为 i64
- v0.9 幂 `**` 右结合，`3 ** 2 = 9`
- v0.9 默认参数必须排末尾：`func damage(base, bonus=1)`；调用 `damage(3)` 用默认
- v0.9 when 守卫：`match slot: 3 when energy >= 5:` 模式命中后还要满足 guard
- v0.9 类型注解 `var x: int = 1` 被忽略（弱类型），只为 GDScript 风格源码能编译
- v0.9 数组 `.sorted()` 返回新数组不改原值；`.max()` 取最大值
- `after(sec)` 从脚本启动计时（time >= sec 为真）；`timer(name, sec)` 命名定时器
- `emit_count(name)` 累计次数、`pending(name)` 本帧是否触发、`timer_done(name)` 是否到期
- 不需要随机数；after/timer 驱动的确定性事件序列
