# 考题 16：健壮数据解析（v1.0 类型系统 + 错误恢复）— 输出 robust_parser.agx

## 考点：类型注解守正确性 + try/except 容错——真实数据流处理的简化内核

游戏里读配置表、存档、网络包时，数据可能损坏。强类型 + 错误恢复是标准防御手段：
用类型注解保证"好数据必须长这样"，用 try/except 跳过坏数据而不是整帧崩溃。

## 需求

用 AGX v1.0 实现一个健壮的解析器：

- `scene "robust-parser"` + `_ready()` 加一个 `player`（cube）
- `_update(dt)` 每帧：
  1. `persist processed = 0`（已处理记录数）、`persist skipped = 0`（跳过数）
  2. `var records = [10, "bad", 30, "oops", 50]`（混合数据：3 个 int + 2 个字符串）
  3. `for raw in records:` 遍历每条记录：
     - `try:` 块内：`var clean: int = raw`（类型注解校验——字符串会触发类型错误）
       成功则 `processed += 1`
     - `except as e:`：跳过这条，`skipped += 1`，把 `e`（错误信息）存到 `last_error`
  4. 暴露 vars：`processed`、`skipped`、`last_error`、`recovered`
     （`recovered` = `errmsg` 的值，证明错误恢复后可读）

## 验收标准（评分器会检查）

1. 静态编译通过，实体 ≥ 1
2. 源码用了：类型注解 `: int` / try / except as / persist（静态检查）
3. VM 跑 3 帧无错误（try 捕获了所有内部错误，没有未捕获错误终止）
4. **好数据被处理**：processed 每帧增量 3（3 个 int 通过类型校验），3 帧后终值 9
5. **坏数据被跳过**：skipped 每帧增量 2（2 个字符串触发类型错误被捕获），3 帧后终值 6
6. **错误进 trace**：每帧 trace.errors 增量 2 条（对应 2 个坏记录），带 msg/line/frame
7. **错误信息可读**：last_error 含 "Int" 和 "字符串"；recovered（errmsg）非空
8. **不回滚**：每帧 processed 增量是 3 而非 0。含义是把 `processed += 1` 放在 `var clean: int = raw` **通过之后**——成功记录计数、坏记录跳过；try 不回滚指的是已完成的赋值不会被撤销，不是让坏记录也 +1

## 提示与已知语言边界

- v1.0 类型注解 `var clean: int = raw` 会校验 raw 的实际类型：
  int 值通过，字符串值触发错误（错误信息含"声明为 Int，但赋值类型是 字符串"）
- v1.0 `try:` 后必须跟 `except:` 或 `except as e:`，否则编译报错
- v1.0 捕获后自动设 `errmsg`（错误文本）和 `errline`（行号）；`except as e` 把文本绑定到 e
- v1.0 错误写进 trace.errors 数组（每帧累积快照），评分器可读
- v1.0 try 不回滚：出错前的副作用保留（这是这题考点 8）
- v1.0 未捕获的错误仍会终止整帧——所以每个可能出错的操作都要包在 try 里
- for-in 遍历 + break/continue 在 try 里正常工作（flow 不被 try 捕获）
- 不需要真实数据源；records 数组内置即可
