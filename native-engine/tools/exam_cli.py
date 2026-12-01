#!/usr/bin/env python3
"""AGX 考场统一入口 —— 列题 / 读题 / 自查 / 出图 / 查能力。

AI 考生原来要自己拼 BRIEF.md + briefs/ + grade_exam.py + render_exam.py 四个路径；
这个工具把它们收成一条命令，且与评分器同源（直接 import grade_exam）。

用法：
  python3 tools/exam_cli.py list
  python3 tools/exam_cli.py brief 17
  python3 tools/exam_cli.py brief motion_capture
  python3 tools/exam_cli.py grade my_answer.agx
  python3 tools/exam_cli.py render my_answer.agx --video
  python3 tools/exam_cli.py capabilities
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))
import grade_exam as ge  # noqa: E402

BRIEFS = ROOT / "tests" / "game_exam" / "briefs"


def _brief_file(number: int) -> Path | None:
    matches = sorted(BRIEFS.glob(f"{number:02d}_*.md"))
    return matches[0] if matches else None


def numbered_games() -> list[tuple[int, str, Path | None]]:
    """题号 ↔ 题名 ↔ brief 路径。GAMES 顺序即题号顺序，与评分器同源。"""
    return [(i + 1, name, _brief_file(i + 1)) for i, name in enumerate(ge.GAMES)]


def cmd_list() -> str:
    lines = [f"{'题号':<5}{'题名':<22}brief"]
    for num, name, path in numbered_games():
        lines.append(f"{num:<5}{name:<22}{path.name if path else '(缺 brief)'}")
    lines.append(f"\n共 {len(ge.GAMES)} 道题。用 `brief <题号或题名>` 读题。")
    return "\n".join(lines)


def cmd_brief(key: str) -> str:
    hit = None
    if key.isdigit():
        num = int(key)
        hit = next(((n, p) for n, g, p in numbered_games() if n == num and p), None)
    else:
        hit = next(((n, p) for n, g, p in numbered_games() if g == key and p), None)
    if hit is None:
        raise ValueError(f"找不到题目 '{key}'——先跑 `exam_cli.py list`")
    _, path = hit
    return path.read_text(encoding="utf-8")


def cmd_grade(answer: Path) -> tuple[str, int]:
    name = answer.stem
    if not answer.exists():
        return f"答案文件不存在: {answer}", 2
    if name not in ge.GAMES:
        return (f"文件名 '{name}.agx' 不匹配任何题目。题名必须在: "
                + ", ".join(ge.GAMES)), 2
    result = ge.grade_game(name, answer)
    lines = [f"题目: {name}  评分: {result.get('grade')} "
             f"{result.get('score')}/{result.get('max')}"]
    checks = result.get("checks", [])
    for c in checks:
        mark = "✓" if c.get("ok") else "✗"
        detail = c.get("detail")
        lines.append(f"  {mark} {c.get('desc', '')}"
                     + (f"  [{detail}]" if detail else ""))
    bad = [c.get("desc", "") for c in checks if not c.get("ok")]
    if bad:
        lines.append("\n未通过: " + "; ".join(bad))
    return "\n".join(lines), 0 if result.get("grade") == "PASS" else 1


def cmd_capabilities() -> str:
    proc = subprocess.run([str(ROOT / "target/release/agxc"), "--capabilities"],
                          capture_output=True, text=True, cwd=str(ROOT), timeout=20)
    if proc.returncode != 0:
        return f"能力清单读取失败（先 cargo build --release）: {proc.stderr[:200]}"
    data = json.loads(proc.stdout)
    sigs = data.get("method_signatures", {})
    lines = ["AGX 真实方法签名（来自 Rust 编译器单一数据源）："]
    for method, spec in sigs.items():
        lines.append(f"  {method}({', '.join(spec.get('args', []))})")
        lines.append(f"      {spec.get('note', '')}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="AGX 考场统一入口")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="列出全部题目")
    p_brief = sub.add_parser("brief", help="读题（题号或题名）")
    p_brief.add_argument("key")
    p_grade = sub.add_parser("grade", help="自查答案（与评分器同源）")
    p_grade.add_argument("answer", help=".agx 答案路径")
    p_render = sub.add_parser("render", help="出画面证据（转发 render_exam.py）")
    p_render.add_argument("answer", help=".agx 答案路径")
    p_render.add_argument("--video", action="store_true")
    p_render.add_argument("--png", help="输出 PNG 路径")
    p_render.add_argument("--frames", type=int, default=30)
    p_render.add_argument("--width", type=int)
    p_render.add_argument("--height", type=int)
    sub.add_parser("capabilities", help="查真实方法签名")
    args = ap.parse_args()

    if args.cmd == "list":
        print(cmd_list())
        return 0
    if args.cmd == "brief":
        try:
            print(cmd_brief(args.key))
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        return 0
    if args.cmd == "grade":
        out, rc = cmd_grade(Path(args.answer).resolve())
        print(out)
        return rc
    if args.cmd == "render":
        cmd = [sys.executable, str(TOOLS / "render_exam.py"), str(Path(args.answer).resolve()),
               "--frames", str(args.frames)]
        if args.video:
            cmd.append("--video")
        if args.png:
            cmd += ["--png", args.png]
        if args.width:
            cmd += ["--width", str(args.width)]
        if args.height:
            cmd += ["--height", str(args.height)]
        return subprocess.run(cmd, cwd=str(ROOT)).returncode
    if args.cmd == "capabilities":
        print(cmd_capabilities())
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
