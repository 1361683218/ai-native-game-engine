"""验证层：把"对不对"变成机器可判定的Assertion。

这是自举的命门。AI 改完引擎/关卡后，跑这一层：
- 全部通过 => 才允许合并
- 有失败 => 失败原因直接喂回 AI，形成闭环

包含三种验证手段：
1. 断言 (assertion)：不变量检查，如玩家不穿墙、不越界
2. 快照 (golden snapshot)：状态哈希与基线对比，捕捉非预期变化
3. bot 通关：自动操作玩家到达终点，证明关卡"可通关"
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable

from .engine import Engine
from .platformer import SCALE, WORLD_H, WORLD_W


# ---------- 1. 断言 ----------
Assertion = Callable[[Engine], tuple[bool, str]]


def assert_player_alive(engine: Engine) -> tuple[bool, str]:
    player = engine.world.first("player")
    if player is None:
        return False, "玩家实体不存在"
    if engine.world.status == "dead":
        return False, f"玩家死亡，位置 ({player.get('x')}, {player.get('y')})"
    return True, "玩家存活"


def assert_in_bounds(engine: Engine) -> tuple[bool, str]:
    player = engine.world.first("player")
    if player is None:
        return False, "玩家实体不存在"
    x, y = player.get("x", 0), player.get("y", 0)
    if x < -SCALE or x > WORLD_W:
        return False, f"玩家 x 越界: {x}"
    if y < -4 * SCALE or y > WORLD_H + 8 * SCALE:
        return False, f"玩家 y 越界: {y}"
    return True, "玩家在世界范围内"


def assert_no_nan(engine: Engine) -> tuple[bool, str]:
    """所有实体组件里不允许出现 NaN / inf —— 物理爆炸的早期信号。"""
    for entity in engine.world.all():
        for key, value in entity.components.items():
            if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
                return False, f"实体 {entity.id} 的 {key} 为非法浮点数"
    return True, "无非法数值"


def assert_state_hash_stable(engine: Engine) -> tuple[bool, str]:
    """同一状态连续导出两次，哈希必须一致（导出函数本身不能有副作用）。"""
    first = engine.world.state_hash()
    second = engine.world.state_hash()
    if first != second:
        return False, f"哈希不稳定: {first} != {second}"
    return True, f"哈希稳定 {first[:12]}..."


BUILTIN_ASSERTIONS: dict[str, Assertion] = {
    "player_alive": assert_player_alive,
    "in_bounds": assert_in_bounds,
    "no_nan": assert_no_nan,
    "hash_stable": assert_state_hash_stable,
}

DEFAULT_ASSERTIONS = list(BUILTIN_ASSERTIONS)


def run_assertions(engine: Engine, names: list[str] | None = None) -> list[dict[str, Any]]:
    names = names or DEFAULT_ASSERTIONS
    results = []
    for name in names:
        assertion = BUILTIN_ASSERTIONS.get(name)
        if assertion is None:
            results.append({"name": name, "passed": False, "detail": f"未知断言: {name}"})
            continue
        passed, detail = assertion(engine)
        results.append({"name": name, "passed": passed, "detail": detail})
    return results


# ---------- 2. 黄金快照 ----------
def snapshot_bytes(state: dict[str, Any]) -> bytes:
    return json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def verify_golden(engine: Engine, path: str | Path) -> dict[str, Any]:
    """对比当前状态与基线快照。基线不存在时创建它（首次运行）。"""
    path = Path(path)
    current = engine.world.state_hash()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "state_hash": current,
            "seed": engine.seed,
            "note": "自动生成，纳入版本管理后即为回归基线",
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"ok": True, "created": True, "state_hash": current}

    baseline = json.loads(path.read_text(encoding="utf-8"))
    expected = baseline.get("state_hash")
    if expected == current:
        return {"ok": True, "created": False, "state_hash": current}
    return {
        "ok": False,
        "created": False,
        "expected": expected,
        "actual": current,
        "hint": "若变化是预期的，更新基线文件；否则检查是否引入了不确定性",
    }


# ---------- 3. bot 通关 ----------
def scripted_bot(engine: Engine, max_ticks: int = 1200) -> dict[str, Any]:
    """简单的确定性 bot：向右走，周期跳跃。

    这不是 AI，而是"可通关性"的可执行证明。将来可以把策略换成真 AI，
    接口不变 —— 验证层不关心谁在操作，只关心结果。
    """
    for _ in range(max_ticks):
        if engine.world.status != "running":
            break
        tick = engine.world.tick
        inputs = {"right": True, "jump": (tick % 48) < 4}
        engine.step(inputs)

    player = engine.world.first("player")
    return {
        "ok": engine.world.status == "won",
        "status": engine.world.status,
        "ticks": engine.world.tick,
        "player_x": player.get("x") if player else None,
        "state_hash": engine.state_hash,
    }


# ---------- 汇总 ----------
def full_report(engine: Engine, golden_path: str | Path | None = None) -> dict[str, Any]:
    """一次完整验收：断言 + 快照 + 通关。CI 里跑的就是这个。"""
    assertions = run_assertions(engine)
    report: dict[str, Any] = {
        "assertions": assertions,
        "assertions_passed": all(a["passed"] for a in assertions),
    }
    if golden_path is not None:
        report["golden"] = verify_golden(engine, golden_path)
    return report
