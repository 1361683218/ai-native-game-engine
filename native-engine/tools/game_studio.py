#!/usr/bin/env python3
"""Game Studio（v7.1）——引导式 AI 游戏创作 App 的第一版。

产品目标（用户原话）：人点进 app，完全不懂做游戏，一直点"确定"就出一款
画质/玩法/质感都好的游戏；也可以随时切 GUI 改场景/代码、跟 AI 对话提方案。

本版实现"一直点确定"的核心循环：
  4 步向导：题材(模板) → 氛围(天空/雾) → 运镜(路径) → 出片(渲染)
  每步：AI 给出【提案 + 理由】，人点「确定 ✓」才执行；不满意换一个。
  对话区：人说意图 → AI 匹配成可执行提案 → 人点确定。
  AI 全程通过 mcp_server 的 _current 读人的改动，提案基于当前场景。

不重造引擎：所有执行都走 mcp_server.handle_tool（60 个工具）。
用法：python3 tools/game_studio.py [--port 8766]
"""
from __future__ import annotations

import argparse
import json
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

STATIC = Path(__file__).resolve().parent / "game_studio.html"
WORK = ROOT / "projects" / ".studio"
WORK.mkdir(parents=True, exist_ok=True)
PROJECT = WORK / "current_game.json"
LOCK = threading.Lock()

# AI 提案的理由库——让"点确定"有质感，不是盲点
REASONS = {
    "shrine": "水晶神殿有明确的视觉焦点和纵深，延迟渲染下质感最稳，适合当第一版底子。",
    "showcase": "模型展台聚焦单一主体，最快出高精度特写，材质细节看得清。",
    "void-garden": "虚空花园冷暖对比强，氛围感拉满，适合展示光照能力。",
    "asset-gallery": "资产陈列馆一次展示 5 个 PBR 模型，内容最丰富。",
    "golden-hour": "黄金时刻的暖光让材质质感最讨喜，人眼第一印象最好。",
    "blue-hour": "蓝调时刻冷色氛围，配合发光体对比强烈，电影感足。",
    "clear-noon": "正午clear天光，看得最清楚，适合展示几何细节。",
    "arc_reveal": "绕拍揭示是从侧后方转到正面，最能展示场景全貌和纵深。",
    "dolly_in": "推轨定格特写，把注意力锁在主体上，收尾干净。",
    "crane_up": "升降俯瞰展示整体布局，适合大而全的场景。",
    "orbit_hero": "环绕主体 120°，模型展示的经典运镜。",
}


def call(name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    with LOCK:
        try:
            r = mcp.handle_tool(name, args or {})
            # 工具可能返回 bool/None（不是 dict）——统一成 dict，否则下游 .get 崩
            if not isinstance(r, dict):
                return {"ok": bool(r), "raw": str(r)}
            return r
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def sync() -> None:
    cur = getattr(mcp, "_current", None)
    if cur:
        PROJECT.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")


def proposal(kind: str) -> dict[str, Any]:
    """AI 生成下一步提案（基于当前场景状态）。"""
    state = call("scene_state").get("scene") or {}
    if kind == "theme":
        tpls = call("scene_templates").get("templates", [])
        # 第一个模板作为默认推荐（水晶神殿），其余作为备选
        return {"ok": True, "step": "theme", "title": "选个题材当底子",
                "ai_says": "我建议从现成的高质量场景起步，再往上叠氛围和运镜——比从空场景搭稳得多。",
                "choices": [{"value": t["name"], "label": t["name"],
                             "desc": t.get("description", ""),
                             "reason": REASONS.get(t["name"], "成熟模板，开箱即用"),
                             "meta": f"{t.get('entities','?')} 实体 · {t.get('lights','?')} 灯"}
                            for t in tpls],
                "tool": "load_template", "arg": "name"}
    if kind == "mood":
        skies = call("sky_presets").get("presets", [])
        fogs = call("fog_presets").get("presets", [])
        return {"ok": True, "step": "mood", "title": "定个氛围",
                "ai_says": "氛围决定第一眼的质感。我推荐黄金时刻——暖光下材质最讨喜。",
                "choices": [{"value": "sky:" + s["name"], "label": "天空 · " + s["name"],
                             "desc": f"时刻 {s['config'].get('time_of_day','?')}，云量 {s['config'].get('cloud_cover','?')}",
                             "reason": REASONS.get(s["name"], "换一种光线气质"), "meta": "sky"}
                            for s in skies[:6]] +
                           [{"value": "fog:" + f["name"], "label": "雾 · " + f["name"],
                             "desc": f"密度 {f['fields'].get('fog.density','?')}",
                             "reason": "加空间层次和空气感", "meta": "fog"}
                            for f in fogs[:5]],
                "tool": "patch_scene", "arg": "choice"}
    if kind == "camera":
        cams = call("camera_path_presets").get("presets", [])
        return {"ok": True, "step": "camera", "title": "挑个运镜",
                "ai_says": "运镜让静态场景变成'作品'。绕拍揭示最有电影感，我建议先试这个。",
                "choices": [{"value": c["name"], "label": c["name"],
                             "desc": c.get("description", ""),
                             "reason": REASONS.get(c["name"], "另一种镜头语言"),
                             "meta": f"{c.get('duration','?')}s · {c.get('keyframes','?')} 关键帧"}
                            for c in cams],
                "tool": "patch_scene", "arg": "camera_path_preset"}
    if kind == "finish":
        ents = len(state.get("entities", []))
        return {"ok": True, "step": "finish", "title": "可以出片了",
                "ai_says": f"场景已有 {ents} 个实体，题材/氛围/运镜都定了。点确定渲染，之后随时能回来改。",
                "choices": [{"value": "render", "label": "渲染出片", "desc": "1280×720 最终画面",
                             "reason": "用引擎本体渲染，所见即所得", "meta": "PNG"}],
                "tool": "render", "arg": "name"}
    return {"ok": False, "error": f"未知提案类型 {kind}"}


def apply_choice(step: str, value: str) -> dict[str, Any]:
    """人点确定后执行。"""
    if step == "theme":
        r = call("load_template", {"name": value})
    elif step == "mood":
        if value.startswith("sky:"):
            r = call("patch_scene", {"sky_preset": value[4:]})
        else:
            r = call("patch_scene", {"set": {"fog.density": 0.035}})
    elif step == "camera":
        r = call("patch_scene", {"camera_path_preset": value})
    elif step == "finish":
        r = call("render", {"name": "studio", "time": 1.5})
    else:
        r = {"ok": False, "error": f"未知步骤 {step}"}
    sync()
    return r


# 对话意图 → 可执行提案（规则版；接 LLM 时替换这里即可）
def chat_propose(text: str) -> dict[str, Any]:
    t = text.lower()
    if any(k in t for k in ("粒子", "萤火", "火花", "particle")):
        return {"ok": True, "title": "加点氛围粒子", "ai_says": "萤火粒子能在不动主体的情况下显著提升氛围感。",
                "tool": "patch_scene", "args": {"particle_preset": "fireflies"},
                "preview": "加 220 个萤火粒子，缓慢上升"}
    if any(k in t for k in ("亮", "曝光", "暗")):
        return {"ok": True, "title": "调整曝光", "ai_says": "当前画面偏暗的话，提一点曝光最快见效。",
                "tool": "patch_scene", "args": {"set": {"post.exposure": 1.4}},
                "preview": "曝光 → 1.4"}
    if any(k in t for k in ("雾", "fog", "朦胧")):
        return {"ok": True, "title": "加晨雾", "ai_says": "晨雾能拉开前后景层次。",
                "tool": "patch_scene", "args": {"set": {"fog.density": 0.035}},
                "preview": "雾密度 → 0.035"}
    if any(k in t for k in ("转", "镜头", "运镜", "环绕")):
        return {"ok": True, "title": "换环绕运镜", "ai_says": "环绕主体 120° 最能展示细节。",
                "tool": "patch_scene", "args": {"camera_path_preset": "orbit_hero"},
                "preview": "套用 orbit_hero 运镜"}
    return {"ok": True, "title": "我先按默认来", "ai_says": "没完全听懂，我建议先渲染看看现在的状态，再决定改什么。",
            "tool": "render", "args": {"name": "studio", "time": 1.5}, "preview": "渲染当前场景"}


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
        elif p == "/api/proposal":
            kind = urlparse(self.path).query.split("=", 1)[-1] or "theme"
            self._json(proposal(kind))
        elif p == "/api/state":
            self._json({"ok": True, "scene": call("scene_state").get("scene")})
        elif p.startswith("/png/"):
            name = p[len("/png/"):]
            fp = (ROOT / "projects" / name).resolve()
            base = (ROOT / "projects").resolve()
            if fp.suffix == ".png" and str(fp).startswith(str(base)) and fp.exists():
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
        if p == "/api/apply":
            r = apply_choice(str(body.get("step", "")), str(body.get("value", "")))
            r["exported"] = str(PROJECT)
            self._json(r)
        elif p == "/api/chat":
            # v7.2：接真 LLM——听懂"做个赛博朋克跑酷游戏"这种完整需求；
            # 无 key 自动降级到规则版，App 照样能跑
            import llm
            text = str(body.get("text", ""))
            # 附上当前渲染图——多模态模型能"看到"画面再提方案（不是瞎改）
            png = ROOT / "projects" / "studio" / "render.png"
            image = str(png) if png.exists() else None
            result = llm.propose(text, fallback=chat_propose, image=image)
            result["llm_available"] = llm.available()
            result["saw_image"] = bool(image)
            self._json(result)
        elif p == "/api/chat-apply":
            # 支持单步(规则版)和多步 plan(LLM 版)
            steps = body.get("plan")
            if not steps:
                steps = [{"tool": body.get("tool", ""), "args": body.get("args", {})}]
            results = []
            for step in steps:
                r = call(str(step.get("tool", "")), step.get("args") or {})
                results.append({"tool": step.get("tool"), "ok": r.get("ok"),
                                "error": r.get("error")})
                if not r.get("ok"):
                    break  # 任一步失败就停，不带着坏状态继续
                if r.get("png"):
                    body["_last_png"] = r["png"]
            sync()
            r = {"ok": all(s["ok"] for s in results), "steps": results,
                 "exported": str(PROJECT)}
            if body.get("_last_png"):
                r["png"] = body["_last_png"]
            self._json(r)
        else:
            self._json({"ok": False, "error": "404"}, 404)


def main() -> int:
    ap = argparse.ArgumentParser(description="Game Studio 引导式创作 App")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}"
    print(f"  Game Studio: {url}")
    print(f"  工程文件:    {PROJECT}")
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
