#!/usr/bin/env python3
"""端到端验收：真 LLM 跑进化，看游戏质量是否真的提升。

不是单元测试——这是"范式是否成立"的实验。
种子游戏 → N 代 LLM 变异（每代加机制）→ 编译/VM 过滤 → 客观评估 → 对比初代/末代。

指标：fitness（playability）、regret（对抗）、learning_gain（学习曲线）。
诚实报告：如果没涨就说没涨，定位是 fitness 设计问题还是变异问题。

用法：python3 tools/evolution_trial.py --generations 6
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import map_elites as me  # noqa: E402
import playability as p  # noqa: E402

SEED = '''scene "evolving":
    quality draft
func _ready():
    add_entity("p","cube",Vector3(0,1,0), color=Vector3(0.2,0.5,1))
    add_entity("gem","sphere",Vector3(3,1,0), color=Vector3(0.1,0.9,0.3), emissive=0.5)
    add_entity("gem2","sphere",Vector3(-3,1,0), color=Vector3(0.9,0.6,0.1), emissive=0.5)
    camera.distance = 14
    camera.height = 10

func _update(dt):
    persist score = 0
    if input_d == 1:
        p.position.x = p.position.x + 5*dt
    if input_a == 1:
        p.position.x = p.position.x - 5*dt
    if input_w == 1:
        p.position.z = p.position.z - 5*dt
    if overlap("p","gem") == 1:
        audio_play("coin")
        score = score + 1
        gem.position.x = gem.position.x + 7
    if overlap("p","gem2") == 1:
        audio_play("powerup")
        score = score + 2
        gem2.position.x = gem2.position.x - 7
'''


def measure(source: str, quick: bool = False) -> dict:
    """客观评估一个游戏。quick 模式大幅减少探针数（端到端进化用）。"""
    if quick:
        # 快速模式：只跑 3 个探针，学习曲线 4 局，长跑仍保留（关键守卫）
        f = p.evaluate(source=source, frames=60, probes=3)
        adv = p.adversarial_regret(source, frames=60)
        lc = p.learning_curve(source, episodes=6, frames=50, seed=42)
    else:
        f = p.evaluate(source=source, frames=120)
        adv = p.adversarial_regret(source, frames=120)
        lc = p.learning_curve(source, episodes=8, frames=60, seed=42)
    longrun = p.long_run_check(source, frames=350)
    return {
        "fitness": f.get("fitness"),
        "responsiveness": f.get("dimensions", {}).get("responsiveness"),
        "regret": adv.get("regret"),
        "verdict": adv.get("verdict"),
        "learning_gain": lc.get("gain"),
        "mastery_space": lc.get("mastery_space"),
        "long_run_ok": longrun.get("ok"),
        "playable": f.get("ok", False) and f.get("fitness", 0) >= 0 and longrun.get("ok", False),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--generations", type=int, default=6)
    ap.add_argument("--out", default="projects/.evolution/trial.json")
    args = ap.parse_args()

    rng = random.Random(42)
    print("=== 端到端进化验收 ===")
    t0 = time.time()
    base = measure(SEED, quick=True)
    print(f"种子: fitness={base['fitness']} regret={base['regret']} "
          f"gain={base['learning_gain']} verdict={base['verdict']}")

    records = [{"generation": 0, **base}]
    current = SEED
    accepted = 0
    rejected = 0

    for gen in range(1, args.generations + 1):
        directive = me.MECHANISM_DIRECTIVES[(gen - 1) % len(me.MECHANISM_DIRECTIVES)]
        print(f"\n[gen {gen}] {directive}")
        child = me.llm_mutate(current, directive, rng)
        if child == current:
            print("  LLM 没产生改动 → 跳过")
            rejected += 1
            continue
        # 编译/VM 硬过滤
        f, bd = me.evaluate_game(child, frames=90)
        if f < 0:
            print("  编译/VM 失败 → 丢弃")
            rejected += 1
            continue
        m = measure(child, quick=True)
        print(f"  fitness={m['fitness']} regret={m['regret']} gain={m['learning_gain']} "
              f"verdict={m['verdict']}")
        records.append({"generation": gen, "directive": directive, **m})
        # 选择：接受 fitness 不退化且 verdict 不是 cheatable 的
        if m["fitness"] is not None and m["fitness"] >= (base["fitness"] or 0) - 5 \
                and m["verdict"] != "cheatable" and m["long_run_ok"]:
            current = child
            accepted += 1
            print("  → 接受为新父代")
        else:
            print("  → 保留旧父代")

    final = measure(current, quick=True)
    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "seed": base, "final": final, "records": records,
        "accepted": accepted, "rejected": rejected,
        "elapsed_sec": round(time.time() - t0, 1),
        "final_source": current,
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== 结论 ===")
    print(f"初代: fitness={base['fitness']} regret={base['regret']} gain={base['learning_gain']}")
    print(f"末代: fitness={final['fitness']} regret={final['regret']} gain={final['learning_gain']}")
    print(f"接受 {accepted} / 拒绝 {rejected} · 耗时 {round(time.time()-t0,1)}s")
    print(f"详细记录: {out}")

    # 诚实判定
    fit_delta = (final["fitness"] or 0) - (base["fitness"] or 0)
    if not final["long_run_ok"]:
        print("警告: 末代长跑崩溃——fitness 提升是假象，不可采信")
    if fit_delta > 3:
        print("判定: 质量有实质提升")
    elif fit_delta >= 0:
        print("判定: 持平或微涨（未达显著）")
    else:
        print("判定: 质量下降——需检查 fitness 设计或变异策略")
    return 0


if __name__ == "__main__":
    sys.exit(main())
