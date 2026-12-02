#!/usr/bin/env python3
"""人类场景编辑器（v7.0）——浏览器 GUI + 本地 HTTP bridge。

补上引擎缺的那一块：AI 用 MCP，人用这个。两者通过 scene.json 双向打通：
- 人：浏览器里改实体/材质/灯光 → 点渲染实时看 → 导出 scene.json
- AI：load_scene(path) 读入继续改 → save_scene → 人刷新载入

不重造 UE 编辑器：只做"能看的场景编辑"——列表 + 参数面板 + 实时预览。
复用同一个 mcp_server.handle_tool，所有校验/诊断/材质/配方能力自动available。

用法：
  python3 tools/scene_editor.py [--port 8765] [--scene path/to/scene.json]
  然后浏览器打开 http://127.0.0.1:8765
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import mcp_server as mcp  # noqa: E402

STATIC = Path(__file__).resolve().parent / "scene_editor.html"
WORK = ROOT / "projects" / ".editor"
WORK.mkdir(parents=True, exist_ok=True)
EXPORT = WORK / "edited_scene.json"
LOCK = threading.Lock()


def tool(name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    """线程安全地调 MCP 工具（bridge 是长驻进程，_current 共享）。"""
    with LOCK:
        try:
            r = mcp.handle_tool(name, args or {})
            if not isinstance(r, dict):
                return {"ok": bool(r), "raw": str(r)}
            return r
        except Exception as e:  # noqa: BLE001 - bridge 要把异常变成前端可读错误
            return {"ok": False, "error": f"{type(e).__name__}: {e}",
                    "next": "检查参数格式；或重载场景"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:  # 静默，避免刷屏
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
            self._json(tool("scene_state"))
        elif p == "/api/capabilities":
            self._json({"ok": True, "tools": [t["name"] for t in mcp.TOOLS],
                        "materials": ["none", "marble", "brick", "wood", "terrazzo"],
                        "recipes": ["none", "noise", "stripe", "gradient", "cells"]})
        elif p.startswith("/png/"):
            # 只服务 projects/ 下的 png，防目录穿越
            name = p[len("/png/"):]
            fp = (ROOT / "projects" / name).resolve()
            if fp.suffix == ".png" and str(fp).startswith(str((ROOT / "projects").resolve())) and fp.exists():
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
        if p == "/api/call":
            name, args = body.get("tool", ""), body.get("args", {})
            if name not in {t["name"] for t in mcp.TOOLS}:
                self._json({"ok": False, "error": f"未知工具 {name}"}, 400)
                return
            r = tool(name, args)
            # 任何改动后同步导出，保证"人改完 AI 能 load_scene(path) 接手"
            if name in ("patch_scene", "apply_patch", "load_scene", "new_scene", "undo", "add_component"):
                cur = getattr(mcp, "_current", None)
                if cur:
                    EXPORT.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
                    r["exported"] = str(EXPORT)
            self._json(r)
        elif p == "/api/export":
            cur = getattr(mcp, "_current", None)
            if not cur:
                self._json({"ok": False, "error": "当前无场景"})
                return
            EXPORT.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
            self._json({"ok": True, "path": str(EXPORT), "scene": cur})
        elif p == "/api/import":
            text = body.get("text", "")
            try:
                scene = json.loads(text)
            except json.JSONDecodeError as e:
                self._json({"ok": False, "error": f"JSON 解析失败: {e}"})
                return
            # bridge 与 MCP 同进程，直接替换当前场景（load_scene 只吃磁盘路径）
            with LOCK:
                mcp._current = scene
            EXPORT.write_text(json.dumps(scene, ensure_ascii=False, indent=2), encoding="utf-8")
            self._json({"ok": True, "imported": True,
                        "entities": len(scene.get("entities", [])),
                        "exported": str(EXPORT)})
        else:
            self._json({"ok": False, "error": "404"}, 404)


def main() -> int:
    ap = argparse.ArgumentParser(description="人类场景编辑器（浏览器 GUI）")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--scene", help="启动时载入的 scene.json 路径")
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    if args.scene:
        tool("load_scene", {"name": args.scene})
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}"
    print(f"  场景编辑器: {url}")
    print(f"  导出场景:   {EXPORT}")
    print("  Ctrl+C 退出")
    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
