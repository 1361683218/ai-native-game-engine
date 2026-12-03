#!/usr/bin/env python3
"""Game Maker（v7.4）——AI 自迭代闭环的统一 App。

用户要的闭环（一句话做出好游戏）：
  人说话 → LLM 生成 AGX 玩法代码 → validate_agx 自检(错了自动重试)
  → runtime 真玩(WASD) → AI 看画面+玩家轨迹自我诊断 → 改进代码 → 重跑 → ...

这不是出片工具，是 AI 导演 + AI 测试员 + 封闭语法校验 + 真运行时 的闭环。
复用 llm.py(对话/复盘) / game_runtime.py(daemon/输入/轨迹) / mcp_server(校验)。

用法：python3 tools/game_maker.py [--port 8768]
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import llm            # noqa: E402
import game_runtime as gr  # noqa: E402
import mcp_server as mcp   # noqa: E402
import contract as _contract  # noqa: E402

STATIC = Path(__file__).resolve().parent / "game_maker.html"
_guide = None  # 引导式对话 session（AI 主动问第一个问题）

# 对话生成 AGX 的 system prompt（比 llm.system_prompt 更聚焦"做游戏"）
MAKE_PROMPT = """你是 AGX 游戏程序员。用户说想要什么游戏，你直接写出完整可运行的 AGX 代码。

【输出】只输出一个 JSON 对象，不要 markdown：
{"title":"游戏名（中文6字内）","reason":"你的设计思路（中文一句）",
 "source":"完整 AGX 源码","preview":"玩法说明（中文一句）"}

【照抄这个骨架的结构（func 顶格！scene 块里只有 scene/quality）】
scene "游戏名":
    quality draft

func _ready():
    persist score = 0
    add_entity("ground", "plane", Vector3(0,0,0), scale=Vector3(20,1,20))
    add_entity("player", "cube", Vector3(0,1,0), color=Vector3(0,1,1), emissive=0.5)
    camera.distance = 12
    camera.height = 8

func _update(dt):
    if input_w == 1:
        player.position.z = player.position.z - 6 * dt
    if input_d == 1:
        player.position.x = player.position.x + 6 * dt

【AGX 语法铁律——写错会被 validate_agx 拒绝】
- 结构：scene "名字": / func _ready(): / func _update(dt): 三个都要有
- **func 必须顶格无缩进**！写成 `    func _ready():`（4空格）会编译"成功"但场景是空的
- **scene 块里只写 scene 声明 + quality/mood**，其它一律写到 func 里！
  `camera.height` / `camera.distance` / add_entity / persist 全是 func 内的语句，
  写在 scene 块里会报 "scene 没有属性 camera.height"
- 实体：add_entity("id", "cube"|"plane"|"sphere", Vector3(x,y,z), scale=Vector3(...), color=Vector3(...), emissive=0.5)
- 运行时引用实体按 id：`player.position.z = player.position.z - 5 * dt`（不要用 var 绑 add_entity！）
- 输入：`input_w`/`input_a`/`input_s`/`input_d`/`input_space`，按住=1
- 可写属性：position / scale / rotation / color / emissive / spin
- 相机：camera.distance / camera.height / camera.yaw / camera.target_y / camera.fov
- 计分/状态：在 _ready 用 `persist score = 0`，_update 里 `score = score + 1` 等
- 目标物：加几个发光 cube 当收集物，玩家靠近时（用坐标比较）加分
- 边界：用 min/max 限制玩家坐标别跑出地面
- 只写封闭词汇表里的东西；不确定的语法宁可不写

【做游戏不是出片】要有：玩家控制 + 明确目标 + 反馈（分数/颜色变化）。
画面质感：加 emissive 发光体、地面用大 plane、camera.height=8 左右俯视。"""


def validate(source: str) -> dict[str, Any]:
    """AGX 封闭语法校验——AI 写错了当场拒绝，不让坏代码进 runtime。"""
    return mcp.handle_tool("validate_agx", {"source": source}) or {}


def fitness_of(src: str) -> dict[str, Any]:
    """客观可玩性评分——AI 写完游戏必须看到这个，不再靠自己看图自评。"""
    try:
        from playability import evaluate as ev, learning_curve as lc, long_run_check as lrc
        check = ev(source=src, frames=120)
        curve = lc(source=src, episodes=8, frames=60)
        longrun = lrc(source=src, frames=350)
        return {
            "fitness": check.get("fitness"),
            "dimensions": check.get("dimensions", {}),
            "hints": check.get("hints", []),
            "anti_cheat": check.get("anti_cheat", {}),
            "learning_gain": curve.get("gain"),
            "learning_slope": curve.get("slope"),
            "mastery_space": curve.get("mastery_space"),
            "long_run_ok": longrun.get("ok"),
            "long_run_hint": longrun.get("hint"),
        }
    except Exception as e:  # noqa: BLE001
        return {"fitness": None, "error": f"{type(e).__name__}: {e}"}


def make_game(brief: str, image: str | None = None) -> dict[str, Any]:
    """人说话 → LLM 生成 AGX → 校验(失败自动重试2次) → 启动 runtime。"""
    if not llm.available():
        return {"ok": False, "error": "没配 LLM", "next": "配 LLM_API_KEY 或 llm_config.json"}
    cfg = llm.config()
    # 生成前必读历史契约——RSIGame 机制：同样的错误不许犯第二次
    system = MAKE_PROMPT
    c = _contract.Contract.load()
    contract_text = c.as_prompt()
    if contract_text:
        system = system + "\n\n" + contract_text
    user = f"做一个游戏：{brief}。直接输出完整 AGX 源码 JSON。"
    last_err = ""
    for attempt in range(3):
        try:
            if cfg.get("protocol") == "anthropic":
                raw = llm._call_anthropic(cfg, user, system=system)
            else:
                raw = llm._call_openai(cfg, user, image=image, custom_system=system)
            parsed = llm._parse_json(raw)
            src = parsed.get("source", "")
            if "func _update" not in src:
                raise ValueError("源码缺 func _update")
            check = validate(src)
            if not check.get("ok", True):
                last_err = f"校验失败: {check.get('error','')} / {check.get('next','')}"
                user = f"上次代码有错：{last_err}\n请重写完整 AGX 源码 JSON，修掉这个错误。"
                continue
            # 语义自检：validate 只查语法，不查"func 缩进在 scene 内"这类静默失败。
            # 编译后没实体 = 空场景 = AI 代码白写了——必须打回重写。
            compiled = mcp.handle_tool("compile_agx", {"source": src}) or {}
            ents = (compiled.get("scene") or {}).get("entities") or []
            if not ents:
                last_err = "编译通过但场景没有任何实体（func 可能缩进在 scene 块内，或 add_entity 没执行）"
                user = (f"上次代码的问题：{last_err}\n"
                        "注意 AGX 语法：scene 声明后，func _ready(): 和 func _update(dt): 必须顶格无缩进！"
                        "请重写完整 AGX 源码 JSON。")
                continue
            # 校验通过 → 启动 runtime
            r = gr.start(src)
            if not r.get("ok"):
                last_err = f"运行时启动失败: {r.get('error','')}"
                user = f"代码能编译但运行时报错：{last_err}\n请重写完整 AGX 源码 JSON。"
                continue
            # 运行时自检：跑 3 帧，抓编译期查不出的 VM 错误（未定义变量等）
            for _ in range(3):
                gr.step()
            if gr.LAST_ERROR:
                last_err = f"VM 运行错误: {gr.LAST_ERROR}"
                user = (f"代码能编译但一运行就报错：{last_err}\n"
                        "常见原因：_update 里用了没定义的变量。所有变量必须在 _ready 用 persist 定义。"
                        "请重写完整 AGX 源码 JSON。")
                continue
            fitness = fitness_of(src)
            # 对抗体检 + 漏洞写入持久契约（下轮必读）
            from playability import adversarial_regret
            adv = adversarial_regret(src, frames=90)
            c.add_from_regret(adv)
            c.add_from_fitness(fitness)
            c.save()
            fitness["adversarial"] = adv
            return {"ok": True, "title": parsed.get("title", "新游戏"),
                    "reason": parsed.get("reason", ""), "preview": parsed.get("preview", ""),
                    "attempts": attempt + 1, "source": src, "frame": r.get("frame"),
                    "fitness": fitness}
        except Exception as e:  # noqa: BLE001
            last_err = f"{type(e).__name__}: {e}"
    return {"ok": False, "error": f"3 次都没成功，最后错误: {last_err[:300]}"}


def improve_game(image: str | None = None) -> dict[str, Any]:
    """AI 复盘：看画面+轨迹 → 改代码 → 编译/运行自检 → 失败自动重试（最多3次）。"""
    if not llm.available():
        return {"ok": False, "error": "没配 LLM"}
    source = gr.GAME.read_text(encoding="utf-8") if gr.GAME.exists() else ""
    if not source:
        return {"ok": False, "error": "当前没有游戏", "next": "先说一句话生成游戏"}
    good_source = source if not gr.LAST_ERROR else None  # 只在场景健康时才当回滚点
    # 把上一版客观分数带进复盘 prompt——AI 第一次能看到"玩家有没有进步"
    prev_fitness = fitness_of(source)
    extra = ""
    if prev_fitness.get("fitness") is not None:
        extra = (f"上一版客观评分: {prev_fitness['fitness']}/100；"
                 f"学习增益 gain={prev_fitness.get('learning_gain')} "
                 f"({prev_fitness.get('mastery_space')})。\n"
                 + "改进建议: " + "; ".join(prev_fitness.get("hints", [])[:3]))
    last_err = ""
    src = ""
    for attempt in range(3):
        r = llm.review_game(source, gr.TRAJECTORY, gr.FPS, image=image, extra=extra)
        if not r.get("ok"):
            return r
        src = r["source"]
        check = validate(src)
        if not check.get("ok", True):
            last_err = f"校验失败: {check.get('error','')}"
            extra = last_err
            continue
        compiled = mcp.handle_tool("compile_agx", {"source": src}) or {}
        if not (compiled.get("scene") or {}).get("entities"):
            last_err = "编译出空场景（func 可能缩进在 scene 块内）"
            extra = last_err
            continue
        start_r = gr.start(src)
        if not start_r.get("ok"):
            last_err = f"启动失败: {start_r.get('error','')}"
            extra = last_err
            continue
        # 编译过 ≠ 能跑：跑 3 帧抓 VM 错误（未定义变量等）
        for _ in range(3):
            gr.step()
        if gr.LAST_ERROR:
            last_err = f"VM 运行错误: {gr.LAST_ERROR}"
            extra = last_err
            continue
        fitness = fitness_of(src)
        return {"ok": True, "title": r["title"], "reason": r["reason"],
                "preview": r["preview"], "source": src, "attempts": attempt + 1,
                "fitness": fitness, "previous_fitness": prev_fitness}
    # 失败回滚：绝不能把一个跑不起来的坏场景留给用户
    if good_source:
        gr.start(good_source)
    return {"ok": False, "error": "AI 复盘改了 3 次都没跑起来",
            "detail": last_err, "rolled_back": bool(good_source),
            "next": "已回滚到上一个能跑的版本；再点一次复盘重试"}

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
            self._json({"ok": True, "running": gr._running, "frame": gr.FRAME_NO,
                        "fps": gr.FPS, "player": gr.LAST_PLAYER, "held": sorted(gr.HELD),
                        "error": gr.LAST_ERROR, "trajectory": gr.TRAJECTORY[-40:],
                        "source": gr.GAME.read_text(encoding="utf-8") if gr.GAME.exists() else "",
                        "llm": llm.available()})
        elif p == "/api/frame":
            if not gr.LAST_PNG:
                self._json({"ok": False, "error": "未出帧"})
            else:
                self._json({"ok": True, "frame": gr.FRAME_NO, "fps": gr.FPS,
                            "png": "/png/" + Path(gr.LAST_PNG).name,
                            "player": gr.LAST_PLAYER, "error": gr.LAST_ERROR})
        elif p.startswith("/png/"):
            name = p[len("/png/"):]
            fp = (gr.FRAMES / name).resolve()
            if fp.suffix == ".png" and str(fp).startswith(str(gr.FRAMES.resolve())) and fp.exists():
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
        if p == "/api/guide/start":
            # AI 主动问第一个问题——不让用户面对空白输入框
            from guide import Guide
            global _guide
            _guide = Guide(initial_brief=str(body.get("initial_brief", "")) or None)
            q = _guide.next_question()
            if q is None:
                self._json({"ok": True, "status": "done", "brief": _guide.brief()})
            else:
                self._json({"ok": True, "status": "asking", "question": q})
        elif p == "/api/guide/answer":
            from guide import Guide
            if "_guide" not in globals() or _guide is None:
                self._json({"ok": False, "error": "先调 /api/guide/start"}, 400)
                return
            r = _guide.answer(str(body.get("answer", "")))
            q = _guide.next_question()
            if q is not None:
                r["next_question"] = q
            else:
                r["status"] = "done"
                r["brief"] = _guide.brief()
                r["suggested_genes"] = _guide.spec().get("suggested_genes", [])
            self._json(r)
        elif p == "/api/make":
            png = gr.LAST_PNG if gr.LAST_PNG and Path(gr.LAST_PNG).exists() else None
            self._json(make_game(str(body.get("brief", "")), image=png))
        elif p == "/api/improve":
            png = gr.LAST_PNG if gr.LAST_PNG and Path(gr.LAST_PNG).exists() else None
            self._json(improve_game(image=png))
        elif p == "/api/key":
            key = str(body.get("key", "")).lower()
            if body.get("down"):
                gr.HELD.add(key)
            else:
                gr.HELD.discard(key)
            self._json({"ok": True, "held": sorted(gr.HELD)})
        elif p == "/api/stop":
            gr.stop()
            self._json({"ok": True})
        else:
            self._json({"ok": False, "error": "404"}, 404)


def main() -> int:
    ap = argparse.ArgumentParser(description="Game Maker AI 自迭代闭环")
    ap.add_argument("--port", type=int, default=8768)
    args = ap.parse_args()
    threading.Thread(target=gr.loop, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    srv.daemon_threads = True
    print(f"  Game Maker: http://127.0.0.1:{args.port}")
    print(f"  LLM: {'已配置' if llm.available() else '未配置（生成游戏会失败）'}")
    print("  Ctrl+C 退出")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        gr.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
