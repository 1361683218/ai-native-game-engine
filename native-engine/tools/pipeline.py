#!/usr/bin/env python3
"""P5 工位流水线编排器：把 P3 的无状态单步状态机变成可断点续跑的整链执行。

P3 workstation.py 只做无状态格式校验：每一步靠调用方自己传 state 和证书，
且 spec_digest / source_sha12 只验"位数对不对"，不验是否真指向上游证书——
伪造一个 64 位假 digest 就能过。本模块补两件事：

1. 持久化执行上下文：run 落盘 workflow/<run_id>.json，记住跑到哪、每步证书。
2. 真血缘绑定：推进时重算上游证书 digest，对不上直接拒收。

失败只标记当前工位，已通过的证书链不动——同一 run_id 可从断点续跑，不必从头。

用法：
  python3 tools/pipeline.py start --goal "做一个收集游戏"
  python3 tools/pipeline.py advance --run <id> --cert @spec.json
  python3 tools/pipeline.py status --run <id>
  python3 tools/pipeline.py verify --run <id>
  from tools.pipeline import start, advance, status, verify
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import capsule as C  # noqa: E402
import workstation as W  # noqa: E402

SCHEMA = "agx-pipeline/1"
RUN_DIR = ROOT / "workflow"
# 工位推进顺序（与 workstation.STATES 一致，这里显式声明便于整链复核）
ORDER = ["requirement", "creation", "validation", "publishing", "done"]


def _run_path(run_id: str) -> Path:
    return RUN_DIR / f"{run_id}.json"


def _load(run_id: str) -> dict[str, Any] | None:
    p = _run_path(run_id)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _write(run: dict[str, Any]) -> None:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    run["updated_at"] = int(time.time())
    _run_path(run["run_id"]).write_text(
        json.dumps(run, ensure_ascii=False, indent=2), encoding="utf-8")


def _err(run_id: str, msg: str, *, next_step: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {"ok": False, "run_id": run_id, "error": msg}
    if next_step:
        out["next"] = next_step
    return out


# ---------- 血缘绑定：证书里的上游 digest 必须等于已通过证书的真实 digest ----------

def _link_errors(run: dict[str, Any], state: str, cert: dict[str, Any]) -> list[str]:
    """把"格式对不对"升级成"是不是真指向上游证书"。返回断链错误列表。"""
    passed: dict[str, dict[str, Any]] = {
        h["state"]: h["certificate"] for h in run.get("history", [])
    }
    errors: list[str] = []

    if state == "creation":
        want = passed.get("requirement", {}).get("certificate_digest")
        got = cert.get("spec_digest")
        if want is None:
            errors.append("没有已通过的规格证书，spec_digest 无从绑定")
        elif got != want:
            errors.append(f"spec_digest 未指向规格证书：{got} != {want}")

    elif state == "validation":
        src = passed.get("creation", {}).get("source")
        want = C.sha256_text(src)[:12] if isinstance(src, str) else None
        got = cert.get("source_sha12")
        if want is None:
            errors.append("没有已通过的源码证书，source_sha12 无从绑定")
        elif got != want:
            errors.append(f"source_sha12 未指向源码证书：{got} != {want}")

    elif state == "publishing":
        beh = passed.get("validation")
        if beh is None:
            errors.append("没有已通过的行为证书，不能发布")
        else:
            if beh.get("verified") is not True:
                errors.append("上游行为证书 verified 不是 true")
            lang = cert.get("language")
            if isinstance(lang, dict):
                # 发布证书的语言声明必须是对象（方言/能力层），这里只核结构；
                # 内容寻址在 capsule.seal 里由 digest 保证，编排层不假装重跑体检。
                if not lang.get("dialect") or not lang.get("capability_tier"):
                    errors.append("language 必须带 dialect 与 capability_tier")

    return errors


# ---------- 对外动作 ----------

def start(goal: str, *, run_id: str | None = None) -> dict[str, Any]:
    if not isinstance(goal, str) or not goal.strip():
        return _err("", "goal 不能为空", next_step="写清目标再开工")
    goal = goal.strip()
    rid = run_id.strip() if isinstance(run_id, str) and run_id.strip() else C.sha256_text(goal)[:12]
    existing = _load(rid)
    if existing is not None:
        # 幂等：同目标重开返回当前进度，不覆盖已通过证书——断点续跑的入口。
        return status(rid)
    run: dict[str, Any] = {
        "schema": SCHEMA,
        "run_id": rid,
        "goal": goal,
        "state": W.START_STATE,
        "history": [],
        "failures": [],
    }
    _write(run)
    view = W.tools_for(run["state"])
    view["run_id"] = rid
    view["resumed"] = False
    view["next"] = f"产出规格证书后 pipeline(action='advance', run='{rid}', certificate=...)"
    return view


def advance(run_id: str, certificate: Any) -> dict[str, Any]:
    run = _load(run_id)
    if run is None:
        return _err(run_id, "run 不存在", next_step="先 pipeline(action='start', goal=...)")

    state = run.get("state")
    if state not in W.STATES:
        return _err(run_id, f"run 状态异常: {state}", next_step="pipeline(action='verify') 查整链")
    if state == "done":
        # 已完成的 run 不能继续交证书——否则会往 done 后重复追加证书、破坏整链顺序。
        # 同 goal 重开是幂等回断点查看，不是重跑一条已完成的链。
        return {"ok": False, "run_id": run_id, "state": "done", "done": True,
                "error": "run 已完成，不能继续推进",
                "turn_reminder": W.STATES["done"]["turn_reminder"],
                "next": f"pipeline(action='verify', run='{run_id}') 复核整链；"
                        "要重跑请用新 goal 或显式 run_id"}

    # 格式校验复用 P3，语义不改；这里再叠真血缘绑定。
    normalized, errors = W.validate_certificate(state, certificate)
    if errors:
        return _record_failure(run, state, errors)
    assert normalized is not None
    link = _link_errors(run, state, normalized)
    if link:
        return _record_failure(run, state, link)

    # 通过：追加证书（内容寻址），推进工位。已通过的 history 不动——失败隔离。
    run.setdefault("history", []).append({
        "state": state,
        "certificate": normalized,
        "certificate_digest": normalized["certificate_digest"],
    })
    next_state = W.STATES[state]["next"]
    run["state"] = next_state or "done"
    # 清掉该工位的旧失败记录（重跑通过）——保留其它工位失败史供审计。
    run["failures"] = [f for f in run.get("failures", []) if f.get("state") != state]
    _write(run)

    view = W.tools_for(run["state"]) if run["state"] in W.STATES else {
        "ok": True, "state": "done", "tools": [], "done": True,
        "instruction": "工位链完成，可 verify 整链复核",
        "turn_reminder": W.STATES["done"]["turn_reminder"]}
    view["ok"] = True
    view["run_id"] = run_id
    view["from"] = state
    view["certificate"] = normalized
    view["progress"] = f"{len(run['history'])}/{len(ORDER) - 1} 工位已通过"
    if run["state"] == "done":
        view["done"] = True
        view["next"] = f"pipeline(action='verify', run='{run_id}') 复核整链"
    else:
        view["next"] = f"在 {run['state']} 工位产出 {W.STATES[run['state']]['certificate']}"
    return view


def _expected_links(run: dict[str, Any], state: str) -> dict[str, str]:
    """从已通过的证书算出当前工位应填的上游 digest 真值——AI 直接抄，不用猜。"""
    passed: dict[str, dict[str, Any]] = {
        h["state"]: h["certificate"] for h in run.get("history", [])
    }
    links: dict[str, str] = {}
    if state == "creation":
        want = passed.get("requirement", {}).get("certificate_digest")
        if want:
            links["spec_digest"] = want
    elif state == "validation":
        src = passed.get("creation", {}).get("source")
        if isinstance(src, str):
            links["source_sha12"] = C.sha256_text(src)[:12]
    return links


def _fix_hints(errors: list[str], expected: dict[str, str]) -> list[str]:
    """把错误翻成可执行动作，不重复原错误文本。"""
    hints: list[str] = []
    for e in errors:
        if "缺必填字段" in e:
            field = e.split("'")[1] if "'" in e else "该字段"
            hint = f"补上证书字段 {field}"
            if field in expected:
                hint += f"（应为 {expected[field]}，从上游证书算出的真值）"
            hints.append(hint)
        elif "未指向" in e:
            key = e.split()[0]
            hint = f"把 {key} 改成上游证书真值"
            if key in expected:
                hint += f"：{expected[key]}"
            hints.append(hint)
        elif "没有已通过" in e or "不能发布" in e:
            hints.append("先完成上游工位并通过，再重跑本工位")
        elif "必须是" in e:
            hints.append(f"修正类型/格式：{e}")
        else:
            hints.append(f"按错误修正：{e}")
    return hints


def _record_failure(run: dict[str, Any], state: str, errors: list[str]) -> dict[str, Any]:
    """失败只标记当前工位，不回滚已通过证书——同 run_id 可重试该工位。

    返回里带诊断：当前工位工具集、证书必填字段、上游 digest 真值、修复动作——
    AI 拿到失败一跳就能自愈，不必再查 status/tools 猜怎么修。
    """
    run.setdefault("failures", []).append({
        "state": state, "errors": errors, "at": int(time.time())})
    _write(run)

    info = W.STATES[state]
    expected = _expected_links(run, state)
    diagnosis = {
        "certificate_kind": info["certificate"],
        "required_fields": list(info["required"]),
        "tools": list(info["tools"]),
        "instruction": info["instruction"],
        "expected_links": expected,   # 上游 digest 真值，直接抄进证书
        "fix_hints": _fix_hints(errors, expected),
    }
    return {
        "ok": False,
        "run_id": run["run_id"],
        "state": state,
        "errors": errors,
        "resumable": True,
        "turn_reminder": info["turn_reminder"],
        "diagnosis": diagnosis,
        "retry": f"pipeline(action='advance', run='{run['run_id']}', certificate=<按 diagnosis 修正后的证书>)",
        "next": f"按 diagnosis.fix_hints 修正证书后重跑当前工位；可用工具见 diagnosis.tools",
    }


def status(run_id: str) -> dict[str, Any]:
    run = _load(run_id)
    if run is None:
        return _err(run_id, "run 不存在", next_step="先 pipeline(action='start', goal=...)")
    state = run.get("state")
    view = W.tools_for(state) if state in W.STATES else {
        "ok": True, "state": "done", "tools": [], "done": True,
        "instruction": "工位链完成，可 verify 整链复核",
        "turn_reminder": W.STATES["done"]["turn_reminder"]}
    view.update({
        "run_id": run_id,
        "goal": run.get("goal"),
        "progress": f"{len(run.get('history', []))}/{len(ORDER) - 1} 工位已通过",
        "passed": [h["state"] for h in run.get("history", [])],
        "last_failure": (run.get("failures") or [None])[-1],
    })
    return view


def verify(run_id: str) -> dict[str, Any]:
    """整链复核：工位顺序 + 每张证书 digest 重算 + 上下游血缘绑定。

    不重跑体检、不证明证书声称的事实——和 P4 目录一样，边界诚实写清。
    """
    run = _load(run_id)
    if run is None:
        return _err(run_id, "run 不存在", next_step="先 pipeline(action='start', goal=...)")

    errors: list[str] = []
    history = run.get("history", [])
    # 1) 工位顺序连续、无跳工位、无重复
    states = [h.get("state") for h in history]
    expect = ORDER[:len(states)]
    if states != expect:
        errors.append(f"工位顺序断裂/跳工位：实际 {states}，应为 {expect}")
    # 2) 每张证书 digest 重算（改字段就改 digest）
    for h in history:
        cert = h.get("certificate")
        if not isinstance(cert, dict):
            errors.append(f"{h.get('state')} 证书不是对象")
            continue
        core = {k: v for k, v in cert.items()
                if k not in ("certificate_digest", "certificate_kind")}
        if C.sha256_obj(core) != h.get("certificate_digest"):
            errors.append(f"{h.get('state')} 证书内容被改（digest 重算不符）")
    # 3) 逐工位血缘绑定（用已通过证书重算，不信任证书里的声明）
    for state in states:
        if state in ("requirement", "done"):
            continue
        cert = next(h["certificate"] for h in history if h["state"] == state)
        link = _link_errors({"history": history}, state, cert)
        errors.extend(link)

    done = not errors and run.get("state") == "done"
    return {
        "ok": not errors,
        "run_id": run_id,
        "goal": run.get("goal"),
        "verified": done,
        "checked": len(history),
        "errors": errors,
        "boundary": "复核只校验证书链顺序/digest/血缘绑定，不重跑体检、不证明游戏好玩或安全",
    }


# 孤儿判定阈值：非 done 且超过 1 小时未更新的 run 视为上次进程遗留。
# 与 CC daemon 的 idle 语义一致（1h），但这里只报告、不自动改状态。
ORPHAN_IDLE_SECONDS = 3600


def recover(*, idle_seconds: int | None = None) -> dict[str, Any]:
    """扫描遗留 run：非 done 且长时间未更新，报告断点供 AI 续跑。

    不自动改状态、不自动推进——只回答"有哪些孤儿、断在哪、该交什么证书"。
    边界诚实：不假设孤儿一定可恢复（证书可能已失效），AI 需自行判断。
    """
    threshold = ORPHAN_IDLE_SECONDS if idle_seconds is None else max(0, int(idle_seconds))
    now = int(time.time())
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    orphans: list[dict[str, Any]] = []
    scanned = 0

    for p in sorted(RUN_DIR.glob("*.json")):
        scanned += 1
        try:
            run = json.loads(p.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            orphans.append({"run_id": p.stem, "error": "run 文件损坏，无法判断断点"})
            continue
        if not isinstance(run, dict):
            continue
        state = run.get("state")
        if state == "done":
            continue
        updated = run.get("updated_at")
        if not isinstance(updated, (int, float)):
            orphans.append({"run_id": run.get("run_id", p.stem),
                            "state": state, "error": "缺 updated_at，无法判定是否孤儿"})
            continue
        if now - int(updated) <= threshold:
            continue  # 活跃 run，不是孤儿
        # 孤儿：报告断点 + 下一张证书要求（从已通过证书算出真值）
        info = W.STATES.get(state, {})
        orphans.append({
            "run_id": run.get("run_id", p.stem),
            "goal": run.get("goal"),
            "state": state,
            "idle_seconds": now - int(updated),
            "passed": [h["state"] for h in run.get("history", [])],
            "certificate_required": info.get("certificate"),
            "required_fields": list(info.get("required", [])),
            "expected_links": _expected_links(run, state),
            "tools": list(info.get("tools", [])),
            "turn_reminder": info.get("turn_reminder"),
            "last_failure": (run.get("failures") or [None])[-1],
            "resume": f"pipeline(action='status', run='{run.get('run_id', p.stem)}') 查断点后按证书要求交证书",
        })

    return {
        "ok": True,
        "scanned": scanned,
        "orphan_count": len(orphans),
        "orphans": orphans,
        "idle_threshold_seconds": threshold,
        "boundary": "只报告非 done 且超时的 run；不自动改状态、不假设证书仍有效，由 AI 判断能否续跑",
    }


def _cli() -> None:
    ap = argparse.ArgumentParser(description="P5 工位流水线编排器：整链执行 + 断点续跑")
    ap.add_argument("action", choices=["start", "advance", "status", "verify", "recover"])
    ap.add_argument("--goal", help="start 用：目标描述")
    ap.add_argument("--run", help="run_id（start 可省略，按 goal 内容哈希生成）")
    ap.add_argument("--cert", help="advance 用：证书 JSON 字符串或 @文件路径")
    ap.add_argument("--idle-seconds", type=int, default=None,
                    help="recover 用：孤儿判定空闲秒数，默认 3600")
    args = ap.parse_args()

    if args.action == "start":
        r = start(args.goal or "")
    elif args.action == "status":
        r = status(args.run or "")
    elif args.action == "verify":
        r = verify(args.run or "")
    elif args.action == "recover":
        r = recover(idle_seconds=args.idle_seconds)
    else:
        cert_text = args.cert or ""
        if cert_text.startswith("@"):
            cert_text = Path(cert_text[1:]).read_text(encoding="utf-8")
        try:
            cert = json.loads(cert_text) if cert_text else None
        except ValueError as e:
            r = _err(args.run or "", f"证书不是合法 JSON: {e}")
        else:
            r = advance(args.run or "", cert)
    print(json.dumps(r, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _cli()
