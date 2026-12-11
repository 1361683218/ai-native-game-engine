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
import os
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

# 卡住判定（照 opencode 的外循环纪律）：同一子任务连续多次验收失败、且失败的
# 环境事实完全一样，说明执行器在原地打转——继续跑只是烧 token。连续 3 次就暂停，
# 交给人判断是 plan 定错了还是环境有问题。
STALL_LIMIT = 3

# 等待机制：watcher 是纯程序，不调模型、不发 token，只盯环境状态。
# 条件不满足就不唤醒执行器——让 Agent 干等是纯烧钱。
# 与 checks 的区别：wait 是"能不能开始"（前置），checks 是"做完没有"（验收）。
WAIT_KINDS = ("file_exists", "file_missing", "file_stable", "text_appears", "process_gone")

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


def _fail_fingerprint(results: list[dict[str, Any]]) -> str:
    """失败指纹：只认审计器自己重算出来的环境事实。

    只取失败项的 (check id, observed)。执行器自报不参与——否则执行器换种说法
    就能伪装成"新问题"，卡住判定就永远不触发。
    """
    failed = sorted((r.get("id", ""), json.dumps(r.get("observed"), ensure_ascii=False,
                                                 sort_keys=True))
                    for r in results if not r.get("ok"))
    return C.sha256_text(json.dumps(failed, ensure_ascii=False))[:12]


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


def _eval_wait(wait: dict[str, Any]) -> dict[str, Any]:
    """只读判定一条等待条件。满足即 ready，可以唤醒执行器。

    全部是环境事实判定，不调模型、不发 token、不改任何东西。
    """
    kind = wait.get("kind")
    out: dict[str, Any] = {"id": wait.get("id", ""), "kind": kind, "ok": False,
                           "trusted": "read-only environment fact"}
    if kind == "process_gone":
        # 探测进程存活不产生副作用：signal 0 只做存在性检查。
        try:
            pid = int(wait.get("pid", 0))
        except (TypeError, ValueError):
            out["error"] = "pid 必须是整数"
            return out
        if pid <= 0:
            out["error"] = "pid 必须是正整数"
            return out
        try:
            os.kill(pid, 0)
            out.update(expected="进程已退出", observed=f"pid {pid} 仍在运行", ok=False)
        except ProcessLookupError:
            out.update(expected="进程已退出", observed=f"pid {pid} 已不存在", ok=True)
        except PermissionError:
            # 进程存在但不属于当前用户——算仍在运行，不能误判成已退出。
            out.update(expected="进程已退出", observed=f"pid {pid} 存在（无权限探测）", ok=False)
        except OSError as exc:
            out["error"] = f"OSError: {exc}"
        return out

    path = _safe_path(wait.get("path"))
    if path is None:
        out["error"] = "path 必须是仓库内相对路径，拒绝绝对路径与 .."
        return out
    try:
        if kind == "file_exists":
            out.update(expected="文件存在", observed=path.exists(), ok=path.exists())
        elif kind == "file_missing":
            out.update(expected="文件不存在", observed=not path.exists(),
                       ok=not path.exists())
        elif kind == "file_stable":
            # 单次只读可判定：文件已存在、非空、且 quiet_seconds 秒内没被写过。
            # 边界：判断不了"恰好停了 N 秒但还在写"，只能判"已经安静了 N 秒"。
            quiet = float(wait.get("quiet_seconds", 5))
            if not path.exists():
                out.update(expected=f"文件存在且 {quiet}s 未变动", observed="文件不存在", ok=False)
            else:
                st = path.stat()
                idle = time.time() - st.st_mtime
                ready = st.st_size > 0 and idle >= quiet
                out.update(expected=f"非空且 {quiet}s 未变动",
                           observed=f"{st.st_size} 字节，{idle:.1f}s 未变动", ok=ready)
        elif kind == "text_appears":
            needle = wait.get("text")
            if not path.exists():
                out.update(expected=needle, observed="文件不存在", ok=False)
            else:
                text = path.read_text(encoding="utf-8", errors="ignore")
                hit = bool(needle and needle in text)
                out.update(expected=needle, observed=hit, ok=hit)
        else:
            out["error"] = f"未知等待类型: {kind}（可用 {', '.join(WAIT_KINDS)}）"
    except (OSError, ValueError, TypeError) as exc:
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

        # wait 可选：前置等待条件，watcher 只读判定，不满足就不唤醒执行器。
        waits = step.get("wait")
        clean_waits: list[dict[str, Any]] = []
        if waits is not None:
            if not isinstance(waits, list):
                errors.append(f"{sid} wait 必须是数组")
            else:
                wids: set[str] = set()
                for j, w in enumerate(waits):
                    if not isinstance(w, dict):
                        errors.append(f"{sid}.wait[{j}] 不是对象")
                        continue
                    wid = str(w.get("id", f"w{j + 1}"))
                    if wid in wids:
                        errors.append(f"{sid} 等待条件 id 重复: {wid}")
                    wids.add(wid)
                    if w.get("kind") not in WAIT_KINDS:
                        errors.append(f"{sid}.{wid} 等待 kind 非法: {w.get('kind')}"
                                      f"（可用 {', '.join(WAIT_KINDS)}）")
                    # process_gone 看 pid，其余都要仓库内相对路径。
                    if w.get("kind") != "process_gone" and _safe_path(w.get("path")) is None:
                        errors.append(f"{sid}.{wid} path 必须是仓库内相对路径")
                    clean_waits.append(w)

        clean.append({"id": sid, "title": str(step.get("title", sid)),
                      "contract": str(step.get("contract", "")), "checks": checks,
                      "wait": clean_waits})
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
    b = brief(rid)
    if b.get("ok"):
        return b
    # 任务已建成功，只是前置等待条件还没到——不能报成"建任务失败"。
    if b.get("ready") is False:
        return {"ok": True, "run_id": rid, "created": True, "ready": False,
                "goal": goal.strip(), "total_rounds": len(clean),
                "waiting_on": b.get("waiting_on", []),
                "note": "任务已创建；前置等待条件未满足，执行器暂不唤醒",
                "next": f"longtask(action='wait', run='{rid}') 盯条件，"
                        f"ready=true 再 longtask(action='brief', run='{rid}')"}
    return b


def wait(run_id: str) -> dict[str, Any]:
    """watcher：只读判定当前子任务的前置等待条件，不调模型、不发 token。

    ready=False 时不该唤醒执行器——让它干等是纯烧 token。
    本函数不改任何状态，可以被外部反复调用（轮询也零 token 成本）。
    """
    task = _load(run_id)
    if task is None:
        return _err(run_id, "task 不存在", next_step=IOC_START, example=START_EXAMPLE)
    if task.get("state") == "stalled":
        return _stalled_err(run_id, task)
    idx = int(task.get("round", 0))
    plan = task.get("plan", [])
    if idx >= len(plan):
        return {"ok": True, "run_id": run_id, "ready": True, "done": True,
                "next": f"longtask(action='verify', run='{run_id}')"}
    step = plan[idx]
    waits = step.get("wait") or []
    if not waits:
        return {"ok": True, "run_id": run_id, "ready": True, "round": idx + 1,
                "subtask": step["id"], "waiting_on": [],
                "note": "该子任务没有前置等待条件，可直接开工",
                "next": f"longtask(action='brief', run='{run_id}')"}
    results = [_eval_wait(w) for w in waits]
    pending = [r for r in results if not r.get("ok")]
    ready = not pending
    return {
        "ok": True, "run_id": run_id, "ready": ready,
        "round": idx + 1, "subtask": step["id"],
        "results": results,
        "waiting_on": [{"id": r["id"], "kind": r["kind"],
                        "observed": r.get("observed"), "error": r.get("error")}
                       for r in pending],
        "cost": "只读环境判定，0 token",
        "next": (f"longtask(action='brief', run='{run_id}') 条件已满足，可以唤醒执行器"
                 if ready else
                 f"还别唤醒执行器；等条件满足后再 longtask(action='wait', run='{run_id}')"),
    }


def brief(run_id: str) -> dict[str, Any]:
    """给执行器的自包含简报：只有目标、已验证事实、当前子任务与验收条件。

    刻意不带 history / 执行器自报 / 失败轨迹——执行器可以在全新上下文开工，
    避免长上下文里错误自评被当成事实往下传。
    """
    task = _load(run_id)
    if task is None:
        return _err(run_id, "task 不存在", next_step=IOC_START, example=START_EXAMPLE)
    if task.get("state") == "stalled":
        return _stalled_err(run_id, task)
    if task.get("state") == "done":
        return {"ok": True, "run_id": run_id, "done": True,
                "next": f"longtask(action='verify', run='{run_id}') 漂移复核"}
    idx = int(task.get("round", 0))
    plan = task.get("plan", [])
    if idx >= len(plan):
        return _err(run_id, "轮次超出计划",
                    next_step=f"longtask(action='verify', run='{run_id}') 复核")
    step = plan[idx]

    # 前置等待条件没满足就不发简报——简报是给执行器看的，条件没到就发等于让
    # 它对着没准备好的环境开工，纯烧 token。
    waits = step.get("wait") or []
    if waits:
        pending = [r for r in (_eval_wait(w) for w in waits) if not r.get("ok")]
        if pending:
            return {
                "ok": False, "run_id": run_id, "ready": False,
                "round": idx + 1, "subtask": step["id"],
                "error": "前置等待条件未满足，不唤醒执行器",
                "waiting_on": [{"id": r["id"], "kind": r["kind"],
                                "observed": r.get("observed"), "error": r.get("error")}
                               for r in pending],
                "cost": "只读环境判定，0 token",
                "next": f"等条件满足后 longtask(action='wait', run='{run_id}')，"
                        f"ready=true 再 longtask(action='brief', run='{run_id}')",
            }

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


def _stalled_err(run_id: str, task: dict[str, Any]) -> dict[str, Any]:
    """已暂停的任务不该再被驱动——要继续必须人工 resume 并说明理由。"""
    stall = task.get("stall", {})
    return {
        "ok": False, "run_id": run_id, "stalled": True,
        "error": "任务已因连续同样失败而暂停，不能继续审计",
        "stall": {"count": stall.get("count"), "limit": STALL_LIMIT,
                  "fingerprint": stall.get("fingerprint"),
                  "rounds": stall.get("rounds", [])},
        "next": (f"先查清是 plan 定错了还是环境有问题：longtask(action='status', run='{run_id}')；"
                 f"确认后 longtask(action='resume', run='{run_id}', reason='<为什么现在能继续>')"),
    }


def audit(run_id: str, *, report: str = "") -> dict[str, Any]:
    """审计轮次：只读重算当前子任务的验收条件，全过才推进。

    report 是执行器自报，只存 digest 留痕，不作为事实写回状态。
    """
    task = _load(run_id)
    if task is None:
        return _err(run_id, "task 不存在", next_step=IOC_START, example=START_EXAMPLE)
    if task.get("state") == "stalled":
        return _stalled_err(run_id, task)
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
        fp = _fail_fingerprint(results)
        stall = task.setdefault("stall", {"count": 0, "fingerprint": "", "rounds": []})
        # 指纹相同 = 环境事实一点没变 = 执行器在原地打转。
        if stall.get("fingerprint") == fp:
            stall["count"] = int(stall.get("count", 0)) + 1
        else:
            stall["fingerprint"] = fp
            stall["count"] = 1
        stall.setdefault("rounds", []).append(idx + 1)
        stalled = stall["count"] >= STALL_LIMIT
        task.setdefault("failures", []).append({
            "round": idx + 1, "subtask": step["id"], "results": results,
            "report_digest": report_digest, "fingerprint": fp, "at": int(time.time())})
        if stalled:
            task["state"] = "stalled"
        _write(task)

        out = {
            "ok": False, "run_id": run_id, "round": idx + 1, "subtask": step["id"],
            "error": "验收未通过，状态未推进",
            "report_trusted": False, "report_digest": report_digest,
            "results": results,
            "stall": {"count": stall["count"], "limit": STALL_LIMIT,
                      "fingerprint": fp, "stalled": stalled},
            "fix_hints": [f"按 {r['id']} 的 expected/observed 修正环境后重跑 audit；"
                          "不要改 plan 里的验收条件" for r in results if not r.get("ok")],
        }
        if stalled:
            out["error"] = (f"连续 {stall['count']} 次验收失败且环境事实完全相同，"
                            "已暂停——继续跑只是烧 token")
            out["next"] = (f"先查清是 plan 定错了还是环境有问题："
                           f"longtask(action='status', run='{run_id}')；"
                           f"确认后 longtask(action='resume', run='{run_id}', "
                           f"reason='<为什么现在能继续>')")
        else:
            out["next"] = (f"修正后 longtask(action='audit', run='{run_id}')"
                           f"（同样失败再 {STALL_LIMIT - stall['count']} 次会暂停）")
        return out

    # 全过：只写审计器自己重算出来的事实，执行器自报不进 verified。
    for r in results:
        task.setdefault("verified", {})[f"{step['id']}.{r['id']}"] = {
            "observed": r.get("observed"), "round": idx + 1, "at": int(time.time())}
    task.setdefault("history", []).append({
        "round": idx + 1, "subtask": step["id"], "results": results,
        "report_digest": report_digest, "report_trusted": False, "at": int(time.time())})
    task["round"] = idx + 1
    task["failures"] = [f for f in task.get("failures", []) if f.get("round") != idx + 1]
    # 推进成功就清空卡住计数——卡住是针对"当前这一轮反复失败"，不是历史总账。
    task.pop("stall", None)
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
    state = task.get("state")
    out: dict[str, Any] = {
        "ok": True, "run_id": run_id, "goal": task.get("goal"), "state": state,
        "round": task.get("round"), "total_rounds": len(task.get("plan", [])),
        "verified_count": len(task.get("verified", {})),
        "last_failure": (task.get("failures") or [None])[-1],
    }
    if task.get("stall"):
        out["stall"] = task["stall"]
    if state == "stalled":
        out["next"] = (f"已暂停；查清原因后 longtask(action='resume', run='{run_id}', "
                       f"reason='<为什么现在能继续>')")
    elif state == "done":
        out["next"] = f"longtask(action='verify', run='{run_id}')"
    else:
        out["next"] = f"longtask(action='brief', run='{run_id}')"
    return out


def resume(run_id: str, *, reason: str = "") -> dict[str, Any]:
    """人工解除卡住。必须写理由——理由会留痕，避免无脑点继续。

    resume 只清卡住计数，不改任何验收条件，也不替执行器补任何事实。
    """
    task = _load(run_id)
    if task is None:
        return _err(run_id, "task 不存在", next_step=IOC_START, example=START_EXAMPLE)
    if task.get("state") != "stalled":
        return _err(run_id, f"任务没有处于暂停状态（当前 {task.get('state')}）",
                    next_step=f"longtask(action='status', run='{run_id}')")
    if not reason.strip():
        return _err(run_id, "resume 必须写 reason",
                    next_step=f"longtask(action='resume', run='{run_id}', "
                              f"reason='<为什么现在能继续：改了 plan / 修了环境 / 确认是误判>')")
    task.setdefault("resumes", []).append({
        "reason": reason.strip(), "stall": task.get("stall"), "at": int(time.time())})
    task.pop("stall", None)
    task["state"] = "active"
    _write(task)
    return {"ok": True, "run_id": run_id, "state": "active",
            "resumed_reason": reason.strip(),
            "note": "卡住计数已清空；验收条件未改，审计照旧只读重算",
            "next": f"longtask(action='brief', run='{run_id}') 重新取简报"}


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
    ap.add_argument("action", choices=["start", "brief", "audit", "status", "verify",
                                      "resume", "wait"])
    ap.add_argument("--goal", help="start 用：长任务目标")
    ap.add_argument("--plan", help="start 用：计划 JSON 字符串或 @文件路径")
    ap.add_argument("--run", help="run_id")
    ap.add_argument("--report", default="", help="audit 用：执行器自报（只留 digest，不当事实）")
    ap.add_argument("--reason", default="", help="resume 用：为什么现在能继续（必填）")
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
    elif args.action == "resume":
        r = resume(args.run or "", reason=args.reason)
    elif args.action == "wait":
        r = wait(args.run or "")
    else:
        r = verify(args.run or "")
    print(json.dumps(r, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _cli()
