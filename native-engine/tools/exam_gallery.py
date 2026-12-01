#!/usr/bin/env python3
"""考试画面证据审计：一条命令给全部题目出图 + 生成 contact sheet + 证据清单。

背景（REPORT 第 50 节）：压轴布料题 trace 12/12 全过，出图却是"板子悬空"——
trace 数字全绿 ≠ 画面语义正确。物理/空间题交付前必须出图看一眼。
这个工具把"出图看一眼"从一次性手动动作变成可复用的审计入口。

用法：
  python3 tools/exam_gallery.py                          # 全部题，20 帧，出到 output/exam_audit/
  python3 tools/exam_gallery.py --frames 40 --only cloth_simulation,sdf_raymarch
  python3 tools/exam_gallery.py --answers candidate_answers   # 审计考生答案

输出：
  output/exam_audit/<题名>.png          每题画面
  output/exam_audit/contact_sheet.png   5×N 总览拼图（带题名）
  output/exam_audit/gallery.json        每题的 VM 变量 / 渲染状态 / 图片哈希
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import grade_exam as ge  # noqa: E402

ENGINE = ROOT / "target" / "release" / "native-engine"
DEFAULT_OUT = ROOT / "output" / "exam_audit"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def shown(path: Path) -> str:
    """输出目录可在仓库外（如 /tmp），显示路径要容错。"""
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def render_one(agx: Path, png: Path, frames: int, dt: float) -> dict:
    """渲染单题，返回该题证据。失败不抛异常——审计要能看到全貌。"""
    env_png = png
    cmd = [str(ENGINE), str(env_png), str(agx), str(frames * dt),
           "--frames", str(frames), "--dt", str(dt)]
    try:
        import os
        env = os.environ.copy()
        env["AGX_WIDTH"] = "640"
        env["AGX_HEIGHT"] = "360"
        proc = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True,
                              text=True, timeout=120)
    except (subprocess.TimeoutExpired, OSError) as e:
        return {"ok": False, "error": f"渲染异常: {e}"}

    stats = None
    for line in proc.stdout.splitlines():
        if line.startswith("STATS_JSON:"):
            try:
                stats = json.loads(line.split("STATS_JSON:", 1)[1])
            except json.JSONDecodeError:
                pass

    if not png.exists():
        return {"ok": False, "error": (proc.stderr or proc.stdout)[:300]}
    return {"ok": True, "png": shown(png),
            "sha256": sha256(png), "bytes": png.stat().st_size,
            "stats": {k: stats[k] for k in ("avg_luma", "color_bins", "warm_ratio")
                      if stats and k in stats}}


def contact_sheet(outdir: Path, images: list[Path], cols: int = 5) -> Path:
    """5 列拼图，每格带题名。PIL 缺失时降级为返回空路径。"""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return outdir / "contact_sheet.png"  # 调用方会提示缺失
    tw, th = 320, 200
    rows = (len(images) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tw, rows * (th + 22)), (30, 30, 34))
    draw = ImageDraw.Draw(sheet)
    for i, p in enumerate(images):
        im = Image.open(p).convert("RGB")
        im.thumbnail((tw - 6, th - 6))
        x, y = (i % cols) * tw, (i // cols) * (th + 22)
        sheet.paste(im, (x + 3, y + 3))
        draw.text((x + 6, y + th + 2), p.stem, fill=(240, 240, 240))
    out = outdir / "contact_sheet.png"
    sheet.save(out)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="考试画面证据审计")
    ap.add_argument("--frames", type=int, default=20)
    ap.add_argument("--dt", type=float, default=0.1)
    ap.add_argument("--only", help="逗号分隔的题名，默认全部")
    ap.add_argument("--answers", default="answers",
                    help="tests/game_exam 下的答案目录名（默认 answers）")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args()

    if not ENGINE.exists():
        print(f"渲染器不存在: {ENGINE}", file=sys.stderr)
        return 2

    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    answer_dir = ROOT / "tests" / "game_exam" / args.answers
    names = [n.strip() for n in args.only.split(",")] if args.only else ge.GAMES

    gallery = {"frames": args.frames, "dt": args.dt,
               "answer_dir": args.answers, "games": {}}
    images = []
    for name in names:
        agx = answer_dir / f"{name}.agx"
        if not agx.exists():
            gallery["games"][name] = {"ok": False, "error": "答案不存在"}
            print(f"  MISSING  {name}")
            continue
        r = render_one(agx, outdir / f"{name}.png", args.frames, args.dt)
        gallery["games"][name] = r
        if r.get("ok"):
            images.append(outdir / f"{name}.png")
            print(f"  OK       {name}  luma={r['stats'].get('avg_luma', '-')}")
        else:
            print(f"  FAIL     {name}  {r['error'][:80]}")

    sheet = contact_sheet(outdir, images)
    gallery["contact_sheet"] = shown(sheet) if sheet.exists() else None
    if images and not sheet.exists():
        print("提示：PIL 未安装，未生成 contact sheet（单题 PNG 仍可用）")

    out = outdir / "gallery.json"
    out.write_text(json.dumps(gallery, indent=2, ensure_ascii=False), encoding="utf-8")
    ok = sum(1 for v in gallery["games"].values() if v.get("ok"))
    print(f"\n画面证据: {ok}/{len(names)} 成功  → {outdir}")
    print(f"清单: {out}")
    if gallery["contact_sheet"]:
        print(f"总览: {sheet}")
    return 0 if ok == len(names) else 1


if __name__ == "__main__":
    sys.exit(main())
