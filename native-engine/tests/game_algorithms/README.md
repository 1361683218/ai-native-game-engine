# 游戏算法题库 —— .agx 语言能力压测资产

这套题库用**游戏史上真实的经典算法**压测 `.agx` 的表达边界。不是教程，是测试资产。

## 文件

| 文件 | 作用 |
|---|---|
| `ALGORITHM_BANK.md` | 题库主体：FPS/MOBA/RTS/SLG/优化 各类算法 + 分层判定 + 落地方式 |
| `REPORT.md` | 实测报告：L1/L2/L3 分布、通过率、语言边界结论 |
| `hallucination_tests.md` | 幻觉注入实测：写错属性/未绑定变量/未定义实体，验证编译器拦截 |
| `ENGINE_OPTIMIZATIONS.md` | 引擎里已有的计算机优化知识证据（含待补项） |
| `cases/*.agx` | L1/L2 题目的实际代码，全部经 `agxc` 编译验证 |

## 分层口径

- **L1**：用现有语法写出算法的静态布置/结构（for 摆网格、Vector3 算坐标）
- **L2**：编译期常量折叠算出确定几何/数值结果（弹道采样、视野格坐标）
- **L3**：需跨帧状态/动态数据结构（A* 开放集、四叉树查询）—— `.agx` 表达不了，明确说明落地方式

**关键口径：把算法"可视化"不等于"实现算法"**。射线检测摆个静态示意图仍判 L3。

## 复现

```bash
# 编译全部 L1/L2 case，应全部 ok=true
for f in tests/game_algorithms/cases/*.agx; do
  ./target/release/agxc "$f" -o /tmp/case.json || echo "FAIL: $f"
done

# 幻觉注入：应全部 ok=false + 退出码 1
for f in tests/game_algorithms/cases/hallucination/*.agx; do
  ./target/release/agxc "$f" && echo "BAD: 幻觉没被拦 $f"
done
```

## 维护原则

新加算法题时必须：① 严格按口径分层，不许为好看硬凑 L1/L2；② L1/L2 必须写实际代码并编译验证；③ 更新 REPORT 的统计。
