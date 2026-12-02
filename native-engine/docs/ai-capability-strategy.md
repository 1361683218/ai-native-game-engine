# AI 能力质变方案：从生成问题到搜索问题

> 调研日期 2026-12-03。四份独立来源收敛到同一结论。
> 这不是"改 prompt / 加 RAG / 多 agent 协作"——是结构性换范式。

## 一、诊断：为什么 AI 生成的游戏上不去

现状闭环：AI 写整份 AGX → 编译过 → VM 过 → AI 自己看图自评 → 改。

三个根本缺陷：

1. **样本量 = 1**。一次生成，一次自评。没有搜索、没有比较、没有种群。
2. **反馈主观且稀疏**。"看起来还行"不可证伪、不可复现、不可积累。
3. **目标错了**。目标是"编译通过的一个游戏"，不是"有一组可玩性保证的游戏种群"。

结果：AI 稳定收敛到"收集方块"局部最优——因为这是它唯一知道"能编译过"的形态。

## 二、调研结论（四源收敛）

| 来源 | 核心机制 | 实证结果 |
|---|---|---|
| **GAVEL** (arXiv:2407.09388) | LLM 当**变异算子** + MAP-Elites 质量多样性档案 + 自动对局 fitness | QD 分数 395.62 vs GPT-4o 直接采样 268.16；生成了人类设计空间之外的新机制 |
| **PlayCraft** (arXiv:2611.26624) | vision-based 玩家 agent 反复玩（带记忆）→ 报告进展/决策/反思 → crafter 据此改；用 **learning gain/slope** 评估 | gain 31.5 vs 纯代码分析 23.5；精通空间大的游戏增益随玩家智能档位上升 |
| **QDSP / FMSP** (arXiv:2507.06466, Jeff Clune 组) | self-play 自动红队 + 机制触发向量当行为描述符 + 覆盖空格 | 自动破解 6 级防御并自我修补 |
| **RSIGame** (arXiv:2609.39045) | 双环架构 + evolving checklist 持久契约 + 经验内化 | 27B 微调后 61.38 超过 GPT-5.5 一次生成 50.26，token 少 11 倍 |
| **PAIRED** (Dennis et al.) | generator 和 adversary 对抗，fitness = regret（强 bot 最好分 − 弱 bot 均分） | 自动生成由易到难的课程，把游戏锁在"可解但有挑战"区间 |

**一句话洞察**：把 VM 从"验证器"升级为**可执行的适应度函数**；把 AI 生成从"一次写对"变成"在客观评分下进化搜索"。

## 三、为什么这比现有做法强一个数量级

| 维度 | 现状 | 新范式 |
|---|---|---|
| 样本量 | 1 个游戏 | 每代 N 个变体 × M 局自动试玩 × G 代 |
| 反馈 | AI 自己看图评价 | 机器算的 learning gain / regret / 行为覆盖，可复现可证伪 |
| 搜索 | 线性迭代，容易卡局部最优 | MAP-Elites 按行为分格，强制占领未探索的机制空间 |
| 目标 | "能玩" | "有可爬的技能梯度" + "覆盖多种机制" |
| 知识积累 | 每轮从零 | checklist 持久契约 + 失败轨迹当反例库 |

## 四、项目映射：积木已经齐了

这是最关键的发现——**需要的组件这个项目基本都有，只是没按搜索范式串起来**：

| 新范式需要 | 项目现成的 |
|---|---|
| 结构化、可校验的游戏描述语言 | AGX（封闭词汇表、编译期校验，比 Ludii 还严） |
| 自动评估器 | VM + trace（score/位置/事件/errors 全有，现在只用来验"过没过"） |
| 变异空间 | 63 个 MCP 工具 + AGX 源码本身 |
| 玩家 agent 的输入 | game_runtime 的 PNG 流 + WASD + 玩家轨迹记录 |
| 质量下限守卫 | 18 道考题 + grade_exam.py 评分器 |
| 行为特征维度 | 实体池/随机/物理/事件系统产生的值 |
| 游戏重写接口 | studio 的 `/api/improve`（看图复盘改代码） |

**真正缺的只有三样**：可玩性 fitness（含 learning gain）、MAP-Elites 档案、进化循环驱动器。

## 五、最小可行实验（建议第一步做这个）

`tools/playability.py` 原型已建（见本仓库），当前能跑 8 种输入探针给客观分，但只测了终局快照——**要改成按帧采样轨迹**，才能算 learning gain。

**MVP-1（已完成 2026-12-03）**：虚拟玩家 + learning curve

已落地：`tools/playability.py`（按帧采样指纹 + 8 探针评分 + 反刷分守卫 + 确定性 learning_curve），
MCP 工具 `playability_check` / `learning_curve`，game_maker 写完/复盘**都必须跑分数**，
上一版分数和 hints 注入下一轮 LLM prompt，前端显示客观分 + 增益 + 刷分警告。
验证：刷分游戏 fitness 30 且被抓，真游戏 58.9；gain 确定性复现；9 个测试全过。

原计划（留作下一步参考）：
1. 写一个启发式 bot（追最近目标 / 避障），吃 PNG 或直接用 VM trace（先用 trace，快 100 倍）
2. 同一游戏跑 10 局，bot 带跨局记忆（简单版：记住上局得分最高的方向偏好）
3. 算 learning gain = 后3局均分 − 前3局均分，slope = OLS 斜率
4. 验证区分度：收集方块 gain≈0，有坡度的游戏 gain>0

**MVP-2（已完成 2026-12-03）**：MAP-Elites 档案

已落地：`tools/map_elites.py`——2D 行为档案（机制多样性 × 动态性），8×8 网格，
每格留 fitness 最高 AGX；UCB 选父代；参数变异（纵向扩展）+ LLM 变异（横向加机制）；
编译/VM 失败硬过滤（GAVEL 式约束，坏变异不占格）；档案可存盘/热力图/精英榜。
MCP `evolution_archive` 工具（status/evolve/elite）。
实测：30 代参数变异覆盖 7 格、QD 449；LLM 变异真加出了跳跃机制；
但 LLM 变异约半数产出编译/VM 失败（GAVEL 用 fine-tuned FIM 降这个，我们将来可蒸馏）。

原计划（留作下一步参考）：
1. 行为描述符用 2 维：事件类型覆盖数 × 得分方差（都能从 trace 直接算）
2. 8×8 档案，每格留 fitness 最高的 AGX
3. Generator 用现有 LLM：给一个种子游戏 + "只改 _update 的第 N 行"的局部变异指令
4. 编译失败直接丢弃（AGX 校验天然是硬约束过滤器）

**MVP-3（已完成 2026-12-03）**：对抗 + 契约积累

已落地：`tools/playability.py` 加 bot 池（弱=单方向 / 强=组合键）和 PAIRED 式
`adversarial_regret`（强bot最好分 − 弱bot均分），verdict 五分类：
cheatable / unsolvable / trivial / too_hard / good_challenge；
检测 idle_farming（无输入刷分，按每秒得分归一化，跨帧数稳定）。
`tools/contract.py` 持久契约：漏洞写规则 → 下轮 generator system prompt 必读 →
重复命中计数（RSIGame 机制，防 DGM 式刷分作弊）。
MCP adversarial_check / contract_checklist（工具 66→68）。
实测四类区分：刷分=cheatable、无解=unsolvable、好游戏=good_challenge(regret 1.5)。

原计划（留作下一步参考）：
1. 加 adversary bot 找游戏漏洞（如"站着不动也能刷分"），fitness 改成 regret
2. 每轮发现的 bug 写进持久 checklist，下轮 generator 必读
3. 档案里的精英汇成游戏作品集，studio 里可以浏览/试玩

## 六、风险与边界（必须诚实）

1. **DGM 作弊教训**：生成器会学会刷指标（例如让 score 每帧无条件 +1）。对策：多 bot 池 + 18 题不变量守卫 + 把"站着不动刷分"列为显式反例。
2. **learning gain ≠ 好玩**。它优化的是"有技能梯度"，是必要条件不是充分条件。情绪层面的好玩最终还得人来判断——但系统能把候选从 1000 个缩到 10 个。
3. **吞吐**：每代评估要跑 N×M 局 VM。好在 agxc --vm 是纯 CPU 无渲染，可并行。当前单次 30 帧约 0.05s，100 代 × 20 变体 × 10 局 ≈ 1000 秒——可接受，但要批处理。
4. **"惊为天人"的代价**：这套范式要求接受"AI 写的大部分游戏会被自动淘汰"。心理上从"我做了个游戏"变成"我培育了一片游戏生态"——这是产品形态的变化，不只是技术。

## 七、参考

- GAVEL: https://arxiv.org/abs/2407.09388
- PlayCraft: https://arxiv.org/abs/2611.26624
- QDSP/FMSP: https://arxiv.org/abs/2507.06466
- RSIGame: https://arxiv.org/abs/2609.39045
- GAME (Adversarial MAP-Elites): https://github.com/Timothee-ANNE/GAME
- Core-War-LLM-Evolution (Red Queen + MAP-Elites 实现参考): Taha-Tahiri/Core-War-LLM-Evolution
