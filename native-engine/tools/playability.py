#!/usr/bin/env python3
"""可玩性体检（Playability Fitness）——给 AI 写的游戏打客观分。

这是"AI 生成游戏"从生成问题变搜索问题的关键缺失件：
现在 AI 写完只有"编译过没"和"自己看图感觉"，没有客观信号。
本模块跑 AGX VM 多种输入序列，从 trace 提取可玩性指标。

五种客观信号（都不需要人看）：
1. 响应性：输入真的改变状态吗？（按 D 位置不动 = 死游戏）
2. 进展性：score/状态有增长吗？（永远 0 分 = 没目标）
3. 多样性：不同输入导致不同轨迹吗？（怎么按都一样 = 没玩法）
4. 稳定性：300 帧无 VM 错误、无卡死
5. 事件丰富度：audio_play/emit/net_send 有没有真触发

用法：python3 tools/playability.py path/to/game.agx
     或 from tools.playability import evaluate; evaluate(source=...)
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
AGXC = ROOT / "target/release/agxc"

# 输入序列：覆盖单键、组合、空闲。模拟"玩家会怎么试"
PROBES = {
    "idle": "",
    "right": "d",
    "left": "a",
    "forward": "w",
    "back": "s",
    "jump": "space",
    "combo_rw": "d,w",
    "combo_ls": "a,s",
}


def _run(source: str, frames: int, held: str) -> dict[str, Any]:
    with tempfile.NamedTemporaryFile("w", suffix=".agx", delete=False) as f:
        f.write(source)
        path = f.name
    cmd = [str(AGXC), "--vm", path, "--frames", str(frames), "--dt", "0.033"]
    if held:
        cmd += ["--input", held]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), timeout=60)
        return json.loads(r.stdout)
    except (json.JSONDecodeError, subprocess.TimeoutExpired) as e:
        return {"ok": False, "error": str(e)}


def _signature(result: dict) -> tuple:
    """把一次运行的最终状态压成可比较的签名（行为指纹）。"""
    if not result.get("ok"):
        return ("error",)
    scene = result.get("scene", {})
    ents = scene.get("entities", [])
    pos = tuple(
        tuple(round(float(x), 1) for x in e.get("position", [0, 0, 0]))
        for e in ents
    )
    trace = result.get("trace", [])
    vars_final = trace[-1].get("vars", {}) if trace else {}
    score = float(vars_final.get("score", 0))
    events = sum(len(f.get("events", [])) for f in trace)
    return (pos, round(score, 1), events)


def learning_curve(source: str, episodes: int = 10, frames: int = 120) -> dict[str, Any]:
    """虚拟玩家的学习曲线——PlayCraft 的核心 fitness。

    bot 跨局保留记忆（上局得分最高的输入偏好），游戏重置而记忆不重置。
    返回 learning_gain（后3局均分 − 前3局均分）和 slope（OLS 斜率）。
    收集方块类游戏精通空间为零 → gain≈0，自动暴露。
    """
    actions = ["d", "a", "w", "s", "d,w", "a,s"]
    memory = {a: 0.0 for a in actions}   # 跨局记忆：每个动作的期望收益
    scores: list[float] = []

    for ep in range(episodes):
        # epsilon-greedy：早期探索，后期利用记忆
        eps = max(0.15, 1.0 - ep / episodes)
        if ep == 0 or __import__("random").random() < eps:
            chosen = __import__("random").choice(actions)
        else:
            chosen = max(memory, key=memory.get)
        r = _run(source, frames, chosen)
        if not r.get("ok"):
            scores.append(0.0)
            continue
        tr = r.get("trace", [])
        sc = float(tr[-1].get("vars", {}).get("score", 0)) if tr else 0.0
        scores.append(sc)
        # 更新记忆（指数移动平均）
        memory[chosen] = memory[chosen] * 0.6 + sc * 0.4

    n = len(scores)
    if n < 6:
        return {"ok": False, "error": "局数不足"}
    first3 = sum(scores[:3]) / 3
    last3 = sum(scores[-3:]) / 3
    gain = last3 - first3
    # OLS 斜率
    xs = list(range(n)); xm = sum(xs)/n; ym = sum(scores)/n
    num = sum((x-xm)*(y-ym) for x,y in zip(xs,scores))
    den = sum((x-xm)**2 for x in xs)
    slope = num/den if den else 0.0
    return {"ok": True, "gain": round(gain,2), "slope": round(slope,3),
            "scores": scores, "first3": round(first3,2), "last3": round(last3,2),
            "mastery_space": "low" if abs(gain) < 0.5 else "high",
            "note": "gain≈0 表示玩家跨局没有进步空间（如收集方块）；gain>0 表示有可爬技能梯度"}


def evaluate(source: str | None = None, path: str | Path | None = None,
             frames: int = 180) -> dict[str, Any]:
    """给游戏打可玩性分（0-100）+ 各维度诊断。"""
    if source is None and path:
        source = Path(path).read_text(encoding="utf-8")
    if not source:
        return {"ok": False, "error": "需要 source 或 path"}

    runs: dict[str, dict] = {}
    for name, held in PROBES.items():
        runs[name] = _run(source, frames, held)

    failures = {n: r.get("error", "VM error") for n, r in runs.items() if not r.get("ok")}
    ok_runs = {n: r for n, r in runs.items() if r.get("ok")}
    if not ok_runs:
        return {"ok": False, "error": "所有输入序列都跑失败了", "failures": failures}

    # 1. 响应性：不同输入是否产生不同状态
    sigs = {n: _signature(r) for n, r in ok_runs.items()}
    distinct = len(set(sigs.values()))
    responsiveness = min(100.0, (distinct - 1) / (len(PROBES) - 1) * 100)

    # 2. 进展性：score 或状态随帧变化
    progression = 0.0
    for r in ok_runs.values():
        tr = r.get("trace", [])
        scores = [float(f.get("vars", {}).get("score", 0)) for f in tr]
        if scores and max(scores) > 0:
            progression = max(progression, min(100.0, max(scores) * 20))
        # 没有 score 变量时，看实体位置是否随帧变化
        if not scores or max(scores) == 0:
            for f in tr[::max(1, len(tr) // 10)]:
                ents = r.get("scene", {}).get("entities", [])
                if ents and any(e.get("position", [0, 0, 0])[0] != 0 for e in ents):
                    progression = max(progression, 30.0)  # 有运动但无目标 → 部分分
                    break

    # 3. 多样性：输入两两之间的状态距离（用签名集合大小近似）
    diversity = min(100.0, distinct / len(PROBES) * 100)

    # 4. 稳定性：无错误、无卡死（位置全 0 且 score 0）
    errors = sum(len(f.get("errors", [])) for r in ok_runs.values() for f in r.get("trace", []))
    stability = 100.0 if not errors else max(0.0, 100.0 - errors * 10)

    # 5. 事件丰富度：audio/emit/net 事件有没有真触发
    events_total = sum(
        sum(len(f.get("events", [])) for f in r.get("trace", []))
        for r in ok_runs.values()
    )
    event_score = min(100.0, events_total / 5.0)

    total = round(responsiveness * 0.3 + progression * 0.25 + diversity * 0.15
                  + stability * 0.2 + event_score * 0.1, 1)

    # 可执行诊断（给 AI 直接改）
    hints = []
    if responsiveness < 40:
        hints.append("输入几乎不影响状态：检查 input_w/a/s/d/space 是否写进 _update")
    if progression < 30:
        hints.append("没有可达成目标：加 persist score，让 overlap 检测触发加分")
    if diversity < 40:
        hints.append("不同输入结果雷同：加方向相关的逻辑（如 x/z 分别响应 a/d、w/s）")
    if errors:
        hints.append(f"VM 报错 {errors} 次：检查未定义变量/越界")
    if event_score < 20:
        hints.append("没有事件触发：加 audio_play(音效) 或 emit(信号) 给玩家反馈")

    return {
        "ok": True,
        "fitness": total,
        "dimensions": {
            "responsiveness": round(responsiveness, 1),
            "progression": round(progression, 1),
            "diversity": round(diversity, 1),
            "stability": round(stability, 1),
            "events": round(event_score, 1),
        },
        "distinct_signatures": distinct,
        "probes_run": len(ok_runs),
        "probes_failed": failures,
        "hints": hints,
        "trace_available": True,
    }


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python3 tools/playability.py game.agx [--learning]")
        return 1
    if "--learning" in sys.argv:
        r = learning_curve(Path(sys.argv[1]).read_text(encoding="utf-8"))
    else:
        r = evaluate(path=sys.argv[1])
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
