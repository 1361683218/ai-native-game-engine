#!/usr/bin/env python3
"""把 AI 考生的 .agx 答案渲染成画面证据（PNG + JSON）。

与评分器严格同源：
  - 用 agxc --vm 跑同样的 frames × dt（默认 30 帧 × 0.1s，与 grade_exam 一致）
  - 用 native-engine 渲染时传 --dt，让 VM 最终状态与评分 trace 完全相同
  - native-engine 用 VM 最终 JSON 完整重建 Scene（不再用漏字段的 apply_runtime）

用法：
  python3 tools/render_exam.py tests/game_exam/answers/skill_state.agx
  python3 tools/render_exam.py <answer.agx> --frames 40 --dt 0.1 --png output/exam/x.png
  python3 tools/render_exam.py <answer.agx> --width 3840 --height 2160   # 真 4K
  python3 tools/render_exam.py <answer.agx> --input d --name 自定义名
  python3 tools/render_exam.py <answer.agx> --video --fps 12            # VM 逐帧推进 MP4
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGXC = ROOT / "target/release/agxc"
ENGINE = ROOT / "target/release/native-engine"


def run_vm(agx: Path, frames: int, dt: float, inputs: str) -> dict:
    cmd = [str(AGXC), "--vm", str(agx), "--frames", str(frames), "--dt", str(dt)]
    if inputs:
        cmd += ["--input", inputs]
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"VM 失败: {r.stderr[:400] or r.stdout[:400]}")
    data = json.loads(r.stdout)
    if not data.get("ok"):
        raise RuntimeError(f"VM 报错: {data.get('error')} (行 {data.get('line')})")
    return data


def render_png(agx: Path, png: Path, frames: int, dt: float,
               width: int | None, height: int | None, inputs: str) -> None:
    png.parent.mkdir(parents=True, exist_ok=True)
    # time 只用于未指定 --dt 时的兼容路径；这里显式传 --dt，故 time 取 frames*dt 保持一致
    time = frames * dt
    cmd = [str(ENGINE), str(png), str(agx), f"{time:.4f}",
           "--frames", str(frames), "--dt", str(dt)]
    if inputs:
        cmd += ["--input", inputs]
    env = os.environ.copy()
    if width: env["AGX_WIDTH"] = str(width)
    if height: env["AGX_HEIGHT"] = str(height)
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"渲染失败: {(r.stderr or r.stdout)[-600:]}")


def render_video(agx: Path, mp4: Path, frames: int, dt: float,
                 width: int | None, height: int | None, inputs: str, fps: int) -> None:
    """VM 逐帧推进的视频：第 i 帧从头跑 i 步 VM，保证与评分 trace 第 i 帧同源。"""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg 不在 PATH，无法合成视频")
    mp4.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    if width: env["AGX_WIDTH"] = str(width)
    if height: env["AGX_HEIGHT"] = str(height)
    with tempfile.TemporaryDirectory(prefix="agx_exam_frames_") as td:
        frames_dir = Path(td)
        for i in range(1, frames + 1):
            frame_path = frames_dir / f"frame_{i:04d}.png"
            cmd = [str(ENGINE), str(frame_path), str(agx), f"{i * dt:.4f}",
                   "--frames", str(i), "--dt", str(dt)]
            if inputs:
                cmd += ["--input", inputs]
            r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, env=env)
            if r.returncode != 0:
                raise RuntimeError(f"视频第 {i} 帧渲染失败: {(r.stderr or r.stdout)[-400:]}")
            if i % 10 == 0 or i == frames:
                print(f"    视频帧 {i}/{frames}")
        r = subprocess.run([
            ffmpeg, "-y", "-framerate", str(fps),
            "-i", str(frames_dir / "frame_%04d.png"),
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18",
            "-movflags", "+faststart", str(mp4),
        ], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"ffmpeg 合成失败: {r.stderr[-600:]}")


def trace_summary(vm: dict) -> dict:
    """提取 trace 关键指标——画面证据里带评分可读的 VM 摘要。"""
    ts = vm.get("trace", [])
    if not ts:
        return {"frames": 0}
    last = ts[-1]
    vars_ = last.get("vars", {})
    # 数值变量全量（评分器断言的对象都在这里）
    nums = {k: v for k, v in vars_.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}
    strs = {k: v for k, v in vars_.items() if isinstance(v, str) and len(str(v)) < 120}
    # events/errors/prints 在 trace 里是"截至该帧的累积快照"，取最后一帧即为总量。
    # 早期版本用 sum() 会把累积快照重复相加（12 帧 × 每帧 2 条 → 156 的假数），已修正。
    return {
        "frames": len(ts),
        "final_vars": nums,
        "final_strings": strs,
        "stream": last.get("stream"),
        "events": len(last.get("events", [])),
        "errors": len(last.get("errors", [])),
        "prints": len(last.get("prints", [])),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="把 .agx 答案渲染成画面证据")
    ap.add_argument("agx", help=".agx 答案路径")
    ap.add_argument("--frames", type=int, default=30, help="VM 帧数（默认 30，与评分器一致）")
    ap.add_argument("--dt", type=float, default=0.1, help="步长（默认 0.1，与评分器一致）")
    ap.add_argument("--png", help="输出 PNG 路径（默认 output/exam/<name>.png）")
    ap.add_argument("--name", help="证据名（默认取 .agx 文件名）")
    ap.add_argument("--width", type=int, help="渲染宽度（如 3840）")
    ap.add_argument("--height", type=int, help="渲染高度（如 2160）")
    ap.add_argument("--input", default="", help="模拟按键 w,a,d（可选）")
    ap.add_argument("--video", action="store_true", help="额外输出 VM 逐帧推进的 MP4")
    ap.add_argument("--fps", type=int, default=12, help="视频帧率（默认 12）")
    ap.add_argument("--no-render", action="store_true", help="只跑 VM 出证据 JSON，不出图")
    args = ap.parse_args()

    agx = Path(args.agx).resolve()
    if not agx.exists():
        print(f"答案文件不存在: {agx}", file=sys.stderr)
        return 2
    name = args.name or agx.stem
    png = Path(args.png).resolve() if args.png else ROOT / "output/exam" / f"{name}.png"
    evidence_path = png.with_suffix(".evidence.json")

    for tool in (AGXC, ENGINE):
        if not tool.exists():
            print(f"缺少二进制 {tool}，请先 cargo build --release -p agxc && cargo build --release --bin native-engine", file=sys.stderr)
            return 2

    print(f"[1/3] 跑 VM: {agx.name} × {args.frames} 帧 dt={args.dt}")
    vm = run_vm(agx, args.frames, args.dt, args.input)

    if not args.no_render:
        print(f"[2/3] 渲染: {png.relative_to(ROOT) if png.is_relative_to(ROOT) else png}")
        render_png(agx, png, args.frames, args.dt, args.width, args.height, args.input)
    else:
        print("[2/3] 跳过渲染（--no-render）")

    mp4 = png.with_suffix(".mp4")
    if args.video:
        print(f"[2/3] 视频: {mp4.relative_to(ROOT) if mp4.is_relative_to(ROOT) else mp4} ({args.frames} 帧 @ {args.fps}fps)")
        render_video(agx, mp4, args.frames, args.dt, args.width, args.height, args.input, args.fps)

    src_hash = hashlib.sha256(agx.read_bytes()).hexdigest()[:16]
    evidence = {
        "answer": str(agx.relative_to(ROOT)) if agx.is_relative_to(ROOT) else str(agx),
        "source_sha256_16": src_hash,
        "vm": {"frames": args.frames, "dt": args.dt, "inputs": args.input},
        "summary": trace_summary(vm),
        "png": str(png.relative_to(ROOT)) if png.is_relative_to(ROOT) else str(png),
        "video": str(mp4.relative_to(ROOT)) if args.video else None,
        "video_fps": args.fps if args.video else None,
        "resolution": [args.width or 1280, args.height or 720],
        "same_source_as_grader": True,  # frames/dt 与 grade_exam 同源
    }
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[3/3] 证据: {evidence_path.relative_to(ROOT) if evidence_path.is_relative_to(ROOT) else evidence_path}")
    s = evidence["summary"]
    print(f"  最终帧变量: {list(s.get('final_vars', {}).items())[:6]}")
    print(f"  事件 {s['events']} / 捕获错误 {s['errors']} / print {s['prints']}")
    if not args.no_render:
        print(f"  画面: {png} ({png.stat().st_size // 1024} KB)")
    if args.video:
        print(f"  视频: {mp4} ({mp4.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
