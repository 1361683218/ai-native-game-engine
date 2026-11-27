#!/usr/bin/env python3
"""电影级演示视频：关键帧运镜 → 离屏渲染帧序列 → ffmpeg 编码 MP4。

用法：
  python3 tools/render_video.py scenes/cinematic_shrine.json output/demo.mp4
  python3 tools/render_video.py scenes/cinematic_shrine.json output/demo.mp4 --frames 90 --fps 30

运镜轨迹（可编辑 CAMERA_PATH）：一串关键帧 (t, yaw_deg, distance, height, target_y, fov)，
中间用 smoothstep 插值。每帧改 scene.json 的 camera 字段 → 调引擎离屏渲染 → 编码。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "target" / "release" / "native-engine"

# 运镜关键帧：(t 0-1, yaw°, distance, height, target_y, fov)
# 设计：从侧后方缓缓绕到正面 + 推进 + 轻微抬升，最后定格在主角特写
CAMERA_PATH: list[tuple[float, float, float, float, float, float]] = [
    (0.00, -42.0, 14.5, 2.4, 1.75, 44.0),
    (0.35, -15.0, 12.0, 2.1, 1.70, 42.0),
    (0.70,   8.0, 10.2, 1.9, 1.65, 40.0),
    (1.00,  22.0,  8.8, 2.2, 1.60, 38.0),
]


def smoothstep(t: float) -> float:
    return t * t * (3.0 - 2.0 * t)


def camera_at(u: float) -> dict[str, float]:
    """按归一化时间 u∈[0,1] 在关键帧间 smoothstep 插值。"""
    u = max(0.0, min(1.0, u))
    for i in range(len(CAMERA_PATH) - 1):
        a, b = CAMERA_PATH[i], CAMERA_PATH[i + 1]
        if a[0] <= u <= b[0]:
            t = smoothstep((u - a[0]) / max(b[0] - a[0], 1e-6))
            keys = ("yaw", "distance", "height", "target_y", "fov")
            return {k: a[j + 1] * (1 - t) + b[j + 1] * t for j, k in enumerate(keys)}
    last = CAMERA_PATH[-1]
    return dict(zip(("yaw", "distance", "height", "target_y", "fov"), last[1:]))


def render_frame(scene: dict[str, Any], frame_path: Path, tmp_scene: Path, time: float) -> bool:
    s = json.loads(json.dumps(scene))
    tmp_scene.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
    r = subprocess.run(
        [str(BIN), str(frame_path), str(tmp_scene), str(time)],
        cwd=ROOT, capture_output=True, text=True,
    )
    return r.returncode == 0 and frame_path.exists()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("scene", help="场景 JSON 路径")
    ap.add_argument("output", help="输出 MP4 路径")
    ap.add_argument("--frames", type=int, default=96, help="帧数（默认 96）")
    ap.add_argument("--fps", type=int, default=24, help="帧率（默认 24）")
    ap.add_argument("--width", type=int, default=960, help="输出宽（默认 960）")
    ap.add_argument("--height", type=int, default=540, help="输出高（默认 540）")
    args = ap.parse_args()

    scene_path = (ROOT / args.scene).resolve() if not Path(args.scene).is_absolute() else Path(args.scene)
    out_path = (ROOT / args.output).resolve() if not Path(args.output).is_absolute() else Path(args.output)
    if not scene_path.exists():
        print(f"场景不存在: {scene_path}", file=sys.stderr)
        return 1
    if not BIN.exists():
        print(f"引擎二进制不存在，先 cargo build --release: {BIN}", file=sys.stderr)
        return 1
    if not shutil.which("ffmpeg"):
        print("需要 ffmpeg 但未安装", file=sys.stderr)
        return 1

    scene = json.loads(scene_path.read_text())
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="native_video_") as td:
        td_path = Path(td)
        tmp_scene = td_path / "frame_scene.json"
        # 渲染帧序列
        for i in range(args.frames):
            u = i / max(args.frames - 1, 1)
            cam = camera_at(u)
            scene["camera"].update(cam)
            frame = td_path / f"frame_{i:04d}.png"
            if not render_frame(scene, frame, tmp_scene, 1.5 + u * 0.5):
                print(f"第 {i} 帧渲染失败", file=sys.stderr)
                return 1
            if (i + 1) % 12 == 0 or i == 0:
                print(f"  渲染 {i + 1}/{args.frames} 帧 (yaw={cam['yaw']:.1f}° dist={cam['distance']:.1f})")

        # ffmpeg 编码：H.264 + yuv420p（通用兼容）
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-framerate", str(args.fps),
            "-i", str(td_path / "frame_%04d.png"),
            "-vf", f"scale={args.width}:{args.height}:flags=lanczos",
            "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(out_path),
        ]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            print(f"ffmpeg 编码失败: {r.stderr[-500:]}", file=sys.stderr)
            return 1

    size_mb = out_path.stat().st_size / (1024 * 1024)
    print(f"完成: {out_path} ({args.frames} 帧 / {args.fps}fps / {size_mb:.1f}MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
