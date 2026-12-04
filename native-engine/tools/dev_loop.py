#!/usr/bin/env python3
"""AI 改完引擎后的一条命令自检回路（自举最后一环）。

设计原则：
  1. 只跑改动相关的——git diff 定位改动文件，映射到 crate / 工具 / 文档
  2. 默认轻量：cargo check --workspace（增量）+ 改动 crate 的单测 + 相关 Python 测试；
     不构建 release、不跑渲染/考试（那是 --full 的事）
  3. 结构化输出：JSON 里带 next[] 告诉 AI 下一步该跑什么
  4. 护栏：改动验收体系本身（评分器/基线/门禁测试）会醒目警告

用法：
  python3 tools/dev_loop.py                  # 自检当前改动
  python3 tools/dev_loop.py --dry-run        # 只显示会跑什么，不执行
  python3 tools/dev_loop.py --full           # 加跑轻量门禁 +（必要时）渲染/考试
  python3 tools/dev_loop.py --json out.json  # 指定 JSON 输出路径
  python3 tools/dev_loop.py --since HEAD~1   # 检查指定 commit 以来的改动

退出码：全绿 0，任一失败 1，无改动 0。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent
DEFAULT_JSON = ROOT / "tests" / "game_exam" / "results" / "dev_loop.json"

# 改这些文件 = 在动验收体系本身；自举必须显式警觉（软护栏）
GUARDRAIL_PREFIXES = (
    "tools/verify_all.py", "tools/grade_exam.py", "tools/ci_check.py",
    "tests/test_verify_all.py", "tests/game_exam/results/verify_all.json",
    "tests/game_exam/bare_answers/", "tests/game_exam/candidate_answers/",
    ".github/workflows/ci.yml",
)


def run(cmd: list[str], *, timeout: int = 300) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                           timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, f"超时 {timeout}s"
    except OSError as e:
        return 125, f"执行失败: {e}"


def changed_files(since: str | None = None) -> list[str]:
    """拿到本引擎目录下的改动文件（相对 native-engine）。"""
    out: set[str] = set()
    base = ["git", "diff", "--name-only"]
    if since:
        base.append(since)
    for args in (base, base + ["--cached"]):
        p = subprocess.run(args, cwd=str(REPO), capture_output=True, text=True)
        for line in p.stdout.splitlines():
            line = line.strip()
            if line.startswith("native-engine/"):
                out.add(line[len("native-engine/"):])
    # 未跟踪的新文件
    p = subprocess.run(["git", "ls-files", "--others", "--exclude-standard"],
                       cwd=str(REPO), capture_output=True, text=True)
    for line in p.stdout.splitlines():
        line = line.strip()
        if line.startswith("native-engine/"):
            out.add(line[len("native-engine/"):])
    # 排除本工具自己产出的结果文件，避免自检把自己算成改动
    out.discard("tests/game_exam/results/dev_loop.json")
    return sorted(out)


def classify(files: list[str]) -> dict:
    """改动文件 → 该跑什么。"""
    crates: set[str] = set()
    tools: set[str] = set()
    rust_root = False
    shaders = False
    docs = False
    agx_lang = False
    guardrails = [f for f in files if f.startswith(GUARDRAIL_PREFIXES)]

    for f in files:
        if f.startswith("crates/"):
            parts = f.split("/")
            if len(parts) >= 2:
                crates.add(parts[1])
            if f.endswith(".wgsl"):
                shaders = True
            if parts[1] == "engine-agx":
                agx_lang = True
        elif f.startswith("src/") and f.endswith(".rs"):
            rust_root = True
        elif f.startswith("tools/") and f.endswith(".py"):
            tools.add(Path(f).stem)
        elif f.endswith(".md") or f.startswith("docs/"):
            docs = True
        elif f.startswith("agx/"):
            agx_lang = True

    # v9.2: 推广自 tools/impact.py 的依赖图查询（替代旧的单层 grep）。
    # 新增工具改动 → 经传递闭包找到所有相关测试；枢纽(mcp_server 这类被几十处
    # import 的聚合器)自带剪枝，不会退化成全量。AI 也能在改代码前用 impact_query
    # 主动问同一张图，和 dev_loop 共用单一数据源。
    import impact
    changed_nodes = files + [f"crate:{c}" for c in crates]
    impact_result = impact.impacted(impact.build_graph(), changed_nodes)
    related_tests: set[str] = set()
    for t in impact_result["tests"]:
        related_tests.add(t.split(":", 1)[1])
    # 被直接改动的测试文件本身也要跑（它是 seed，不在 affected 里）
    for n in impact_result["seeds"]:
        if n.startswith("test:"):
            related_tests.add(n.split(":", 1)[1])

    # v5.9: 材质/视觉相关改动 → 默认档也跑材质契约体检（0.4s，脚本自带新鲜度 SKIP）
    material_tools = {"visual_contract", "visual_probe", "check_material_contract"}
    # 具体材质资产路径，不用宽泛的 "material" in f（否则 docs/material.md 会误触发）
    material_files = {"tests/fixtures/material_contract.json"}
    material_related = (shaders
                        or bool(set(crates) & {"engine-renderer", "engine-scene"})
                        or bool(set(tools) & material_tools)
                        or any(f in material_files for f in files))
    return {
        "files": files,
        "crates": sorted(crates),
        "tools": sorted(tools),
        "related_tests": sorted(related_tests),
        "rust_root": rust_root,
        "shaders": shaders,
        "docs": docs,
        "agx_lang": agx_lang,
        "material_related": material_related,
        "guardrails": guardrails,
    }


def build_plan(c: dict, full: bool) -> list[dict]:
    """改动分类 → 要执行的检查命令列表。"""
    plan: list[dict] = []

    # Rust 改动：workspace check 覆盖传递依赖（增量，快）
    if c["crates"] or c["rust_root"]:
        plan.append({"name": "workspace check", "cmd": ["cargo", "check", "--workspace"],
                     "timeout": 300})
        for crate in c["crates"]:
            plan.append({"name": f"{crate} tests",
                         "cmd": ["cargo", "test", "-p", crate], "timeout": 300})
        if c["rust_root"]:
            plan.append({"name": "native-engine tests",
                         "cmd": ["cargo", "test", "-p", "native-engine"], "timeout": 300})

    # 工具/AGX 改动：跑 import 了它们的测试
    for t in c["related_tests"]:
        plan.append({"name": t, "cmd": ["python3", "-m", "unittest", f"tests.{t}"],
                     "timeout": 180})

    # 文档/AGX 语言改动：文档代码块自检（0.2s）
    if c["docs"] or c["agx_lang"]:
        plan.append({"name": "docs check", "cmd": ["python3", "tools/check_docs.py"],
                     "timeout": 120})

    # v5.9 材质相关改动：默认档也跑语义体检（0.4s，自带新鲜度 SKIP，不拖机器）
    if c["material_related"]:
        plan.append({"name": "material contract", "cmd":
                     ["python3", "tools/check_material_contract.py"], "timeout": 180})

    # --full：加轻量门禁
    if full:
        plan.append({"name": "light gates", "cmd":
                     ["python3", "tools/verify_all.py", "--only", "rust,python,docs"],
                     "timeout": 600})
        # 改了渲染相关 crate 或 shader → 需要重编 + 渲染基线
        render_crates = {"engine-renderer", "engine-scene", "engine-gltf",
                         "engine-geometry", "engine-particles", "engine-clusters",
                         "engine-raytracing", "engine-adaptive"}
        if c["shaders"] or (set(c["crates"]) & render_crates) or c["rust_root"]:
            plan.append({"name": "build release", "cmd":
                         ["cargo", "build", "--release", "--bin", "native-engine"],
                         "timeout": 600})
            # v5.9: 材质/渲染改动先跑语义体检（默认档已加则跳过，避免重复）
            if not c["material_related"]:
                plan.append({"name": "material contract", "cmd":
                             ["python3", "tools/check_material_contract.py"],
                             "timeout": 180})
            plan.append({"name": "render baseline", "cmd":
                         ["python3", "tools/verify_all.py", "--only", "render"],
                         "timeout": 600})
        if c["agx_lang"]:
            plan.append({"name": "exam gates", "cmd":
                         ["python3", "tools/verify_all.py", "--only", "exam,bare"],
                         "timeout": 600})

    return plan


def next_steps(c: dict, full: bool) -> list[str]:
    steps = []
    if (c["crates"] or c["rust_root"]) and not full:
        steps.append("Rust 改了：确认无误后跑 python3 tools/dev_loop.py --full "
                     "（会重编 release + 渲染基线）")
    if c["shaders"]:
        steps.append("shader 改了：必须看渲染图确认，不只是哈希对比")
    if c["material_related"]:
        steps.append("材质/视觉相关改动：material contract 已跑语义体检；"
                     "若显示 SKIP 说明源码比二进制新，先 cargo build --release 再重跑")
    if c["agx_lang"] and not full:
        steps.append("AGX 语言改了：跑 python3 tools/dev_loop.py --full 验考试无回归")
    if c["guardrails"]:
        steps.insert(0, "⚠ 你在改验收体系本身——确认这是有意的，"
                     "否则 AI 自举的反馈信号会被污染")
    if not steps:
        steps.append("全部通过，可以提交")
    return steps


def main() -> int:
    ap = argparse.ArgumentParser(description="引擎改动自检回路")
    ap.add_argument("--dry-run", action="store_true", help="只显示会跑什么，不执行")
    ap.add_argument("--full", action="store_true", help="加跑轻量门禁 + 必要时渲染/考试")
    ap.add_argument("--json", default=str(DEFAULT_JSON), help="JSON 输出路径")
    ap.add_argument("--since", default=None, help="检查指定 commit 以来的改动")
    args = ap.parse_args()

    files = changed_files(args.since)
    c = classify(files)
    plan = build_plan(c, args.full)

    report: dict = {
        "ok": True, "changed_count": len(files), "changes": c,
        "plan": [x["name"] for x in plan], "checks": [],
        "guardrail_warnings": c["guardrails"], "next": [],
    }

    if not files:
        print("无改动，无需自检")
        report["next"] = ["工作区干净"]
    elif args.dry_run:
        print(f"改动 {len(files)} 个文件，将执行 {len(plan)} 项检查：")
        for x in plan:
            print(f"  - {x['name']}: {' '.join(x['cmd'])}")
        if c["guardrails"]:
            print("  ⚠ 改了验收体系: " + ", ".join(c["guardrails"]))
        report["next"] = next_steps(c, args.full)
    else:
        print(f"改动 {len(files)} 个文件 → {len(plan)} 项检查")
        for x in plan:
            t0 = time.time()
            rc, out = run(x["cmd"], timeout=x["timeout"])
            secs = round(time.time() - t0, 2)
            ok = rc == 0
            detail = out.splitlines()[-1][:120] if out else ""
            report["checks"].append({"name": x["name"], "ok": ok,
                                     "seconds": secs, "detail": detail,
                                     "raw": out[-800:] if not ok else ""})
            print(f"  [{'PASS' if ok else 'FAIL'}] {x['name']:<28} {secs}s  {detail}")
            if not ok:
                report["ok"] = False
        report["next"] = next_steps(c, args.full)
        print("  ✓ 自检通过" if report["ok"] else "  ✗ 自检失败")
        for s in report["next"]:
            print("  → " + s)

    jp = Path(args.json)
    jp.parent.mkdir(parents=True, exist_ok=True)
    jp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        shown = jp.relative_to(ROOT)
    except ValueError:
        shown = jp
    print(f"  JSON: {shown}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
