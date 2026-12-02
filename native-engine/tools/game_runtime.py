#!/usr/bin/env python3
"""Game Runtime（v7.3）——让浏览器里的游戏真的能玩。

链路：浏览器 WASD → HTTP → 本 bridge → daemon 子进程(长驻 GPU) → VM _update → PNG → 浏览器

为什么需要 daemon：离屏 CLI 每次重启 GPU 要 0.27s（3.7 FPS）；daemon 复用 GPU 后
0.05s/帧（20 FPS）。window.rs 已证明链路可行，但它开原生窗口——浏览器需要 PNG 流。

用法：python3 tools/game_runtime.py [--port 8767]
  POST /api/start  {"source": "...agx 源码..."}   启动/重启游戏
  POST /api/key    {"key":"w","down":true}        按键状态
  GET  /api/frame                                 取当前帧（含 PNG URL + 玩家坐标）
  GET  /api/state                                 运行状态
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "game_runtime.html"
WORK = ROOT / "projects" / ".runtime"
WORK.mkdir(parents=True, exist_ok=True)
GAME = WORK / "game.agx"
FRAMES = WORK / "frames"
FRAMES.mkdir(parents=True, exist_ok=True)
BIN = ROOT / "target" / "release" / "native-engine"

LOCK = threading.Lock()
PROC: subprocess.Popen | None = None
HELD: set[str] = set()
FRAME_NO = 0
LAST_PNG = ""
LAST_PLAYER: Any = [0, 0, 0]
LAST_ERROR = ""
TRAJECTORY: list[dict] = []   # 最近 N 帧玩家状态，给 AI 复盘"玩家怎么动的"
FPS = 0.0
_last_time = 0.0
_running = False


def stop() -> None:
    global PROC, _running
    with LOCK:
        if PROC:
            try:
                PROC.stdin.close()
            except Exception:
                pass
            try:
                PROC.terminate()
                PROC.wait(timeout=3)
            except Exception:
                pass
            PROC = None
        _running = False


def start(source: str) -> dict[str, Any]:
    global PROC, HELD, FRAME_NO, LAST_PNG, LAST_PLAYER, LAST_ERROR, TRAJECTORY, _running
    stop()
    if not BIN.exists():
        return {"ok": False, "error": f"引擎未编译: {BIN}", "next": "cargo build --release --bin native-engine"}
    GAME.write_text(source, encoding="utf-8")
    HELD.clear(); FRAME_NO = 0; LAST_PNG = ""; LAST_PLAYER = [0, 0, 0]; LAST_ERROR = ""
    TRAJECTORY.clear()
    try:
        import os
        env = dict(os.environ)
        env["AGX_WIDTH"] = "640"   # 游戏预览够用，PNG 编码快 4 倍
        env["AGX_HEIGHT"] = "360"
        PROC = subprocess.Popen(
            [str(BIN), str(GAME), "--daemon", "--out", str(FRAMES)],
            env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, cwd=str(ROOT),
        )
        line = PROC.stdout.readline().strip()
        if not line.startswith("DAEMON_READY"):
            err = (line or "无输出")[:300]
            PROC = None
            return {"ok": False, "error": f"daemon 启动失败: {err}",
                    "next": "检查 .agx 源码；编译期错误会在这里显示"}
        _running = True
        # 预热一帧（首帧含 GPU pipeline 编译 ~0.4s）
        step()
        return {"ok": True, "frame": FRAME_NO, "png": LAST_PNG, "player": LAST_PLAYER}
    except Exception as e:  # noqa: BLE001
        PROC = None
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def step() -> dict[str, Any]:
    """发一帧输入给 daemon，同步等结果。"""
    global FRAME_NO, LAST_PNG, LAST_PLAYER, LAST_ERROR, FPS, _last_time
    if not PROC or PROC.poll() is not None:
        return {"ok": False, "error": "游戏未运行"}
    with LOCK:
        t0 = time.time()
        try:
            req = {"held": sorted(HELD), "dt": 1.0 / 30.0}
            PROC.stdin.write(json.dumps(req) + "\n")
            PROC.stdin.flush()
            # daemon 会打印若干日志行，只认 {"ok":...} 开头的结果行
            result = None
            for _ in range(20):
                line = PROC.stdout.readline()
                if not line:
                    break
                if line.startswith('{"ok"'):
                    result = json.loads(line)
                    break
            if result is None:
                return {"ok": False, "error": "daemon 没返回结果"}
            if not result.get("ok"):
                LAST_ERROR = result.get("error", "")
                return {"ok": False, "error": LAST_ERROR}
            FRAME_NO = result.get("frame", FRAME_NO + 1)
            LAST_PNG = result.get("png", "")
            LAST_PLAYER = result.get("player", LAST_PLAYER)
            TRAJECTORY.append({"frame": FRAME_NO, "pos": LAST_PLAYER,
                               "held": sorted(HELD), "t": round(FRAME_NO / 30.0, 2)})
            if len(TRAJECTORY) > 120:   # 保留最近 4 秒
                TRAJECTORY.pop(0)
            LAST_ERROR = ""
            dt = time.time() - _last_time
            FPS = round(1.0 / dt, 1) if dt > 0 else 0.0
            _last_time = time.time()
            return {"ok": True, "frame": FRAME_NO, "fps": FPS}
        except Exception as e:  # noqa: BLE001
            LAST_ERROR = f"{type(e).__name__}: {e}"
            return {"ok": False, "error": LAST_ERROR}


# 默认可玩小游戏：WASD 移动方块，边界限制
DEFAULT_GAME = '''scene "playable-demo":
    quality draft
func _ready():
    add_entity("player", "cube", Vector3(0,1,0), scale=Vector3(1,1,1), color=Vector3(0.4,0.8,1.0), emissive=0.4)
    add_entity("ground", "plane", Vector3(0,0,0), scale=Vector3(24,1,24))
    camera.distance = 12
    camera.height = 8
func _update(dt):
    if input_w == 1:
        player.position.z = player.position.z - 6 * dt
    if input_s == 1:
        player.position.z = player.position.z + 6 * dt
    if input_a == 1:
        player.position.x = player.position.x - 6 * dt
    if input_d == 1:
        player.position.x = player.position.x + 6 * dt
'''


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        pass

    def _send(self, code: int, data: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, obj: dict[str, Any], code: int = 200) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self) -> None:
        p = urlparse(self.path).path
        if p in ("/", "/index.html"):
            self._send(200, STATIC.read_bytes(), "text/html; charset=utf-8")
        elif p == "/api/state":
            self._json({"ok": True, "running": _running, "frame": FRAME_NO,
                        "fps": FPS, "player": LAST_PLAYER, "held": sorted(HELD),
                        "error": LAST_ERROR, "trajectory": TRAJECTORY[-40:],
                        "source": GAME.read_text(encoding="utf-8") if GAME.exists() else ""})
        elif p == "/api/frame":
            if not LAST_PNG:
                self._json({"ok": False, "error": "未出帧"})
            else:
                self._json({"ok": True, "frame": FRAME_NO, "fps": FPS,
                            "png": "/png/" + Path(LAST_PNG).name,
                            "player": LAST_PLAYER, "error": LAST_ERROR})
        elif p.startswith("/png/"):
            name = p[len("/png/"):]
            fp = (FRAMES / name).resolve()
            if fp.suffix == ".png" and str(fp).startswith(str(FRAMES.resolve())) and fp.exists():
                self._send(200, fp.read_bytes(), "image/png")
            else:
                self._json({"ok": False, "error": "PNG 不存在"}, 404)
        else:
            self._json({"ok": False, "error": "404"}, 404)

    def do_POST(self) -> None:
        p = urlparse(self.path).path
        length = int(self.headers.get("Content-Length", "0"))
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._json({"ok": False, "error": "JSON 无效"}, 400)
            return
        if p == "/api/start":
            self._json(start(str(body.get("source") or DEFAULT_GAME)))
        elif p == "/api/key":
            key = str(body.get("key", "")).lower()
            if body.get("down"):
                HELD.add(key)
            else:
                HELD.discard(key)
            self._json({"ok": True, "held": sorted(HELD)})
        elif p == "/api/step":
            self._json(step())
        elif p == "/api/stop":
            stop()
            self._json({"ok": True})
        else:
            self._json({"ok": False, "error": "404"}, 404)


# 后台自动推进帧循环（浏览器只需发按键，不用自己调 step）
def loop(fps: int = 20) -> None:
    global _last_time
    _last_time = time.time()
    while True:
        if _running:
            step()
        else:
            time.sleep(0.1)


def main() -> int:
    ap = argparse.ArgumentParser(description="Game Runtime 浏览器游戏服务")
    ap.add_argument("--port", type=int, default=8767)
    args = ap.parse_args()
    threading.Thread(target=loop, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"  Game Runtime: http://127.0.0.1:{args.port}")
    print("  Ctrl+C 退出")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
