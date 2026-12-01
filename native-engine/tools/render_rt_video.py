#!/usr/bin/env python3
"""硬件光追演示视频：多机位 RT 帧序列 → ffmpeg 编码 MP4。

RT 渲染由 rt_demo 二进制完成（Metal ray query：阴影+反射+GI+真实贴图）。
每个机位渲染 N 帧（静态，RT 无时序累积），拼成一段多镜头演示。

用法：
  python3 tools/render_rt_video.py output/rt-demo.mp4 --frames-per-cam 20 --fps 12
"""
from __future__ import annotations

import argparse
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "target" / "release" / "rt_demo"
MODEL = "assets/models/sponza/Sponza.gltf"
CAMS = ["colonnade", "arch", "vault", "tapestry", "wide"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("output")
    ap.add_argument("--frames-per-cam", type=int, default=20)
    ap.add_argument("--fps", type=int, default=12)
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    args = ap.parse_args()
    if not BIN.exists():
        print(f"先编译: cargo build --release --bin rt_demo", file=sys.stderr)
        return 1
    out = (ROOT / args.output).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rt_video_") as td:
        td_path = Path(td)
        idx = 0
        for cam in CAMS:
            for _ in range(args.frames_per_cam):
                frame = td_path / f"frame_{idx:04d}.png"
                r = subprocess.run(
                    [str(BIN), MODEL, str(frame), "--camera", cam,
                     "--size", f"{args.width}x{args.height}"],
                    cwd=ROOT, capture_output=True, text=True,
                )
                if r.returncode != 0 or not frame.exists():
                    print(f"RT 帧渲染失败 {cam}: {r.stdout[-200:]}", file=sys.stderr)
                    return 1
                idx += 1
        r = subprocess.run([
            "ffmpeg", "-y", "-loglevel", "error",
            "-framerate", str(args.fps), "-i", str(td_path / "frame_%04d.png"),
            "-c:v", "libx264", "-preset", "medium", "-crf", "20",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out),
        ], capture_output=True, text=True)
        if r.returncode != 0:
            print(f"编码失败: {r.stderr[-400:]}", file=sys.stderr)
            return 1
    print(f"完成: {out} ({idx} 帧 / {args.fps}fps / {out.stat().st_size/1024/1024:.1f}MB)")
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(main())
