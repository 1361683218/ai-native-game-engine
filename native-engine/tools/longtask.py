#!/usr/bin/env python3
"""MEA 长任务模式：管理 - 执行 - 审计三段分离。

现有 pipeline.py 把任务状态落盘、能断点续跑，但有两处长任务硬伤：
  1. 执行器拿到的是不断膨胀的历史上下文（context rot）；
  2. 完成与否由执行器自报，错误自评会写进状态传给后续步骤。

本模块照 LongHorizon-Harness (arXiv:2608.01964) 的 MEA 循环补这两处：
  - brief：给执行器一份自包含的短简报——只有目标、已验证事实、当前子任务和验收条件，
    不带历史轨迹。执行器可以全新上下文开工。
  - audit：审计器只读地重算验收条件（文件哈希 / JSON 字段 / 文本 / 文件大小），
    执行器自报只留 digest 存档、绝不作为事实写回状态。全过才推进轮次。
  - verify：对已验证事实做漂移检测——环境变了就报出来，不假装历史结论永久有效。

用法：
  python3 tools/longtask.py start --goal "..." --plan @plan.json
  python3 tools/longtask.py brief --run <id>
  python3 tools/longtask.py audit --run <id> --report "我改完了"
  python3 tools/longtask.py status --run <id>
  python3 tools/longtask.py verify --run <id>

边界：审计只证明"环境里的事实符合计划里写死的验收条件"，不证明游戏好玩/代码正确/
产物安全。条件没写进 plan 的东西，审计一律不看。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import capsule as C  # noqa: E402

SCHEMA = "agx-longtask/1"
TASK_DIR = ROOT / "longtask"
CHECK_KINDS = ("file_sha12", "json_field", "text_contains", "nonempty_file")

# stdio 体验：AI 从 MCP 只拿到 JSON，没有文档可翻。错误响应必须带可照抄的
# 完整调用（含真实参数名），省略号 next 会让 AI 猜参数——这是裸错误的变种。
START_EXAMPLE: dict[str, Any] = {
    "action": "start",
    "goal": "写清长任务目标",
    "plan": [{
        "id": "s1", "title": "子任务名", "contract": "验收契约",
        "checks": [{"id": "c1", "kind": "nonempty_file",
                    "path": "仓库内相对路径", "min_bytes": 1}],
    }],
}
IOC_START = ("longtask(action='start', goal='<目标>', plan=[{"
             "id:'s1', title:'子任务', contract:'验收契约', checks:[{"
             "id:'c1', kind:'nonempty_file', path:'仓库内相对路径', min_bytes:1}]}])")


def _task_path(run_id: str) -> Path:
    return TASK_DIR / f"{run_id}.json"


def _load(run_id: str) -> dict[str, Any] | None:
    try:
        data = json.loads(_task_path(run_id).read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    return data if isinstance(data, dict) and data.get("schema") == SCHEMA else None


def _write(task: dict[str, Any]) -> None:
    TASK_DIR.mkdir(parents=True, exist_ok=True)
    task["updated_at"] = int(time.time())
    _task_path(task["run_id"]).write_text(
        json.dumps(task, ensure_ascii=False, indent=2), encoding="utf-8")


def _err(run_id: str, msg: str, *, next_step: str = "",
         example: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": False, "run_id": run_id, "error": msg}
    if next_step:
        out["next"] = next_step
    if example is not None:
        # example 是完整可照抄的参数对象，AI 直接填值调用，不用猜参数名。
        out["example"] = example
    return out


def _safe_path(raw: Any) -> Path | None:
    """验收路径必须是仓库内的相对路径——审计器只读，但不给绝对路径/越权读。"""
    if not isinstance(raw, str) or not raw:
        return None
    p = Path(raw)
    if p.is_absolute() or ".." in p.parts:
        return None
    return ROOT / p


def _eval_check(check: dict[str, Any]) -> dict[str, Any]:
    """只读重算一条验收条件。expected 来自 plan，不由执行器在 audit 时塞进来。"""
    kind = check.get("kind")
    path = _safe_path(check.get("path"))
    out: dict[str, Any] = {"id": check.get("id", ""), "kind": kind,
                           "ok": False, "trusted": "read-only environment fact"}
    if path is None:
        out["error"] = "path 必须是仓库内相对路径，拒绝绝对路径与 .."
        return out
    try:
        if kind == "file_sha12":
            want = check.get("sha12")
            observed = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
            out.update(expected=want, observed=observed, ok=observed == want)
        elif kind == "json_field":
            data = json.loads(path.read_text(encoding="utf-8"))
            node = data
            for part in str(check.get("field", "")).split("."):
                node = node[part] if isinstance(node, dict) else None
            want = check.get("equals")
            out.update(expected=want, observed=node, ok=node == want)
        elif kind == "text_contains":
            text = path.read_text(encoding="utf-8")
            needle = check.get("text")
            out.update(expected=needle, observed=bool(needle and needle in text),
                       ok=bool(needle and needle in text))
        elif kind == "nonempty_file":
            minimum = int(check.get("min_bytes", 1))
            size = path.stat().st_size
            out.update(expected=f">={minimum}", observed=size, ok=size >= minimum)
        else:
            out["error"] = f"未知验收类型: {kind}（可用 {', '.join(CHECK_KINDS)}）"
    except (OSError, ValueError, TypeError, KeyError) as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def _validate_plan(plan: Any) -> tuple[list[dict[str, Any]], list[str]]:
    if not isinstance(plan, list) or not plan:
        return [], ["plan 必须是非空数组"]
    errors: list[str] = []
    clean: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, step in enumerate(plan):
        if not isinstance(step, dict):
            errors.append(f"plan[{i}] 不是对象")
            continue
        sid = str(step.get("id", f"s{i + 1}"))
        if sid in seen:
            errors.append(f"plan[{i}] 子任务 id 重复: {sid}")
        seen.add(sid)
        checks = step.get("checks")
        if not isinstance(checks, list) or not checks:
            errors.append(f"{sid} 缺 checks（没有验收条件的子任务无法审计）")
            continue
        cids: set[str] = set()
        for j, check in enumerate(checks):
            if not isinstance(check, dict):
                errors.append(f"{sid}.checks[{j}] 不是对象")
                continue
            cid = str(check.get("id", f"c{j + 1}"))
            if cid in cids:
                errors.append(f"{sid} 验收条件 id 重复: {cid}")
            cids.add(cid)
            if check.get("kind") not in CHECK_KINDS:
                errors.append(f"{sid}.{cid} kind 非法: {check.get('kind')}")
            if _safe_path(check.get("path")) is None:
                errors.append(f"{sid}.{cid} path 必须是仓库内相对路径")
        clean.append({"id": sid, "title": str(step.get("title", sid)),
                      "contract": str(step.get("contract", "")), "checks": checks})
    return clean, errors


def start(goal: str, *, plan: Any = None, run_id: str | None = None) -> dict[str, Any]:
    if not isinstance(goal, str) or not goal.strip():
        return _err("", "goal 不能为空", next_step=IOC_START + "；goal 必填",
                    example=START_EXAMPLE)
    clean, errors = _validate_plan(plan)
    if errors:
        return _err("", "plan 不合法；errors 见返回", next_step=IOC_START + "；按 errors 修正 plan",
                    example=START_EXAMPLE)
    rid = run_id.strip() if isinstance(run_id, str) and run_id.strip() else C.sha256_text(goal)[:12]
    if _load(rid) is not None:
        return status(rid)
    task: dict[str, Any] = {
        "schema": SCHEMA, "run_id": rid, "goal": goal.strip(), "plan": clean,
        "state": "active", "round": 0, "verified": {},
        "history": [], "failures": [],
    }
    _write(task)
    return brief(rid)


def brief(run_id: str) -> dict[str, Any]:
    """给执行器的自包含简报：只有目标、已验证事实、当前子任务与验收条件。

    刻意不带 history / 执行器自报 / 失败轨迹——执行器可以在全新上下文开工，
    避免长上下文里错误自评被当成事实往下传。
    """
    task = _load(run_id)
    if task is None:
        return _err(run_id, "task 不存在", next_step=IOC_START, example=START_EXAMPLE)
    if task.get("state") == "done":
        return {"ok": True, "run_id": run_id, "done": True,
                "next": f"longtask(action='verify', run='{run_id}') 漂移复核"}
    idx = int(task.get("round", 0))
    plan = task.get("plan", [])
    if idx >= len(plan):
        return _err(run_id, "轮次超出计划",
                    next_step=f"longtask(action='verify', run='{run_id}') 复核")
    step = plan[idx]
    return {
        "ok": True, "run_id": run_id, "goal": task.get("goal"),
        "round": idx + 1, "total_rounds": len(plan),
        "context_rule": "本简报是唯一输入：不要依赖之前会话的执行轨迹或自报结论",
        "verified_facts": task.get("verified", {}),
        "subtask": {"id": step["id"], "title": step["title"],
                    "contract": step["contract"], "checks": step["checks"]},
        "audit_rule": "完成后交 audit；审计器只读重算 checks，自报内容不会被写进状态",
        "next": f"执行当前子任务，然后 longtask(action='audit', run='{run_id}')",
    }


def audit(run_id: str, *, report: str = "") -> dict[str, Any]:
    """审计轮次：只读重算当前子任务的验收条件，全过才推进。

    report 是执行器自报，只存 digest 留痕，不作为事实写回状态。
    """
    task = _load(run_id)
    if task is None:
        return _err(run_id, "task 不存在", next_step=IOC_START, example=START_EXAMPLE)
    if task.get("state") == "done":
        return {"ok": False, "run_id": run_id, "done": True,
                "error": "task 已完成，不能继续审计",
                "next": f"longtask(action='verify', run='{run_id}')"}
    idx = int(task.get("round", 0))
    plan = task.get("plan", [])
    if idx >= len(plan):
        return _err(run_id, "轮次超出计划",
                    next_step=f"longtask(action='verify', run='{run_id}')")
    step = plan[idx]
    results = [_eval_check(c) for c in step["checks"]]
    report_digest = C.sha256_text(report)[:12] if report else ""
    passed = all(r.get("ok") for r in results)

    if not passed:
        task.setdefault("failures", []).append({
            "round": idx + 1, "subtask": step["id"], "results": results,
            "report_digest": report_digest, "at": int(time.time())})
        _write(task)
        return {
            "ok": False, "run_id": run_id, "round": idx + 1, "subtask": step["id"],
            "error": "验收未通过，状态未推进",
            "report_trusted": False, "report_digest": report_digest,
            "results": results,
            "fix_hints": [f"按 {r['id']} 的 expected/observed 修正环境后重跑 audit；"
                          "不要改 plan 里的验收条件" for r in results if not r.get("ok")],
            "next": f"修正后 longtask(action='audit', run='{run_id}')",
        }

    # 全过：只写审计器自己重算出来的事实，执行器自报不进 verified。
    for r in results:
        task.setdefault("verified", {})[f"{step['id']}.{r['id']}"] = {
            "observed": r.get("observed"), "round": idx + 1, "at": int(time.time())}
    task.setdefault("history", []).append({
        "round": idx + 1, "subtask": step["id"], "results": results,
        "report_digest": report_digest, "report_trusted": False, "at": int(time.time())})
    task["round"] = idx + 1
    task["failures"] = [f for f in task.get("failures", []) if f.get("round") != idx + 1]
    done = task["round"] >= len(plan)
    if done:
        task["state"] = "done"
    _write(task)
    out: dict[str, Any] = {
        "ok": True, "run_id": run_id, "round": idx + 1, "subtask": step["id"],
        "verified": [r["id"] for r in results], "report_trusted": False,
        "report_digest": report_digest, "done": done,
    }
    out["next"] = (f"longtask(action='verify', run='{run_id}') 漂移复核" if done
                   else f"longtask(action='brief', run='{run_id}') 取下一轮简报")
    return out


def status(run_id: str) -> dict[str, Any]:
    task = _load(run_id)
    if task is None:
        return _err(run_id, "task 不存在", next_step=IOC_START, example=START_EXAMPLE)
    return {
        "ok": True, "run_id": run_id, "goal": task.get("goal"), "state": task.get("state"),
        "round": task.get("round"), "total_rounds": len(task.get("plan", [])),
        "verified_count": len(task.get("verified", {})),
        "last_failure": (task.get("failures") or [None])[-1],
        "next": (f"longtask(action='verify', run='{run_id}')" if task.get("state") == "done"
                 else f"longtask(action='brief', run='{run_id}')"),
    }


def verify(run_id: str) -> dict[str, Any]:
    """漂移检测：把历史审计过的条件全部只读重算，环境变了就报出来。"""
    task = _load(run_id)
    if task is None:
        return _err(run_id, "task 不存在", next_step=IOC_START, example=START_EXAMPLE)
    drift: list[dict[str, Any]] = []
    checked = 0
    for h in task.get("history", []):
        step = next((s for s in task.get("plan", []) if s["id"] == h.get("subtask")), None)
        if step is None:
            drift.append({"subtask": h.get("subtask"), "error": "计划里找不到该子任务"})
            continue
        for check in step["checks"]:
            checked += 1
            r = _eval_check(check)
            if not r.get("ok"):
                drift.append({"subtask": h.get("subtask"), "check": r["id"],
                              "expected": r.get("expected"), "observed": r.get("observed"),
                              "error": r.get("error")})
    return {
        "ok": not drift, "run_id": run_id, "state": task.get("state"),
        "checked": checked, "drift": drift,
        "boundary": "只重算计划里写死的只读验收条件；不证明游戏好玩、代码正确或产物安全",
        "next": "drift 非空时按 expected/observed 修正环境，再 verify",
    }


def _cli() -> None:
    ap = argparse.ArgumentParser(description="MEA 长任务模式：管理 - 执行 - 审计分离")
    ap.add_argument("action", choices=["start", "brief", "audit", "status", "verify"])
    ap.add_argument("--goal", help="start 用：长任务目标")
    ap.add_argument("--plan", help="start 用：计划 JSON 字符串或 @文件路径")
    ap.add_argument("--run", help="run_id")
    ap.add_argument("--report", default="", help="audit 用：执行器自报（只留 digest，不当事实）")
    args = ap.parse_args()

    if args.action == "start":
        plan_text = args.plan or ""
        if plan_text.startswith("@"):
            plan_text = Path(plan_text[1:]).read_text(encoding="utf-8")
        try:
            plan = json.loads(plan_text) if plan_text else None
        except ValueError as e:
            r = _err("", f"plan 不是合法 JSON: {e}",
                     next_step=IOC_START + "；plan 用 JSON 数组", example=START_EXAMPLE)
        else:
            r = start(args.goal or "", plan=plan)
    elif args.action == "brief":
        r = brief(args.run or "")
    elif args.action == "audit":
        r = audit(args.run or "", report=args.report)
    elif args.action == "status":
        r = status(args.run or "")
    else:
        r = verify(args.run or "")
    print(json.dumps(r, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _cli()
