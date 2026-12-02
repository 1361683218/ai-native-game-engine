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
    """按帧采样的行为指纹——不是终局快照。

    采样 10 个时间点，看玩家/实体位置轨迹和 score 曲线形状。
    全程按 D 跑出界 vs 精细绕行，终局可能一样，但轨迹完全不同。
    """
    if not result.get("ok"):
        return ("error",)
    trace = result.get("trace", [])
    if not trace:
        return ("empty",)
    step = max(1, len(trace) // 10)
    samples = trace[::step][:10]
    # 采样每个时间点的全部数值型 vars（score/速度/自定义状态都算），
    # 拼成时序指纹——不依赖 AI 是否写了 px/pz 这种特定变量名。
    keys = set()
    for f in samples:
        for k, v in f.get("vars", {}).items():
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                keys.add(k)
    keys = sorted(keys - {"dt", "time", "frame"})  # 排除内置量
    traj = []
    for f in samples:
        v = f.get("vars", {})
        traj.append(tuple(round(float(v.get(k, 0)), 1) for k in keys))
    events = sum(len(f.get("events", [])) for f in trace)
    return (tuple(traj), events)


def _anti_cheat(source: str, result: dict, all_runs: dict | None = None) -> dict[str, Any]:
    """反刷分守卫：识破"score 无条件增长"的假游戏。

    DGM 教训：生成器会学会刷指标。端到端验收发现两种作弊：
      A) idle 也能拿分（score=score+dt）
      B) 定时无条件加分（timer>=10: score+=10）——idle 抓不到，
         要比较"不同输入下分数是否几乎一样"才能发现。
    """
    if not result.get("ok"):
        return {"suspected": False}
    trace = result.get("trace", [])
    scores = [float(f.get("vars", {}).get("score", 0)) for f in trace]
    if not scores or max(scores) <= 0:
        return {"suspected": False}
    n = len(scores)
    secs = max(0.1, n * 0.033)

    # A) idle 每秒得分
    if scores[-1] / secs > 0.5:
        return {"suspected": True,
                "reason": f"什么都不按也能拿 {scores[-1]:.1f} 分（{scores[-1]/secs:.1f}分/秒）",
                "fix": "让得分依赖玩家动作，如 overlap 检测后才加分"}

    # B) 跨输入分数雷同：比较所有探针的最终分，若几乎一样 → 与输入无关
    if all_runs:
        finals = []
        for name, r in all_runs.items():
            if not r.get("ok"):
                continue
            tr = r.get("trace", [])
            if tr:
                finals.append(float(tr[-1].get("vars", {}).get("score", 0)))
        if len(finals) >= 3:
            spread = max(finals) - min(finals)
            mean = sum(finals) / len(finals)
            if mean > 1.0 and spread < max(1.0, mean * 0.15):
                return {"suspected": True,
                        "reason": f"所有输入下得分几乎一样（{min(finals):.1f}~{max(finals):.1f}），"
                                  "疑似定时/无条件加分",
                        "fix": "让得分依赖玩家具体动作，不同策略应有不同结果"}
    return {"suspected": False}


# ---- MVP-3：对抗 bot 池与 regret ----
# Protagonist（弱）: 只会单方向移动；Antagonist（强）: 组合键 + 利用记忆
BOT_PROTAGONIST = ["d", "a", "w", "s"]        # 简单方向探索
BOT_ANTAGONIST = ["d,w", "a,s", "d,s", "a,w", "space", "d,space", "a,w,space"]


def _bot_score(source: str, action: str, frames: int) -> float:
    """一个 bot 用固定动作跑一局拿到的分。"""
    r = _run(source, frames, action)
    if not r.get("ok"):
        return 0.0
    tr = r.get("trace", [])
    return float(tr[-1].get("vars", {}).get("score", 0)) if tr else 0.0


def long_run_check(source: str, frames: int = 350) -> dict[str, Any]:
    """长周期体检：抓"短评估看不见、长跑才暴露"的死代码/崩溃。

    端到端验收发现：LLM 写的 10 秒计时器在 90 帧(3秒)窗口内不触发，
    但 350 帧时 add_entity 在 _update 里触发 '__kw' 运行时错误——假游戏骗过了短评估。
    """
    results = {}
    for held in ("", "d"):
        r = _run(source, frames, held)
        tr = r.get("trace", [])
        results[held or "idle"] = {
            "ok": r.get("ok", False),
            "error": str(r.get("error", ""))[:200],
            "frames_run": len(tr),
            "final_score": float(tr[-1]["vars"].get("score", 0)) if tr else 0.0,
        }
    failures = {k: v for k, v in results.items() if not v["ok"]}
    return {"ok": not failures, "results": results, "failures": failures,
            "hint": ("长跑崩溃：短评估帧数内没触发的代码分支出错了（常见：_update 里 add_entity / "
                     "未定义变量 / 关键字参数）" if failures else "长跑稳定")}


def adversarial_regret(source: str, frames: int = 120) -> dict[str, Any]:
    """对抗 regret = 强bot最好分 − 弱bot均分（PAIRED/红队机制）。

    - 漏洞信号：idle 也能拿高分 → 无输入刷分（作弊）
    - regret≈0 且分数都低 → 游戏太难/no progression
    - regret≈0 且分数都高 → 太简单（无技巧空间）
    - regret>0 且弱bot有分 → 理想：有技巧梯度但可解
    """
    idle = _bot_score(source, "", frames)
    proto = [_bot_score(source, a, frames) for a in BOT_PROTAGONIST]
    antagonist = [_bot_score(source, a, frames) for a in BOT_ANTAGONIST]
    p_mean = sum(proto) / max(1, len(proto))
    a_max = max(antagonist) if antagonist else 0.0
    regret = a_max - p_mean
    # 归一化到每秒得分，避免短帧漏检 / 长帧误报
    secs = max(0.1, frames * 0.033)
    idle_rate = idle / secs

    # 漏洞诊断
    exploits = []
    if idle_rate > 0.5:
        exploits.append({"type": "idle_farming",
                         "detail": f"什么都不按也能拿 {idle:.1f} 分（{idle_rate:.1f}分/秒）",
                         "fix": "让得分依赖 input_* 或 overlap 检测"})
    if a_max > 0 and p_mean == 0:
        exploits.append({"type": "unreachable_to_weak",
                         "detail": "只有组合键能得分，简单探索拿不到",
                         "fix": "降低首次得分门槛，让单方向移动也能触发"})
    if a_max == 0 and idle == 0:
        exploits.append({"type": "no_progress",
                         "detail": "所有 bot 都拿不到分",
                         "fix": "检查得分条件是否可达"})

    if idle_rate > 0.5:
        verdict = "cheatable"
    elif a_max == 0:
        verdict = "unsolvable"
    elif regret < 0.5:
        verdict = "trivial"
    elif p_mean < 0.5:
        verdict = "too_hard"
    else:
        verdict = "good_challenge"

    return {"ok": True, "verdict": verdict,
            "regret": round(regret, 2), "idle_score": round(idle, 2),
            "protagonist_mean": round(p_mean, 2), "antagonist_max": round(a_max, 2),
            "protagonist_scores": [round(x, 1) for x in proto],
            "antagonist_scores": [round(x, 1) for x in antagonist],
            "exploits": exploits,
            "hints": [f"{e['type']}: {e['detail']} → {e['fix']}" for e in exploits]}


def learning_curve(source: str, episodes: int = 10, frames: int = 120,
                   seed: int = 42) -> dict[str, Any]:
    """虚拟玩家的学习曲线——PlayCraft 的核心 fitness。

    bot 跨局保留记忆（上局得分最高的输入偏好），游戏重置而记忆不重置。
    返回 learning_gain（后3局均分 − 前3局均分）和 slope（OLS 斜率）。
    收集方块类游戏精通空间为零 → gain≈0，自动暴露。
    """
    import random as _rnd
    rng = _rnd.Random(seed)  # 确定性：AI 自检可复现
    actions = ["d", "a", "w", "s", "d,w", "a,s"]
    memory = {a: 0.0 for a in actions}   # 跨局记忆：每个动作的期望收益
    scores: list[float] = []

    for ep in range(episodes):
        # epsilon-greedy：早期探索，后期利用记忆
        eps = max(0.15, 1.0 - ep / episodes)
        if ep == 0 or rng.random() < eps:
            chosen = rng.choice(actions)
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
             frames: int = 350, probes: int | None = None) -> dict[str, Any]:
    """给游戏打可玩性分（0-100）+ 各维度诊断。"""
    if source is None and path:
        source = Path(path).read_text(encoding="utf-8")
    if not source:
        return {"ok": False, "error": "需要 source 或 path"}

    runs: dict[str, dict] = {}
    items = list(PROBES.items())
    if probes:
        # 保证 idle 在（反刷分守卫需要），其余取前 N-1 个
        items = items[:1] + items[1:probes]
    for name, held in items:
        runs[name] = _run(source, frames, held)

    failures = {n: r.get("error", "VM error") for n, r in runs.items() if not r.get("ok")}
    ok_runs = {n: r for n, r in runs.items() if r.get("ok")}
    cheat = _anti_cheat(source, ok_runs.get("idle", {}), ok_runs)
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
    if cheat.get("suspected"):
        hints.append("反刷分警告: " + cheat["reason"] + " → " + cheat["fix"])
        total = min(total, 30.0)  # 刷分游戏直接压到低分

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
        "anti_cheat": cheat,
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
