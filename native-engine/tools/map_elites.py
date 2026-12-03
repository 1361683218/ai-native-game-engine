#!/usr/bin/env python3
"""MAP-Elites 游戏档案——把 AI 生成从"一个游戏"变成"一群游戏"。

调研依据：GAVEL (arXiv:2407.09388) 证明 LLM 变异 + MAP-Elites 在结构化游戏语言上
QD 分 395 vs GPT-4o 直接采样 268；QDSP 用行为档案杜绝收敛到单一策略。

核心机制：
- 行为描述符 (BD) 2 维，从 VM trace 提取：
    X = 机制多样性（事件种类 + 数值状态变量种类）
    Y = 动态性（score 方差 + 得分范围）
- 8×8 网格，每格只留 fitness 最高的 AGX 源码（fitness 来自 playability）
- 选父代用 UCB（少访问的格子优先），避免过早收敛到已探索生态位
- 变异：LLM 局部改写 或 确定性参数变异（测试用）

用法：
  python3 tools/map_elites.py seed_game.agx --generations 20
  或 from tools.map_elites import Archive, evolve
"""
from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import playability as fit  # noqa: E402


def behavior_descriptor(result: dict) -> tuple[float, float]:
    """从 VM trace 提取 2 维行为描述符（机制多样性 × 动态性）。"""
    if not result.get("ok"):
        return (0.0, 0.0)
    trace = result.get("trace", [])
    if not trace:
        return (0.0, 0.0)

    # X：机制多样性 = 事件种类 + 数值状态变量种类（排除内置）
    events: set[str] = set()
    vars_set: set[str] = set()
    for f in trace:
        for e in f.get("events", []):
            events.add(f"{e.get('event','')}:{e.get('sound','')}")
        for k, v in f.get("vars", {}).items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                vars_set.add(k)
    vars_set -= {"dt", "time", "frame"}
    mechanisms = len(events) + len(vars_set)

    # Y：动态性 = score 方差 + 得分跨度（归一化到 0..10）
    scores = [float(f.get("vars", {}).get("score", 0)) for f in trace]
    variance = statistics.pvariance(scores) if len(scores) > 1 else 0.0
    spread = max(scores) - min(scores) if scores else 0.0
    dynamics = variance + spread * 0.1

    return (float(mechanisms), float(dynamics))


class Archive:
    """MAP-Elites 档案：grid[x][y] = 该生态位最佳个体。"""

    def __init__(self, bins: int = 8, x_range: tuple[float, float] = (1, 8),
                 y_range: tuple[float, float] = (0, 2)):
        self.bins = bins
        self.x_range, self.y_range = x_range, y_range
        self.grid: dict[tuple[int, int], dict[str, Any]] = {}
        self.visits: dict[tuple[int, int], int] = {}
        self.total_attempts = 0

    def _bin(self, bd: tuple[float, float]) -> tuple[int, int]:
        def scale(v: float, rng: tuple[float, float]) -> int:
            lo, hi = rng
            n = int((v - lo) / max(0.001, hi - lo) * self.bins)
            return max(0, min(self.bins - 1, n))
        return scale(bd[0], self.x_range), scale(bd[1], self.y_range)

    def add(self, source: str, fitness: float, bd: tuple[float, float],
            meta: dict | None = None) -> tuple[bool, tuple[int, int]]:
        """加入个体；返回 (是否成为新精英, 格子坐标)。"""
        cell = self._bin(bd)
        self.visits[cell] = self.visits.get(cell, 0) + 1
        self.total_attempts += 1
        old = self.grid.get(cell)
        if old is None or fitness > old["fitness"]:
            self.grid[cell] = {"source": source, "fitness": fitness,
                               "bd": bd, "meta": meta or {}, "cell": cell}
            return True, cell
        return False, cell

    def select_parent(self, rng: random.Random) -> dict[str, Any]:
        """UCB 选父代：访问少的格子优先（鼓励探索新生态位）。"""
        if not self.grid:
            raise ValueError("档案为空")
        best, best_score = None, -1e9
        c = 2.0
        log_n = math.log(self.total_attempts + 1)
        for cell, ind in self.grid.items():
            visits = self.visits.get(cell, 1)
            ucb = ind["fitness"] + c * math.sqrt(log_n / visits)
            if ucb > best_score:
                best_score, best = ucb, ind
        return best

    def coverage(self) -> float:
        return len(self.grid) / (self.bins * self.bins)

    def qd_score(self) -> float:
        """QD score = 所有格子 fitness 之和（GAVEL 用的指标）。"""
        return sum(i["fitness"] for i in self.grid.values())

    def elites(self) -> list[dict[str, Any]]:
        return sorted(self.grid.values(), key=lambda x: -x["fitness"])

    def heatmap(self) -> str:
        """ASCII 热力图（行=动态性，列=机制多样性）。"""
        lines = []
        for y in reversed(range(self.bins)):
            row = ""
            for x in range(self.bins):
                ind = self.grid.get((x, y))
                if ind is None:
                    row += " . "
                else:
                    row += f"{int(ind['fitness']):2d} "
            lines.append(row)
        return "\n".join(lines)

    def save(self, path: Path) -> None:
        data = {"bins": self.bins, "x_range": self.x_range, "y_range": self.y_range,
                "grid": {f"{x},{y}": ind for (x, y), ind in self.grid.items()},
                "visits": {f"{x},{y}": v for (x, y), v in self.visits.items()},
                "coverage": self.coverage(), "qd_score": self.qd_score()}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "Archive":
        d = json.loads(path.read_text(encoding="utf-8"))
        a = cls(d["bins"], tuple(d["x_range"]), tuple(d["y_range"]))
        a.grid = {tuple(map(int, k.split(","))): v for k, v in d["grid"].items()}
        a.visits = {tuple(map(int, k.split(","))): v for k, v in d["visits"].items()}
        return a


def evaluate_game(source: str, frames: int = 90,
                  strict: bool = True) -> tuple[float, tuple[float, float]]:
    """评估一个游戏：返回 (fitness, BD)。

    strict=True 时先做编译校验（AGX 封闭语法——GAVEL 里 Ludii 校验器的角色），
    编译失败返回 None 让调用方丢弃，不让坏代码占档案格子。
    """
    import mcp_server as mcp
    compiled = mcp.handle_tool("compile_agx", {"source": source})
    if strict and not compiled.get("ok", True):
        return (-1.0, (0.0, 0.0))  # -1 = 过滤标记
    check = fit.evaluate(source=source, frames=frames)
    if not check.get("ok"):
        return (-1.0, (0.0, 0.0))
    r = fit._run(source, frames, "d")
    bd = behavior_descriptor(r)
    return (float(check["fitness"]), bd)


def numeric_mutate(source: str, rng: random.Random) -> str:
    """确定性参数变异：改源码里的数字（LLM 变异之外的基线/测试用）。"""
    import re
    nums = list(re.finditer(r"(?<![A-Za-z_])\d+\.?\d*", source))
    if not nums:
        return source
    m = rng.choice(nums)
    old = m.group()
    try:
        val = float(old)
        new_val = val * rng.choice([0.5, 0.8, 1.25, 2.0]) + rng.choice([-1, 0, 1])
        new = str(int(new_val)) if new_val == int(new_val) and "." not in old else f"{new_val:.1f}"
        return source[:m.start()] + new + source[m.end():]
    except ValueError:
        return source


def llm_mutate(source: str, directive: str, rng: random.Random | None = None) -> str:
    """LLM 局部变异——GAVEL 的核心：LLM 当变异算子，不是从头写游戏。

    directive 是机制指令（如"加一个跳跃机制"/"让敌人会追玩家"），
    逼迫 LLM 横向扩展机制空间（参数变异做不到这一点）。
    失败时返回原源码，让上层当作一次无效变异丢弃。
    """
    try:
        import llm
        if not llm.available():
            return source
        cfg = llm.config()
        prompt = f"""你是一个 AGX 游戏代码的变异算子。下面是现有游戏源码。

你的任务：只对这份代码做**局部改写**，加入这个新机制：{directive}

要求：
- 保留原有游戏的核心玩法（不要推倒重写）
- 只增改相关的几行，输出完整 AGX 源码
- 新机制必须真的能触发（用 input_* 或 overlap 或事件）
- func 顶格无缩进；scene 块只写 scene/quality
- 只输出 JSON: {{"source": "完整AGX源码"}}

【现有源码】
{source}"""
        if cfg.get("protocol") == "anthropic":
            raw = llm._call_anthropic(cfg, prompt)
        else:
            raw = llm._call_openai(cfg, prompt)
        parsed = llm._parse_json(raw)
        child = parsed.get("source", "")
        # 兼容 LLM 习惯的 plan 格式：从 compile_agx 的 args 里挖源码
        if not child:
            for step in parsed.get("plan", []):
                if step.get("tool") == "compile_agx":
                    child = step.get("args", {}).get("source", "")
                    break
        # 基本合法性：得有 update 且和原文不同
        if "func _update" in child and child != source:
            return child
    except Exception:  # noqa: BLE001
        pass
    return source


MECHANISM_DIRECTIVES = [
    "加一个跳跃机制（空格起跳+重力落地）",
    "加一个会追踪玩家的敌人",
    "加一个计时器：10秒后 game over 并计分",
    "加一个连击系统：连续吃目标加分翻倍",
    "加一个障碍物：碰到就扣分或重置",
    "加一个远程收集物：用射线/距离判断能否拿到",
    "让收集物会移动（左右巡逻）",
    "加一个技能：按空格短时加速",
]


def evolve(seed_source: str, generations: int = 20, bins: int = 8,
           mutate: Callable[[str, random.Random], str] | None = None,
           seed: int = 42, verbose: bool = False) -> Archive:
    """进化主循环：种子 → 评估入档 → 反复选父代/变异/评估/入档。"""
    rng = random.Random(seed)
    archive = Archive(bins=bins)
    mutate = mutate or numeric_mutate

    f0, bd0 = evaluate_game(seed_source)
    if f0 < 0:
        raise ValueError(f"种子游戏本身编译/VM 失败，不能进化: {seed_source[:120]}")
    # 长跑守卫：种子必须在评估窗口外也稳定
    import playability as _p
    if not _p.long_run_check(seed_source, frames=350).get("ok"):
        raise ValueError("种子游戏长跑崩溃，不能作为进化起点")
    archive.add(seed_source, f0, bd0, {"generation": 0, "origin": "seed"})

    for gen in range(1, generations + 1):
        parent = archive.select_parent(rng)
        child = mutate(parent["source"], rng)
        f, bd = evaluate_game(child)
        if f < 0:  # 编译/VM 失败 → GAVEL 式硬约束过滤，不进档案
            if verbose:
                print(f"gen {gen:3d} FILTERED (编译或 VM 失败)")
            continue
        improved, cell = archive.add(child, f, bd,
                                     {"generation": gen, "parent_cell": parent["cell"]})
        # 随机游走：即使子代没进档案，也让它有概率成为下一轮父代——
        # 否则参数变异永远卡在种子邻域，档案覆盖率为 0（GAVEL 用 LLM 变异打破这个）
        if not improved and rng.random() < 0.3:
            parent = {"source": child, "cell": cell, "fitness": f}
        if verbose and (gen % 5 == 0 or improved):
            print(f"gen {gen:3d} fitness={f:5.1f} bd=({bd[0]:.0f},{bd[1]:.1f}) "
                  f"cell={cell} {'NEW ELITE' if improved else ''} "
                  f"coverage={archive.coverage():.0%}")
    return archive


def main() -> int:
    ap = argparse.ArgumentParser(description="MAP-Elites 游戏档案")
    ap.add_argument("seed", help="种子 .agx 文件")
    ap.add_argument("--generations", type=int, default=20)
    ap.add_argument("--bins", type=int, default=8)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", default="projects/.evolution/archive.json")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    src = Path(args.seed).read_text(encoding="utf-8")
    a = evolve(src, args.generations, args.bins, seed=args.seed, verbose=args.verbose)
    out = ROOT / args.out
    a.save(out)
    print(f"\n档案: {out}")
    print(f"覆盖率 {a.coverage():.0%}  QD分数 {a.qd_score():.1f}  精英 {len(a.grid)}")
    print("热力图（行=动态性↑，列=机制多样性→）:")
    print(a.heatmap())
    return 0


if __name__ == "__main__":
    sys.exit(main())
