#!/usr/bin/env python3
"""AGX 一键验收 —— 一条命令跑完全部质量门禁，输出 JSON + 人类摘要 + 可选 HTML 报告。

八道门禁：Rust 单测 / Python 套件 / 正式考试（参考答案）/ 裸考生答案（18 份证据资产）/
独立考生答案回归 / 渲染基线 / 文档门禁 / 全量 .agx 样例。

背景：每轮开发后都要手敲多条回归命令，容易漏跑、结果散落。这个工具把它们固化成
一道门禁，任何人（包括未来的我）一条命令就能判断系统健康。

考生答案门禁用基线快照：首次记录每份考生答案的 grade/score，之后只在状态退化
时报警——参考答案全绿是"作者自评"，考生答案稳定才是系统真正有效的证据。

用法（推荐先跑分级，别动不动全量——全量会构建两个 release 二进制 + 渲染 20 题，很重）：
  python3 tools/verify_all.py --only docs                  # 0.2s，纯文本检查
  python3 tools/verify_all.py --only rust                  # 2.5s，Rust 单测
  python3 tools/verify_all.py --only rust,python,docs      # 轻量全自检，不构建、不渲染
  python3 tools/verify_all.py --only render                # 只跑渲染基线（按需构建 native-engine）
  python3 tools/verify_all.py --only exam                  # 只跑考试（按需构建 agxc）
  python3 tools/verify_all.py --html                       # 全量 + HTML 报告（重，机器吃紧时别跑）
  python3 tools/verify_all.py --quick                      # 全量但跳过渲染基线
  python3 tools/verify_all.py --json out.json              # 指定 JSON 输出路径
  python3 tools/verify_all.py --reset-candidate-baseline   # 显式重建考生基线（会接受当前状态）

--only 时只构建该门禁真正需要的二进制；不带 --only 保持旧的全量行为。
开发环境机器吃紧时，永远先跑 --only rust,python,docs，确认后再单独跑 render/exam。

退出码：全绿 0，任一门禁失败 1（可直接接 CI）。
"""
from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "tests" / "game_exam" / "results"
DEFAULT_JSON = RESULTS / "verify_all.json"
DEFAULT_HTML = ROOT / "output" / "verify_report.html"


def run(cmd: list[str], *, timeout: int = 300, env=None) -> tuple[int, str]:
    """执行命令，返回 (returncode, 合并输出)。超时不崩，记为失败。"""
    try:
        p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                           timeout=timeout, env=env)
        return p.returncode, (p.stdout + p.stderr).strip()
    except subprocess.TimeoutExpired as e:
        return 124, f"超时 {timeout}s: {(e.stdout or b'')[:200]}"
    except OSError as e:
        return 125, f"执行失败: {e}"


# ---------- 七道门禁 ----------

def gate_rust() -> dict:
    # v2.2: 从 --lib 升到全量 cargo test。之前 bin 目标里的测试根本没被跑到——
    # renderer.rs 的 Scene 初始化漏了 runtime_eye/runtime_target 两个字段，
    # 7 道门禁全绿却藏了一个 cargo test 编译失败。同时汇总所有目标的 result，
    # 避免只取第一行导致后面的 bin 失败被吞掉。
    rc, out = run(["cargo", "test", "--workspace"])
    sums = re.findall(r"test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed", out)
    passed = sum(int(a) for a, _ in sums)
    failed = sum(int(b) for _, b in sums) if sums else (0 if rc == 0 else 1)
    return {"name": "Rust 单元测试", "ok": rc == 0,
            "detail": f"{passed} passed / {failed} failed", "raw": out[-400:]}


def gate_python_suites() -> dict:
    tests = sorted(ROOT.glob("tests/test_*.py"))
    failures = []
    total = 0
    for t in tests:
        rc, out = run([sys.executable, str(t)])
        total += 1
        if rc != 0 or re.search(r"FAILED|ERROR|Traceback", out):
            failures.append(f"{t.name}: {out.splitlines()[-1][:120] if out else '无输出'}")
    return {"name": f"Python 测试套件（{total} 文件）", "ok": not failures,
            "detail": "全部通过" if not failures else f"{len(failures)} 个失败: " + "; ".join(failures[:3]),
            "raw": "\n".join(failures[:8])}


# v2.3: 显式期望值。原来只判断 "通过数 == 总数"，删掉一整道题或几条断言后
# 会变成 17/17、200/200 照样全绿——退化被自己的分母掩盖。加题/加断言时
# 必须显式改这里，把"缩水"从静默变成一次有意的提交。
EXPECTED_GAMES = 20
EXPECTED_MIN_CHECKPOINTS = 235
# 裸考生样板与正式题数同步（v3.2 压轴两题已实测）。教学中允许暂时少于全题，
# 但低于此下限即视为证据资产丢失。
EXPECTED_BARE_ANSWERS = 20


def gate_exam() -> dict:
    rc, out = run([sys.executable, "tools/grade_exam.py"])
    m = re.search(r"总计: (\d+)/(\d+) 通过, 检查点 (\d+)/(\d+)", out)
    if m:
        detail = f"题目 {m.group(1)}/{m.group(2)} · 检查点 {m.group(3)}/{m.group(4)}"
        games_ok = int(m.group(1)) == EXPECTED_GAMES and int(m.group(2)) == EXPECTED_GAMES
        points_ok = int(m.group(3)) == int(m.group(4)) and int(m.group(3)) >= EXPECTED_MIN_CHECKPOINTS
        problems = []
        if not games_ok:
            problems.append(f"题数应为 {EXPECTED_GAMES}")
        if not points_ok:
            problems.append(f"检查点应相等且 ≥ {EXPECTED_MIN_CHECKPOINTS}")
        if problems:
            detail += "（" + "；".join(problems) + "）"
        ok = games_ok and points_ok and rc == 0
    else:
        detail = out.splitlines()[-1][:120] if out else "无输出"
        ok = False
    result = {"name": f"正式考试（{EXPECTED_GAMES} 题）", "ok": ok, "detail": detail, "raw": out[-400:]}
    # 附带机器可读的逐题结果，供 HTML 报告渲染
    latest = RESULTS / "latest.json"
    if latest.exists():
        try:
            data = json.loads(latest.read_text(encoding="utf-8"))
            result["games"] = data.get("results", [])
            result["score"] = data.get("score", "")
        except (json.JSONDecodeError, OSError):
            pass
    return result


# v2.4: 基线条目数下限。render_baseline.py --check 只遍历当前 CASES，
# 从 CASES 里删掉一个场景、基线留着旧条目，照样"全部一致"。
EXPECTED_RENDER_CASES = 15


def gate_render_baseline(baseline_path=None) -> dict:
    bp = Path(baseline_path) if baseline_path else ROOT / "tests" / "render_baseline.json"
    if not bp.exists():
        return {"name": "渲染基线", "ok": False,
                "detail": f"基线文件丢失: {bp}", "raw": ""}
    try:
        data = json.loads(bp.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        return {"name": "渲染基线", "ok": False, "detail": f"基线不可读: {e}", "raw": ""}
    if len(data) < EXPECTED_RENDER_CASES:
        return {"name": "渲染基线", "ok": False,
                "detail": f"基线场景缩水: {len(data)} < {EXPECTED_RENDER_CASES}", "raw": ""}

    rc, out = run([sys.executable, "tools/render_baseline.py", "--check"])
    ok = rc == 0 and "全部渲染结果与基线一致" in out
    return {"name": "渲染基线", "ok": ok,
            "detail": "全部渲染结果与基线一致" if ok else (out.splitlines()[-1][:120] if out else "无输出"),
            "raw": out[-400:]}


def gate_docs() -> dict:
    # 两项文档门禁：代码块实编（文档示例不撒谎）+ 路线图债（待办声明跟上实现）。
    rc, out = run([sys.executable, "tools/check_docs.py"])
    m = re.search(r"文档代码块自检: (\d+)/(\d+) 通过", out)
    detail = m.group(0) if m else (out.splitlines()[-1][:120] if out else "无输出")
    rc2, out2 = run([sys.executable, "tools/check_roadmap.py"])
    m2 = re.search(r"路线图债自检: (\d+)/(\d+) 文档无过时声明", out2)
    detail2 = m2.group(0) if m2 else (out2.splitlines()[-1][:120] if out2 else "无输出")
    return {"name": "文档门禁（代码块 + 路线图债）",
            "ok": rc == 0 and rc2 == 0,
            "detail": f"{detail}；{detail2}",
            "raw": (out + "\n" + out2)[-500:]}


def gate_samples() -> dict:
    """全量 .agx 样例跑 VM（排除幻觉用例——它们本就该报错；排除考生答案——非交付物）。"""
    agxc = ROOT / "target" / "release" / "agxc"
    if not agxc.exists():
        return {"name": "全量 .agx 样例", "ok": False, "detail": "agxc 不存在，先 cargo build", "raw": ""}
    files = [p for p in ROOT.rglob("*.agx")
             if "hallucination" not in str(p) and "candidate_answers" not in str(p)
             and "bare_answers" not in str(p)]
    bad = []
    for p in files:
        rc, out = run([str(agxc), "--vm", str(p), "--frames", "1", "--dt", "0.1"], timeout=30)
        try:
            ok = json.loads(out).get("ok") is True
        except json.JSONDecodeError:
            ok = False
        if not ok:
            bad.append(p.relative_to(ROOT).as_posix())
    return {"name": f"全量 .agx 样例（{len(files)} 文件）", "ok": not bad,
            "detail": "全部通过" if not bad else f"{len(bad)} 个失败: {', '.join(bad[:5])}",
            "raw": "\n".join(bad[:10])}


def gate_candidates(candidate_dir=None, baseline_path=None, reset_baseline: bool = False) -> dict:
    """独立考生答案回归 —— 与参考答案互补的真实验证。

    参考答案是"作者自己写自己评"；考生答案是隔离考场里 AI 只凭文档写的。
    这两类答案都该保持稳定。用基线快照记录每份的 grade/score，
    状态退化（PASS→PARTIAL/FAIL、分数下降）才报警——已知的考生解法缺陷
    留在基线里，不阻塞 CI，但一旦评分器/引擎漂移导致新退化会立刻暴露。
    """
    import grade_exam as ge
    candidates = Path(candidate_dir) if candidate_dir else ROOT / "tests" / "game_exam" / "candidate_answers"
    baseline_path = (Path(baseline_path) if baseline_path
                     else RESULTS / "candidate_baseline.json")
    if not candidates.exists():
        return {"name": "考生答案回归", "ok": True, "detail": "无考生答案目录，跳过", "raw": "", "seconds": 0.0}

    current = {}
    for p in sorted(candidates.glob("*.agx")):
        name = p.stem
        if name not in ge.GAMES:
            # 变体副本（_v2 / _naked）：没有对应题目，只确认能编译
            rc, out = run([str(ROOT / "target/release/agxc"), str(p)], timeout=30)
            try:
                compiled_ok = json.loads(out).get("ok") is True
            except json.JSONDecodeError:
                compiled_ok = False
            current[name] = {"grade": "COMPILE_OK" if compiled_ok else "COMPILE_FAIL",
                             "score": None, "variant": True}
            continue
        try:
            r = ge.grade_game(name, p)
            current[name] = {"grade": r["grade"], "score": r["score"], "max": r["max"]}
        except Exception as e:
            current[name] = {"grade": "ERROR", "score": None, "error": str(e)[:120]}

    # v2.4: 基线丢失不再静默重建。原来文件一没就用"当前状态"重新建基线，
    # 退化也被一起洗白；重建必须是显式的 --reset-candidate-baseline。
    if not baseline_path.exists():
        if not reset_baseline:
            return {"name": "考生答案回归", "ok": False,
                    "detail": f"基线丢失: {baseline_path} —— 拒绝静默重建（用 --reset-candidate-baseline 显式重建）",
                    "raw": "", "candidates": current}
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"name": f"考生答案回归（{len(current)} 份，已建基线）", "ok": True,
                "detail": "显式重建基线: " + ", ".join(f"{k}={v['grade']}" for k, v in current.items()),
                "raw": "", "candidates": current}

    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    rank = {"PASS": 3, "COMPILE_OK": 3, "PARTIAL": 2, "FAIL": 1, "COMPILE_FAIL": 0, "ERROR": 0}
    regressions = []
    for name, now in current.items():
        was = baseline.get(name)
        if was is None:
            continue  # 新增考生答案：信息，不算回归
        if rank.get(now["grade"], 0) < rank.get(was["grade"], 0):
            regressions.append(f"{name}: {was['grade']} → {now['grade']}")
        elif isinstance(now["score"], int) and isinstance(was.get("score"), int) and now["score"] < was["score"]:
            regressions.append(f"{name}: {was['score']} → {now['score']} 分")

    # v2.3: 原逻辑只遍历 current，基线里有但目录里被删/改名的答案会静默消失，
    # 通过率反而变好看（10/11 → 9/10）。缺失同样算退化。
    for name in baseline:
        if name not in current:
            regressions.append(
                f"{name}: 考生答案文件消失（基线 {baseline[name].get('grade', '?')}）")

    passing = sum(1 for v in current.values() if v["grade"] in ("PASS", "COMPILE_OK"))
    detail = (f"{passing}/{len(current)} 份通过（基线比对无退化）" if not regressions
              else f"{len(regressions)} 份退化: " + "; ".join(regressions[:4]))
    return {"name": f"考生答案回归（{len(current)} 份）", "ok": not regressions,
            "detail": detail, "raw": "\n".join(regressions[:8]),
            "candidates": current, "regressions": regressions}


def gate_bare_answers(answer_dir=None) -> dict:
    """裸考生答案门禁 —— 18 份只凭 BRIEF+brief+语言文档写出的答案必须全 PASS。

    与 gate_candidates 的区别：考生副本用基线快照（允许已知 PARTIAL），
    这批是"证明新人能全过"的证据资产，任何一份退化都直接失败。
    """
    import grade_exam as ge
    d = Path(answer_dir) if answer_dir else ROOT / "tests" / "game_exam" / "bare_answers"
    if not d.exists():
        return {"name": "裸考生答案", "ok": False, "detail": "裸考生答案目录丢失", "raw": ""}
    files = sorted(d.glob("*.agx"))
    if len(files) < EXPECTED_BARE_ANSWERS:
        return {"name": f"裸考生答案（{len(files)} 份）", "ok": False,
                "detail": f"答案数缩水 {len(files)} < {EXPECTED_BARE_ANSWERS}", "raw": ""}
    bad = []
    for p in files:
        name = p.stem
        if name not in ge.GAMES:
            bad.append(f"{name}: 未知题名")
            continue
        try:
            r = ge.grade_game(name, p)
            if r.get("grade") != "PASS":
                bad.append(f"{name}: {r.get('grade')} {r.get('score')}/{r.get('max')}")
        except Exception as e:
            bad.append(f"{name}: 评分异常 {str(e)[:60]}")
    return {"name": f"裸考生答案（{len(files)} 份）", "ok": not bad,
            "detail": f"{len(files)}/{len(files)} 全 PASS（只凭文档写出）" if not bad
                      else f"{len(bad)} 份退化: " + "; ".join(bad[:5]),
            "raw": "\n".join(bad[:10])}


GATES = [
    ("rust", gate_rust),
    ("python", gate_python_suites),
    ("exam", gate_exam),
    ("bare", gate_bare_answers),
    ("candidates", gate_candidates),
    ("render", gate_render_baseline),
    ("docs", gate_docs),
    ("samples", gate_samples),
]


def verify(quick: bool = False, reset_candidate_baseline: bool = False,
           only: set[str] | None = None) -> dict:
    gates = []
    for key, fn in GATES:
        # --only：只跑指定门禁，其余不执行（避免全量叠加载荷）
        if only is not None and key not in only:
            continue
        if quick and key == "render":
            gates.append({"key": key, "name": "渲染基线", "ok": True,
                          "detail": "跳过（--quick）", "raw": "", "skipped": True,
                          "seconds": 0.0})
            continue
        t0 = time.time()
        g = fn(reset_baseline=reset_candidate_baseline) if key == "candidates" else fn()
        g["key"] = key
        g["seconds"] = round(time.time() - t0, 2)
        gates.append(g)
    passed = sum(1 for g in gates if g["ok"])
    return {
        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
        "all_ok": all(g["ok"] for g in gates),
        "passed_gates": passed,
        "total_gates": len(gates),
        "gates": gates,
    }


# ---------- 输出 ----------

def print_summary(report: dict) -> None:
    print(f"\nAGX 一键验收 · {report['timestamp']}")
    print("=" * 60)
    for g in report["gates"]:
        tag = "SKIP" if g.get("skipped") else ("PASS" if g["ok"] else "FAIL")
        print(f"  [{tag}] {g['name']:<28} {g['seconds']:>6.2f}s  {g['detail'][:70]}")
    total = sum(g["seconds"] for g in report["gates"])
    print("=" * 60)
    verdict = "✓ 全部通过" if report["all_ok"] else "✗ 存在失败"
    print(f"  {verdict}  {report['passed_gates']}/{report['total_gates']} 门禁  总耗时 {total:.1f}s\n")


def render_html(report: dict, out: Path) -> None:
    """单文件 HTML 报告——浅色主题，无外部依赖，可直接预览或分享。"""
    exam = next((g for g in report["gates"] if g["key"] == "exam"), {})
    games = exam.get("games", [])
    cards = []
    for g in games:
        ok = g.get("grade") == "PASS"
        checks = g.get("checks", [])
        bad = [c for c in checks if not c["ok"]]
        rows = "".join(
            f'<li class="{"ok" if c["ok"] else "bad"}">{html.escape(c["desc"])}'
            + (f' <span class="dim">{html.escape(str(c.get("detail", ""))[:90])}</span>' if c.get("detail") else "")
            + "</li>" for c in checks[:14])
        cards.append(f'''
        <div class="card">
          <div class="card-head"><span class="dot {'green' if ok else 'red'}"></span>
            <b>{html.escape(g.get("game", ""))}</b><span class="score">{g.get("score",0)}/{g.get("max",0)}</span></div>
          <ul>{rows}</ul>
          {f'<p class="why">失败: {html.escape("; ".join(c["desc"] for c in bad))}</p>' if bad else ''}
        </div>''')
    gate_rows = "".join(
        f'<tr><td>{"跳过" if g.get("skipped") else ("通过" if g["ok"] else "失败")}</td>'
        f'<td>{html.escape(g["name"])}</td><td>{html.escape(g["detail"][:110])}</td>'
        f'<td class="num">{g["seconds"]:.2f}s</td></tr>'
        for g in report["gates"])
    verdict = "全部通过" if report["all_ok"] else "存在失败"
    vc = "green" if report["all_ok"] else "red"
    doc = f'''<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AGX 验收报告 · {html.escape(report["timestamp"])}</title>
<style>
:root {{ --bg:#f7f8fa; --card:#fff; --ink:#1f2329; --dim:#8a9099; --line:#e5e8ec; --green:#1a9d5a; --red:#d13b3b; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; padding:32px; background:var(--bg); color:var(--ink);
       font:14px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Segoe UI",sans-serif; }}
.wrap {{ max-width:1180px; margin:0 auto; }}
h1 {{ font-size:26px; margin:0 0 4px; }}
.sub {{ color:var(--dim); margin-bottom:24px; }}
.verdict {{ display:inline-flex; align-items:center; gap:8px; padding:8px 16px; border-radius:8px;
           background:var(--card); border:1px solid var(--line); font-weight:600; margin-bottom:24px; }}
.dot {{ width:9px; height:9px; border-radius:50%; display:inline-block; }}
.green {{ background:var(--green); }} .red {{ background:var(--red); }}
table {{ width:100%; border-collapse:collapse; background:var(--card); border-radius:10px;
        overflow:hidden; border:1px solid var(--line); margin-bottom:28px; }}
th,td {{ text-align:left; padding:10px 14px; border-bottom:1px solid var(--line); }}
th {{ background:#f0f2f5; font-weight:600; color:#555; }}
tr:last-child td {{ border-bottom:none; }}
.num {{ text-align:right; color:var(--dim); font-variant-numeric:tabular-nums; }}
h2 {{ font-size:18px; margin:0 0 14px; }}
.grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(340px,1fr)); gap:14px; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:14px 16px; }}
.card-head {{ display:flex; align-items:center; gap:9px; margin-bottom:8px; }}
.card-head b {{ font-size:15px; }}
.score {{ margin-left:auto; color:var(--dim); font-variant-numeric:tabular-nums; }}
ul {{ list-style:none; padding:0; margin:0; font-size:12.5px; }}
li {{ padding:2px 0 2px 14px; position:relative; }}
li::before {{ content:"·"; position:absolute; left:2px; font-weight:bold; }}
li.ok::before {{ color:var(--green); }} li.bad::before {{ color:var(--red); }}
.dim {{ color:var(--dim); }}
.why {{ margin:8px 0 0; color:var(--red); font-size:12px; }}
footer {{ margin-top:28px; color:var(--dim); font-size:12px; }}
</style></head><body><div class="wrap">
<h1>AGX 一键验收报告</h1>
<div class="sub">{html.escape(report["timestamp"])} · {report["passed_gates"]}/{report["total_gates"]} 道门禁 · 考试 {html.escape(exam.get("score",""))}</div>
<div class="verdict"><span class="dot {vc}"></span>{verdict}</div>
<h2>门禁状态</h2>
<table><thead><tr><th>结果</th><th>门禁</th><th>详情</th><th>耗时</th></tr></thead>
<tbody>{gate_rows}</tbody></table>
<h2>逐题检查结果</h2>
<div class="grid">{''.join(cards)}</div>
<footer>由 tools/verify_all.py 生成 · 与评分器同源（grade_exam.py）</footer>
</div></body></html>'''
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="AGX 一键验收")
    ap.add_argument("--html", action="store_true", help="生成单文件 HTML 报告")
    ap.add_argument("--quick", action="store_true", help="跳过渲染基线")
    ap.add_argument("--only", default="", metavar="GATE[,GATE...]",
                    help="只跑指定门禁（rust/python/exam/bare/candidates/render/docs/samples），"
                         "逗号分隔。轻量自检用 --only rust,python,docs —— 不构建二进制、不渲染")
    ap.add_argument("--json", default=None,
                    help="JSON 输出路径（--only 时默认写 verify_partial.json，不覆盖全量报告）")
    ap.add_argument("--html-out", default=str(DEFAULT_HTML), help="HTML 输出路径")
    ap.add_argument("--reset-candidate-baseline", action="store_true",
                    help="显式重建考生答案基线（会接受当前状态为新基线，仅限有意更新）")
    args = ap.parse_args()

    only = {s.strip() for s in args.only.split(",") if s.strip()} or None
    valid = {k for k, _ in GATES}
    if only and (only - valid):
        print(f"未知门禁: {sorted(only - valid)}（可选: {sorted(valid)}）", file=sys.stderr)
        return 2

    # 按需构建：只有真的要跑依赖二进制的门禁时才构建（--only rust,python,docs 不构建）
    need_agxc = only is None or bool(only & {"exam", "bare", "candidates", "samples"})
    need_engine = only is None or "render" in only
    build_out = ""
    if need_agxc:
        rc, out = run(["cargo", "build", "--release", "-p", "agxc"])
        build_out += out
        if rc != 0:
            print("agxc 构建失败:\n" + out[-800:], file=sys.stderr)
            return 1
    if need_engine:
        rc, out = run(["cargo", "build", "--release", "--bin", "native-engine"])
        build_out += out
        if rc != 0:
            print("native-engine 构建失败:\n" + out[-800:], file=sys.stderr)
            return 1

    report = verify(quick=args.quick, reset_candidate_baseline=args.reset_candidate_baseline,
                    only=only)
    print_summary(report)

    jp = Path(args.json or (RESULTS / ("verify_partial.json" if only else "verify_all.json")))
    jp.parent.mkdir(parents=True, exist_ok=True)
    jp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  JSON: {jp.relative_to(ROOT) if jp.is_relative_to(ROOT) else jp}")

    if args.html:
        hp = Path(args.html_out)
        render_html(report, hp)
        print(f"  HTML: {hp.relative_to(ROOT) if hp.is_relative_to(ROOT) else hp}")

    return 0 if report["all_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
