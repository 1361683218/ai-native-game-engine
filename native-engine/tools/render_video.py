#!/usr/bin/env python3
"""电影级演示视频：关键帧运镜 → 离屏渲染帧序列 → ffmpeg 编码 MP4。

用法：
  python3 tools/render_video.py scenes/cinematic_shrine.json output/demo.mp4
  python3 tools/render_video.py scenes/cinematic_shrine.json output/demo.mp4 --frames 90 --fps 30

运镜轨迹优先读 scene.json 的 camera.path（由 camera_editor.html / AI 工具生成，
引擎与 Python 共用三次 Hermite 插值）；老场景没有 path 时回退到本文件 CAMERA_PATH。
每帧只改 time 参数 → 引擎自己求值相机 → 编码。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from camera_path import camera_at_time, normalize_path, sample_path  # noqa: E402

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


def ensure_path(scene: dict[str, Any]) -> float:
    """确保场景带 camera.path；老场景注入默认轨道。返回轨道时长（秒）。"""
    cam = scene.setdefault("camera", {})
    if not cam.get("path"):
        names = ("yaw", "distance", "height", "target_y", "fov")
        cam["path"] = normalize_path([
            {"t": row[0], **dict(zip(names, row[1:])), "easing": "smooth"}
            for row in CAMERA_PATH
        ])
        cam["path_duration"] = 3.0
        cam["path_loop"] = False
    return float(cam.get("path_duration", 3.0))


def render_frame(scene: dict[str, Any], frame_path: Path, tmp_scene: Path, time: float,
                 width: int = 0, height: int = 0) -> bool:
    s = json.loads(json.dumps(scene))
    tmp_scene.write_text(json.dumps(s, ensure_ascii=False), encoding="utf-8")
    # 真分辨率渲染：把宽高传给引擎，而不是先渲染 1280×720 再放大（那是假 4K）。
    env = os.environ.copy()
    if width and height:
        env["AGX_WIDTH"] = str(width)
        env["AGX_HEIGHT"] = str(height)
    r = subprocess.run(
        [str(BIN), str(frame_path), str(tmp_scene), str(time)],
        cwd=ROOT, capture_output=True, text=True, env=env,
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
    duration = ensure_path(scene)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="native_video_") as td:
        td_path = Path(td)
        tmp_scene = td_path / "frame_scene.json"
        # 渲染帧序列
        for i in range(args.frames):
            u = i / max(args.frames - 1, 1)
            t = u * duration
            cam = camera_at_time(scene, t) or sample_path(scene["camera"]["path"], u)
            frame = td_path / f"frame_{i:04d}.png"
            if not render_frame(scene, frame, tmp_scene, t, args.width, args.height):
                print(f"第 {i} 帧渲染失败", file=sys.stderr)
                return 1
            if (i + 1) % 12 == 0 or i == 0:
                # 自由相机返回 position/look_at，轨道相机返回 yaw/distance —— 两者都要能打日志
                if "position" in cam:
                    p = cam["position"]
                    print(f"  渲染 {i + 1}/{args.frames} 帧 (pos={p[0]:.0f},{p[1]:.0f},{p[2]:.0f})")
                else:
                    print(f"  渲染 {i + 1}/{args.frames} 帧 (yaw={cam['yaw']:.1f}° dist={cam['distance']:.1f})")

        # ffmpeg 编码：H.264 + yuv420p（通用兼容）
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-framerate", str(args.fps),
            "-i", str(td_path / "frame_%04d.png"),
            # 引擎已按目标尺寸真渲染；scale 保留仅作兜底（同尺寸时 ffmpeg 会直通）。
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
