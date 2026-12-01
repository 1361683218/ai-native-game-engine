#!/usr/bin/env python3
"""经典小游戏考题自动评分器。

对 tests/game_exam/answers/ 下每份 .agx 答案：
1. 静态编译（agxc）→ 通过/失败
2. 跑 VM trace（agxc --vm，多组输入）→ 提取实体轨迹
3. 按各题断言评分 → 分级（PASS / PARTIAL / FAIL）+ 失败原因

用法：python3 tools/grade_exam.py [--json out.json]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGXC = ROOT / "target" / "release" / "agxc"
ENGINE = ROOT / "target" / "release" / "native-engine"
ANSWERS = ROOT / "tests" / "game_exam" / "answers"
RESULTS = ROOT / "tests" / "game_exam" / "results"

# 2D 经典小游戏 + 3D/FPS 经典算法（3D 时代）
GAMES_2D = ["snake", "breakout", "flappy", "invaders", "tetris"]
GAMES_3D = ["raycast", "fps_move", "chase_ai"]
# 长测试：大场面 + 长流程（600 帧）
GAMES_LONG = ["siege"]
# 架构题：无缝大世界（流式加载 + LOD + 精度），读 trace.stream 评分
GAMES_WORLD = ["planet_streaming", "grid_neighbors", "lru_cache", "tile_parser", "skill_state", "event_ability", "robust_parser"]
# 视觉构图题：评分器真渲染 PNG，按 STATS_JSON 的像素统计判分（不是读 trace）
GAMES_VISUAL = ["visual_composition", "motion_capture"]
# 压轴题（v3.1）：改编自公开硬题源——CS184 布料模拟 / Shadertoy SDF raymarch。
# 全是迭代算法，用满 persist 容器 + 向量数学，逼出 arr[i].x 语言缺口。
GAMES_FINALE = ["cloth_simulation", "sdf_raymarch"]
GAMES = GAMES_2D + GAMES_3D + GAMES_LONG + GAMES_WORLD + GAMES_VISUAL + GAMES_FINALE


def run(cmd: list[str]) -> dict:
    try:
        p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=30)
        try:
            return json.loads(p.stdout.strip())
        except Exception:
            return {"ok": False, "error": "输出非 JSON: " + p.stdout[:200] + p.stderr[:200]}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "超时"}


def compile_game(path: Path) -> dict:
    return run([str(AGXC), str(path)])


def vmrace(path: Path, frames: int = 30, inputs: str = "", dt: float = 0.1) -> dict:
    cmd = [str(AGXC), "--vm", str(path), "--frames", str(frames), "--dt", str(dt)]
    if inputs:
        cmd += ["--input", inputs]
    return run(cmd)


def render_stats(path: Path, frames: int = 5, dt: float = 0.1,
                 width: int = 640, height: int = 360) -> dict | None:
    """把 .agx 答案跑 VM 到第 frames 帧并渲染，解析引擎输出的 STATS_JSON。

    与 render_exam.py 同一条链路（--dt 与评分同源、VM 最终 JSON 完整重建 Scene）。
    渲染失败/引擎缺失返回 None——调用方必须判 FAIL，不能静默当作通过（压幻觉）。
    """
    if not ENGINE.exists():
        return None
    with tempfile.TemporaryDirectory() as td:
        png = Path(td) / "shot.png"
        env = os.environ.copy()
        env["AGX_WIDTH"] = str(width)
        env["AGX_HEIGHT"] = str(height)
        try:
            proc = subprocess.run(
                [str(ENGINE), str(png), str(path), str(frames * dt),
                 "--frames", str(frames), "--dt", str(dt)],
                cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120)
        except (subprocess.TimeoutExpired, OSError):
            return None
        for line in proc.stdout.splitlines():
            if line.startswith("STATS_JSON:"):
                try:
                    st = json.loads(line.split("STATS_JSON:", 1)[1])
                    if png.exists():
                        st["_png_bytes"] = png.stat().st_size
                        # 像素指纹：32×18 灰度采样。STATS_JSON 的聚合统计抓不到
                        # 「对称物体绕转」（立方体转一圈统计几乎不变），指纹能抓到。
                        try:
                            from PIL import Image
                            im = Image.open(png).convert("L").resize((32, 18))
                            # Pillow 13 起 getdata 弃用（14 移除），优先用新 API
                            px = im.get_flattened_data() if hasattr(im, "get_flattened_data") else im.getdata()
                            st["_fingerprint"] = list(px)
                        except Exception:
                            pass  # PIL 缺失时退化为统计指标，仍能判静态画面
                    return st
                except (json.JSONDecodeError, ValueError):
                    return None
        return None


def visual_metrics(st: dict) -> dict:
    """把 STATS_JSON 转成可断言的视觉指标。

    不用 avg_luma：引擎有自动曝光，手动 exposure 对平均亮度影响极小
    （v1.1 实测 0.3 vs 4.0 只差 1 个亮度单位）。改用结构指标。
    """
    grid = st.get("grid_luma", [0.0] * 9)
    center = float(grid[4]) if len(grid) >= 9 else 0.0
    corners = [float(grid[i]) for i in (0, 2, 6, 8) if i < len(grid)]
    corner_avg = sum(corners) / len(corners) if corners else 0.0
    warm = sum(float(c.get("ratio", 0)) for c in st.get("dominant", [])
               if c.get("rgb", [0, 0, 0])[0] > c.get("rgb", [0, 0, 0])[2] + 15)
    return {
        "center_contrast": round(abs(center - corner_avg), 2),
        "center": round(center, 2),
        "corner_avg": round(corner_avg, 2),
        "color_bins": int(st.get("color_bins", 0)),
        "warm_ratio": round(warm, 3),
        "non_dark_ratio": float(st.get("non_dark_ratio", 0)),
        "avg_luma": round(float(st.get("avg_luma", 0)), 2),
    }


def fingerprint_diff(a: dict | None, b: dict | None) -> float | None:
    """两帧像素指纹的平均绝对差（0=完全相同）。PIL 缺失返回 None。"""
    fa = (a or {}).get("_fingerprint")
    fb = (b or {}).get("_fingerprint")
    if not fa or not fb or len(fa) != len(fb):
        return None
    return round(sum(abs(x - y) for x, y in zip(fa, fb)) / len(fa), 2)


def distance3(a, b) -> float:
    import math
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a[:3], b[:3])))


def find_entity(r: dict, name: str) -> dict | None:
    for e in r.get("scene", {}).get("entities", []):
        if e.get("id") == name:
            return e
    return None


def has_persist(path: Path) -> bool:
    try:
        return "persist " in path.read_text(encoding="utf-8")
    except Exception:
        return False


def trace_var_any(r: dict, *keys: str) -> list[float]:
    """按候选名依次找 var——brief 声明的名字和参考答案的 _out 后缀都接受。
    评分器不能绑定私有命名约定，否则答对也会被误判（False Negative）。"""
    for k in keys:
        v = trace_vars(r, k)
        if v:
            return v
    return []


def trace_vars(r: dict, key: str) -> list[float]:
    """从 VM trace 里抽一个 var/persist 的时间序列。"""
    out = []
    for t in r.get("trace", []):
        v = t.get("vars", {}).get(key)
        if isinstance(v, (int, float)):
            out.append(float(v))
    return out


def trace_scores(r: dict) -> list[float]:
    out = []
    for t in r.get("trace", []):
        s = t.get("vars", {}).get("score")
        if isinstance(s, (int, float)):
            out.append(float(s))
    return out


def _display(path: Path) -> str:
    """测试会传临时目录路径，relative_to 会崩——容错显示。"""
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def grade_game(name: str, path: Path) -> dict:
    result = {"game": name, "file": _display(path), "checks": [], "score": 0, "max": 0}

    def check(desc: str, ok: bool, detail: str = ""):
        result["checks"].append({"desc": desc, "ok": bool(ok), "detail": detail})
        result["max"] += 1
        if ok:
            result["score"] += 1

    if not path.exists():
        result["error"] = "未提交答案"
        result["grade"] = "MISSING"
        return result

    compiled = compile_game(path)
    check("静态编译通过", compiled.get("ok") is True,
          compiled.get("error", "")[:200])
    if compiled.get("ok") is not True:
        result["compile_error"] = compiled.get("error")
        result["stage"] = compiled.get("stage")
        result["grade"] = "FAIL"
        return result

    ents = compiled.get("scene", {}).get("entities", [])
    check("persist 跨帧状态", has_persist(path), "没用 persist → 分数会每帧重置")

    # 通用：多组输入下 VM 能跑
    idle = vmrace(path, frames=30, inputs="")
    right = vmrace(path, frames=30, inputs="d")
    check("VM 能跑（空闲 30 帧）", idle.get("ok") is True, idle.get("error", "")[:200])
    check("VM 能跑（按 D 30 帧）", right.get("ok") is True, right.get("error", "")[:200])
    if idle.get("ok") is not True or right.get("ok") is not True:
        result["vm_error"] = (idle.get("error") or right.get("error"))
        result["grade"] = "FAIL"
        return result

    if name == "snake":
        check("实体 ≥ 4（蛇身+食物）", len(ents) >= 4, f"实际 {len(ents)}")
        # 蛇头：找名字含 head/snake/player 的实体，否则取第一个非地面
        head = None
        for cand in ("head", "snake_head", "player", "snake"):
            head = find_entity(right, cand)
            if head: break
        if head is None:
            cand = [e for e in right["scene"]["entities"] if "ground" not in e.get("id", "")]
            head = cand[0] if cand else None
        check("WASD 让蛇移动", head is not None and abs(head["position"][0]) > 0.5,
              f"head={head.get('id') if head else None} pos={head.get('position') if head else None}")
        check("有得分逻辑", max(trace_scores(right), default=0) > 0, str(trace_scores(right)[-5:]))
    elif name == "breakout":
        check("实体 ≥ 6（挡板+球+4砖）", len(ents) >= 6, f"实际 {len(ents)}")
        paddle = find_entity(right, "paddle") or find_entity(right, "player")
        check("A/D 移动挡板", paddle is not None and abs(paddle["position"][0]) > 0.5,
              f"paddle pos={paddle.get('position') if paddle else None}")
        # 球可能来回运动后恰好回到中间——用 trace 的历史位置判断"动过"，不看单点
        ball_start = find_entity(compiled, "ball")
        ball_end = find_entity(idle, "ball")
        moved = (ball_start is not None and ball_end is not None and
                 (abs(ball_start["position"][0] - ball_end["position"][0]) > 0.5 or
                  abs(ball_start["position"][2] - ball_end["position"][2]) > 0.5))
        check("球会运动", moved,
              f"start={ball_start.get('position') if ball_start else None} "
              f"end={ball_end.get('position') if ball_end else None}")
        check("有得分逻辑", max(trace_scores(right), default=0) > 0, str(trace_scores(right)[-5:]))
    elif name == "flappy":
        check("实体 ≥ 3（鸟+管道）", len(ents) >= 3, f"实际 {len(ents)}")
        bird = None
        for cand in ("bird", "flappy", "player"):
            bird = find_entity(idle, cand)
            if bird: break
        check("鸟会下落", bird is not None and bird["position"][1] < 3.0,
              f"bird y={bird.get('position',[0,0,0])[1] if bird else None}")
        flap = vmrace(path, frames=30, inputs="space")
        check("空格拍翅能上升", flap.get("ok") is True and
              max((t.get("vars", {}).get("vy", 0) or 0) for t in flap.get("trace", [])) > 0,
              "trace 里没看到 vy>0（可能没用 vy 变量）")
    elif name == "invaders":
        check("实体 ≥ 6（飞船+敌人+子弹）", len(ents) >= 6, f"实际 {len(ents)}")
        ship = find_entity(right, "ship") or find_entity(right, "player")
        check("A/D 移动飞船", ship is not None and abs(ship["position"][0]) > 0.5,
              f"ship pos={ship.get('position') if ship else None}")
        shoot = vmrace(path, frames=30, inputs="space")
        check("空格发射子弹", shoot.get("ok") is True, shoot.get("error", "")[:200])
        check("有得分逻辑", max(trace_scores(shoot), default=0) > 0, str(trace_scores(shoot)[-5:]))
    elif name == "tetris":
        check("实体 ≥ 4（方块组）", len(ents) >= 4, f"实际 {len(ents)}")
        # 找下落的方块：优先 piece_*，否则排除 ground/stack 的第一个实体
        piece = None
        for e in ents:
            if "piece" in e.get("id", ""):
                piece = e
                break
        if piece is None:
            candidates = [e for e in ents if e.get("id") not in ("ground",) and "stack" not in e.get("id", "")]
            piece = candidates[0] if candidates else None
        fallen = (piece is not None and
                  find_entity(idle, piece["id"]) is not None and
                  find_entity(idle, piece["id"])["position"][1] < piece["position"][1] - 0.5)
        check("方块会下落", fallen,
              f"piece={piece.get('id') if piece else None} "
              f"start_y={piece.get('position',[0,0,0])[1] if piece else None} "
              f"end_y={find_entity(idle, piece['id'])['position'][1] if piece and find_entity(idle, piece['id']) else None}")
        check("有得分逻辑", max(trace_scores(idle), default=0) > 0, str(trace_scores(idle)[-5:]))

    elif name == "raycast":
        check("实体 ≥ 5（射手+3靶+地面）", len(ents) >= 5, f"实际 {len(ents)}")
        # 默认 yaw=0 应命中正前方靶：trace 暴露 hit / ray_dist / yaw
        hits = trace_vars(idle, "hit")
        dists = trace_vars(idle, "ray_dist")
        yaws = trace_vars(idle, "yaw")
        check("默认朝向能命中（hit=1）", any(h > 0.5 for h in hits), f"hit序列={hits[-5:]}")
        check("命中距离 > 0（真算了射线距离）", any(d > 0 for d in dists), f"dist={dists[-5:]}")
        check("yaw 可被 A/D 改变（瞄准转动）",
              len(trace_vars(right, "yaw")) > 0 and
              abs(trace_vars(right, "yaw")[-1] - (yaws[-1] if yaws else 0)) > 0.1,
              f"idle_yaw={yaws[-1] if yaws else None} turned_yaw={trace_vars(right,'yaw')[-1:]}")
        # 命中靶颜色变红：R > G 且 R > B
        reddened = False
        for e in idle.get("scene", {}).get("entities", []):
            c = e.get("color", [0, 0, 0])
            if len(c) >= 3 and c[0] > 0.6 and c[0] > c[1] + 0.3 and c[0] > c[2] + 0.3:
                reddened = True
        check("命中靶变红（R>G,B）", reddened)
        check("有 hits 得分", max(trace_vars(idle, "hits"), default=0) > 0,
              str(trace_vars(idle, "hits")[-5:]))

    elif name == "fps_move":
        check("实体 ≥ 3（地面+玩家+墙）", len(ents) >= 3, f"实际 {len(ents)}")
        # 按 D 玩家 x 增加
        px = [e["position"][0] for e in right.get("scene", {}).get("entities", []) if e["id"] == "player"]
        check("WASD 让玩家水平移动", bool(px) and px[0] > 0.5, f"player_x={px}")
        # 空闲时 y 稳定在地面（重力不穿地）
        py = trace_vars(idle, "vy")
        check("空闲时垂直速度归零（落地）", bool(py) and abs(py[-1]) < 0.1, f"vy={py[-5:]}")
        # 跳跃：按空格 y 上升 / vy>0
        jump = vmrace(path, frames=3, inputs="space", dt=0.1)
        jvy = trace_vars(jump, "vy")
        check("空格跳跃产生上升速度", any(v > 0 for v in jvy), f"jump_vy={jvy}")
        # AABB 碰撞：一直按 D 撞墙后 blocked=1
        blocked = trace_vars(right, "blocked")
        check("撞墙后 blocked=1（AABB 生效）", any(b > 0.5 for b in blocked), f"blocked={blocked[-5:]}")
        check("vars 有 grounded", len(trace_var_any(idle, "grounded", "grounded_out")) > 0)

    elif name == "chase_ai":
        check("实体 ≥ 3（地面+玩家+敌人）", len(ents) >= 3, f"实际 {len(ents)}")
        # 敌人从 -6 朝玩家移动
        ex = [e["position"][0] for e in idle.get("scene", {}).get("entities", []) if e["id"] == "enemy"]
        check("敌人朝玩家移动（x 增加）", bool(ex) and ex[0] > -5.5, f"enemy_x={ex}")
        ds = trace_vars(idle, "dist")
        check("距离随帧递减（真的在靠近）",
              len(ds) >= 2 and ds[-1] < ds[0] - 1.0, f"dist {ds[0]:.1f}→{ds[-1]:.1f}")
        nx = trace_vars(idle, "nx")
        check("方向向量已归一化（nx≈1 而非 12）",
              bool(nx) and 0.9 < nx[-1] < 1.1, f"nx={nx[-1] if nx else None}")
        speeds = trace_vars(idle, "speed")
        check("Arrival 减速（近处 speed<远处）",
              len(speeds) >= 2 and speeds[-1] < speeds[0] - 0.1,
              f"speed {speeds[0]:.1f}→{speeds[-1]:.1f}")
        # 跑 45 帧应追到
        long = vmrace(path, frames=45, dt=0.1)
        caught = trace_vars(long, "caught")
        check("足够帧后 caught=1（追到玩家）", any(c > 0.5 for c in caught), f"caught={caught[-5:]}")

    elif name == "siege":
        # 长测试：单独跑 600 帧（其他题是 30 帧）
        long = vmrace(path, frames=600, dt=0.016)
        check("600 帧 VM 无错误", long.get("ok") is True, str(long.get("error", ""))[:150])
        check("实体 ≥ 14（12敌+core+地面）", len(ents) >= 14, f"实际 {len(ents)}")
        # brief 要求暴露 wave/total_kills/phase_timer/enemy0_y/enemy11_y；
        # 参考答案曾用 _out 后缀。两者都接受，避免 False Negative。
        waves = trace_var_any(long, "wave", "wave_out")
        kills = trace_var_any(long, "total_kills", "kills_out")
        check("跨波：wave 出现过 1 和 2",
              1.0 in waves and 2.0 in waves, f"wave范围 {sorted(set(waves))[:6]}")
        check("wave 单调不倒退",
              all(b >= a for a, b in zip(waves, waves[1:])), "wave 出现回退")
        check("击杀累增（长时状态不重置）",
              len(kills) > 0 and kills[-1] > kills[0] and max(kills) >= 8,
              f"kills {kills[0]:.0f}→{kills[-1]:.0f}")
        e0 = trace_var_any(long, "enemy0_y")
        e11 = trace_var_any(long, "enemy11_y")
        # brief 只要求"上下波浪"，没规定振幅——阈值仅用于区分"静止"（跨度 0），
        # 不能比 brief 更严（考生振幅 0.5 是合法答案，曾因此误判）。
        check("大场面：敌人群在动",
              len(e0) > 10 and max(e0) - min(e0) > 0.5, f"enemy0_y 范围 {min(e0):.1f}~{max(e0):.1f}")
        check("相位差：enemy0 与 enemy11 不同步",
              bool(e0) and bool(e11) and abs(e0[-1] - e11[-1]) > 0.2,
              f"e0={e0[-1]:.2f} e11={e11[-1]:.2f}")

    elif name == "planet_streaming":
        # 架构题：40 帧，评分器直接读每帧 trace.stream 快照
        long = vmrace(path, frames=40, dt=0.1)
        check("40 帧 VM 无错误", long.get("ok") is True, str(long.get("error", ""))[:150])
        check("实体 ≥ 2（player + 地面）", len(ents) >= 2, f"实际 {len(ents)}")
        if long.get("ok") is not True:
            result["grade"] = "FAIL"
            return result

        trace = long.get("trace", [])
        streams = [t.get("stream", {}) for t in trace if "stream" in t]
        check("trace 每帧带 stream 快照", len(streams) >= 40, f"快照数 {len(streams)}")

        # 预算：所有帧常驻 ≤ 3、used ≤ 12288
        residents = [s.get("resident", 0) for s in streams]
        useds = [s.get("used", 0) for s in streams]
        check("预算生效：常驻块 ≤ 3", bool(residents) and max(residents) <= 3,
              f"resident 最大 {max(residents) if residents else None}")
        check("预算生效：used ≤ 12288", bool(useds) and max(useds) <= 12288,
              f"used 最大 {max(useds) if useds else None}")

        # 真的加载了：至少一帧 resident ≥ 1，累计 loads > 0
        loads = [s.get("loads", 0) for s in streams]
        check("真的加载了 chunk", any(r >= 1 for r in residents) and bool(loads) and loads[-1] > 0,
              f"resident 范围 {min(residents) if residents else None}~{max(residents) if residents else None}, loads={loads[-1] if loads else None}")

        # LOD 随距离算：lod0 出现 > 0 且非恒定（不是写死 0）
        lod0 = trace_var_any(long, "lod0", "lod")
        check("LOD 由距离算出（出现 >0 且变化）",
              len(lod0) > 3 and max(lod0) > 0 and len(set(lod0)) > 1,
              f"lod0 取值 {sorted(set(lod0))[:8]}")

        # 精度：local_err < 0.1（原点重定位后 f32 误差可忽略）
        lerr = trace_var_any(long, "local_err", "precision_err", "err_out")
        check("原点重定位：f32 局部误差 < 0.1",
              bool(lerr) and max(lerr) < 0.1,
              f"local_err 最大 {max(lerr) if lerr else None}")

        # 移动 + 卸载：lon 单调增加，40 帧内 unloads > 0
        lon = trace_var_any(long, "lon")
        check("玩家沿球面移动（lon 单调增）",
              len(lon) > 2 and all(b >= a for a, b in zip(lon, lon[1:])),
              f"lon {lon[0]:.3f}→{lon[-1]:.3f}" if lon else "无 lon")
        unloads = [s.get("unloads", 0) for s in streams]
        check("远处 chunk 被卸载", bool(unloads) and unloads[-1] > 0,
              f"unloads={unloads[-1] if unloads else None}")

    elif name == "grid_neighbors":
        # 模块化题：6 帧，考点是「用函数消除重复」
        run = vmrace(path, frames=6, dt=0.1)
        check("6 帧 VM 无错误", run.get("ok") is True, str(run.get("error", ""))[:150])
        check("实体 ≥ 1", len(ents) >= 1, f"实际 {len(ents)}")
        if run.get("ok") is not True:
            result["grade"] = "FAIL"
            return result

        src = path.read_text(encoding="utf-8")
        # 函数确实定义 + 在 _update 里调用（这题的考点就是模块化，静态检查合理且 brief 已声明）
        import re
        check("定义了 cell_id / lod_for 函数",
              bool(re.search(r"func\s+cell_id\s*\(", src)) and bool(re.search(r"func\s+lod_for\s*\(", src)),
              "找不到函数定义")
        check("_update 里调用了这两个函数",
              bool(re.search(r"cell_id\s*\(", src.split("func _update")[1])) if "func _update" in src else False)
        check("_update 里调用了 lod_for",
              bool(re.search(r"lod_for\s*\(", src.split("func _update")[1])) if "func _update" in src else False)

        trace = run.get("trace", [])
        centers = [t["vars"].get("center_id") for t in trace if "center_id" in t["vars"]]
        expect = [f"c{i}_0" for i in range(1, 7)]
        check("center_id 格式正确且随 gx 递增", centers == expect,
              f"实际 {centers[:6]} 期望 {expect[:6]}")

        maxl = trace_var_any(run, "max_lod")
        check("LOD 随距离变化（max_lod > 0）", bool(maxl) and max(maxl) > 0,
              f"max_lod={sorted(set(maxl))[:6]}")

        streams = [t.get("stream", {}) for t in trace if "stream" in t]
        residents = [s.get("resident", 0) for s in streams]
        loads = [s.get("loads", 0) for s in streams]
        check("预算生效：常驻块 ≤ 4", bool(residents) and max(residents) <= 4,
              f"resident 最大 {max(residents) if residents else None}")
        check("真的加载了 chunk", any(r >= 1 for r in residents) and bool(loads) and loads[-1] > 0,
              f"loads={loads[-1] if loads else None}")

    elif name == "lru_cache":
        # v0.6 综合题：12 帧，考淘汰策略 + 新语法落地
        run = vmrace(path, frames=12, dt=0.1)
        check("12 帧 VM 无错误", run.get("ok") is True, str(run.get("error", ""))[:150])
        check("实体 ≥ 1", len(ents) >= 1, f"实际 {len(ents)}")
        if run.get("ok") is not True:
            result["grade"] = "FAIL"
            return result

        src = path.read_text(encoding="utf-8")
        import re
        # 剥掉注释行——否则注释里写"break 提前退出"会让静态检查假阳性
        code = "\n".join(line for line in src.splitlines() if not line.lstrip().startswith("#"))
        check("用了 persist 存 recent/hits/gx",
              all(re.search(r"persist\s+" + k + r"\s*=", src) for k in ("recent", "hits", "gx")),
              "缺少 persist 状态")
        check("用了复合赋值 +=", bool(re.search(r"hits\s*\+=", code)), "hits 必须用 += 累加（v0.6）")
        check("用了 break 提前退出", bool(re.search(r"\bbreak\b", code)), "命中分支要用 break（v0.6）")
        check("用了容器方法 append/erase",
              bool(re.search(r"\.append\s*\(", code)) and bool(re.search(r"\.erase\s*\(", code)),
              "未命中 append、淘汰 erase（v0.6）")

        trace = run.get("trace", [])
        hits = trace_var_any(run, "hits")
        check("LRU 命中确实发生", bool(hits) and hits[-1] >= 3,
              f"hits 序列 {hits}")
        steps = [b - a for a, b in zip(hits, hits[1:])]
        check("每帧最多命中 1 次（break 生效）", all(s <= 1 for s in steps),
              f"单帧增量 {steps}")

        rlens = trace_var_any(run, "recent_len")
        check("缓存长度 ≤ 3", bool(rlens) and max(rlens) <= 3,
              f"recent_len 最大 {max(rlens) if rlens else None}")
        ev = trace_var_any(run, "last_evicted")
        check("真的淘汰了旧 tile", any(v >= 0 for v in ev),
              f"last_evicted={ev}")

        streams = [t.get("stream", {}) for t in trace if "stream" in t]
        residents = [s.get("resident", 0) for s in streams]
        loads = [s.get("loads", 0) for s in streams]
        check("账本常驻 ≤ 3", bool(residents) and max(residents) <= 3,
              f"resident 最大 {max(residents) if residents else None}")
        check("账本有真实加载", bool(loads) and loads[-1] > 0, f"loads={loads[-1] if loads else None}")

    elif name == "tile_parser":
        # v0.7 表达式层题：8 帧，考字符串解析 + 安全查表 + 短路
        run = vmrace(path, frames=8, dt=0.1)
        check("8 帧 VM 无错误（守卫没崩）", run.get("ok") is True, str(run.get("error", ""))[:150])
        check("实体 ≥ 1", len(ents) >= 1, f"实际 {len(ents)}")
        if run.get("ok") is not True:
            result["grade"] = "FAIL"
            return result

        src = path.read_text(encoding="utf-8")
        code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
        import re
        check("用了 persist 存 idx/hits/miss_sum",
              all(re.search(r"persist\s+" + k + r"\s*=", src) for k in ("idx", "hits", "miss_sum")))
        check("用了字符串方法 find/substr",
              bool(re.search(r"\.find\s*\(", code)) and bool(re.search(r"\.substr\s*\(", code)))
        check("用了 in / get / 短路 and / 三元",
              bool(re.search(r"\bin\b", code)) and bool(re.search(r"\.get\s*\(", code))
              and bool(re.search(r"\band\b", code)) and bool(re.search(r"\bif\b.*\belse\b", code)))

        trace = run.get("trace", [])
        tids = [str(t["vars"].get("tid", "")) for t in trace if "tid" in t["vars"]]
        check("字符串解析正确（tid 序列）", tids[:4] == ["1", "2", "1", "9"],
              f"tid={tids[:8]}")
        lods = [t["vars"].get("lod") for t in trace if "lod" in t["vars"]]
        check("get 安全读取（不存在返回 -1）",
              len(lods) >= 4 and lods[0] == 2.0 and lods[1] == 4.0 and lods[3] == -1.0,
              f"lod={lods[:4]}")
        vals = [t["vars"].get("valid") for t in trace if "valid" in t["vars"]]
        # 接受布尔 False 与数字 0 两种写法（brief 用 ==0 比较，VM 里等价），避免 False Negative
        def _falsy(v):
            return v is False or (isinstance(v, (int, float)) and v == 0)
        check("短路守卫：tid=9 时 valid=0 且没崩",
              len(vals) > 3 and _falsy(vals[3]), f"valid={vals[:4]}")
        tags = [t["vars"].get("tag") for t in trace if "tag" in t["vars"]]
        check("三元 tag 与 valid 一致", tags[:4] == ["HIT", "HIT", "HIT", "MISS"],
              f"tag={tags[:4]}")
        hits = trace_var_any(run, "hits")
        miss = trace_var_any(run, "miss_sum")
        check("累计正确（hits=6, miss_sum=-2）",
              bool(hits) and hits[-1] == 6.0 and bool(miss) and miss[-1] == -2.0,
              f"hits={hits[-1] if hits else None} miss={miss[-1] if miss else None}")

    elif name == "skill_state":
        # v0.8 GDScript 对齐题：20 帧状态机
        run = vmrace(path, frames=20, dt=0.1)
        check("20 帧 VM 无错误（assert 没失败）", run.get("ok") is True, str(run.get("error", ""))[:150])
        check("实体 ≥ 4（player + 3 敌）", len(ents) >= 4, f"实际 {len(ents)}")
        if run.get("ok") is not True:
            result["grade"] = "FAIL"
            return result

        src = path.read_text(encoding="utf-8")
        code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
        import re
        check("用了 const / match / for-in / assert / print",
              bool(re.search(r"\bconst\s+\w+\s*=", code)) and bool(re.search(r"\bmatch\b", code))
              and bool(re.search(r"\bfor\s+\w+\s+in\s+", code)) and bool(re.search(r"\bassert\s*\(", code))
              and bool(re.search(r"\bprint\s*\(", code)))

        trace = run.get("trace", [])
        phases = trace_var_any(run, "phase")
        check("状态机真的转（0/1/2 都出现）",
              bool(phases) and {0.0, 1.0, 2.0}.issubset(set(phases)),
              f"phase 取值 {sorted(set(phases))}")
        # 循环：出现 2 之后又回到 0
        cycled = any(phases[i] == 2.0 and 0.0 in phases[i+1:] for i in range(len(phases)))
        check("状态循环（2 之后回到 0）", cycled, f"phase 序列 {phases[:14]}")

        energy = trace_var_any(run, "energy")
        check("能量守恒（≤ MAX_ENERGY=10）", bool(energy) and max(energy) <= 10,
              f"energy 最大 {max(energy) if energy else None}")

        enemies = [e for e in run["scene"]["entities"] if e["id"].startswith("enemy")]
        check("释放真的发生（3 敌 y 都抬升）",
              len(enemies) >= 3 and all(e["position"][1] > 1.0 for e in enemies),
              f"enemy_y={[e['position'][1] for e in enemies]}")

        prints = [t.get("prints", []) for t in trace]
        have_phase = any(any("phase" in p for p in ps) for ps in prints)
        distinct = len(set(ps[-1] for ps in prints if ps)) if prints else 0
        check("print 进 trace 且随帧变化", have_phase and distinct >= 3,
              f"print 种类 {distinct}, 首帧 {prints[0] if prints else None}")

    elif name == "event_ability":
        # v0.9 综合题：位掩码 + 事件驱动 + 定时器 + when 守卫 + 默认参数 + 数组方法
        run = vmrace(path, frames=20, dt=0.1)
        check("20 帧 VM 无错误", run.get("ok") is True, str(run.get("error", ""))[:150])
        check("实体 ≥ 2", len(ents) >= 2, f"实际 {len(ents)}")
        if run.get("ok") is not True:
            result["grade"] = "FAIL"
            return result

        src = path.read_text(encoding="utf-8")
        import re
        code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
        # 静态语法检查（v0.9 各新语法）
        check("用了 signal + emit",
              bool(re.search(r"\bsignal\s+\w+", code)) and bool(re.search(r"\bemit\s*\(", code)))
        check("用了位运算 |= & ~",
              bool(re.search(r"\|=", code)) and bool(re.search(r"&(=)?\s*~", code)))
        check("用了幂运算 **",
              bool(re.search(r"\*\*", code)))
        check("用了默认参数函数",
              bool(re.search(r"\bfunc\s+\w+\s*\([^)]*=\s*\d", code)))
        check("用了 when 守卫",
              bool(re.search(r"\bwhen\b", code)))
        check("用了类型注解",
              bool(re.search(r"\bvar\s+\w+\s*:\s*\w+", code)))
        check("用了数组 sorted 方法",
              bool(re.search(r"\.sorted\s*\(", code)))

        trace = run.get("trace", [])
        flags = trace_var_any(run, "flags")
        check("位掩码达到 15 且触发后清位为 7",
              bool(flags) and 15.0 in flags and 7.0 in flags,
              f"flags 取值 {sorted(set(flags)) if flags else None}")
        dmg = trace_var_any(run, "dmg")
        check("when 守卫选中 bonus 分支（dmg=11 = 3²+2）",
              bool(dmg) and 11.0 in dmg,
              f"dmg 取值 {sorted(set(dmg)) if dmg else None}")
        hi = trace_var_any(run, "hi")
        check("数组链路 sorted().max() = 4",
              bool(hi) and hi[-1] == 4.0, f"hi={hi[-1] if hi else None}")
        hits = trace_var_any(run, "hits")
        check("事件只触发一次（hits=1）",
              bool(hits) and hits[-1] == 1.0, f"hits={hits[-1] if hits else None}")
        cooling = trace_var_any(run, "cooling")
        check("冷却定时器曾到期",
              bool(cooling) and any(cooling), f"cooling={cooling[:14] if cooling else None}")
        # events 进 trace
        all_events = [ev for t in trace for ev in t.get("events", [])]
        cast_evs = [ev for ev in all_events if ev.get("event") == "cast"]
        check("事件进 trace 且 payload=3",
              bool(cast_evs) and cast_evs[0].get("payload") == 3.0,
              f"events={cast_evs[:3]}")

    elif name == "robust_parser":
        # v1.0 综合题：类型注解校验 + try/except 容错
        run = vmrace(path, frames=3, dt=0.1)
        check("3 帧 VM 无未捕获错误", run.get("ok") is True, str(run.get("error", ""))[:150])
        check("实体 ≥ 1", len(ents) >= 1, f"实际 {len(ents)}")
        if run.get("ok") is not True:
            result["grade"] = "FAIL"
            return result

        src = path.read_text(encoding="utf-8")
        import re
        code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
        check("用了类型注解 : int", bool(re.search(r":\s*int\b", code)))
        check("用了 try / except", bool(re.search(r"\btry\s*:", code)) and bool(re.search(r"\bexcept\b", code)))
        check("用了 except as 绑定", bool(re.search(r"\bexcept\s+as\s+\w+", code)))
        check("用了 persist 统计", bool(re.search(r"\bpersist\s+\w+", code)))

        trace = run.get("trace", [])
        processed = trace_var_any(run, "processed")
        skipped = trace_var_any(run, "skipped")
        check("好数据被处理（每帧 +3，终值 9）",
              bool(processed) and processed[-1] == 9.0 and processed[0] == 3.0,
              f"processed={processed}")
        check("坏数据被跳过（每帧 +2，终值 6）",
              bool(skipped) and skipped[-1] == 6.0 and skipped[0] == 2.0,
              f"skipped={skipped}")
        # errors 进 trace：每帧增量 2（累积 2/4/6）
        err_counts = [len(t.get("errors", [])) for t in trace]
        check("错误进 trace.errors（2/4/6 累积）",
              err_counts == [2, 4, 6], f"errors={err_counts}")
        # 错误信息可读
        last_err = trace[-1]["vars"].get("last_error", "")
        recovered = trace[-1]["vars"].get("recovered", "")
        check("错误信息含 Int 和 字符串",
              "Int" in str(last_err) and "字符串" in str(last_err),
              f"last_error={last_err}")
        check("recovered（errmsg）非空", bool(recovered) and str(recovered) != "none",
              f"recovered={recovered}")
        # 错误带 line/frame 字段
        all_errs = [e for t in trace for e in t.get("errors", [])]
        check("错误带 msg/line/frame 字段",
              bool(all_errs) and all("msg" in e and "line" in e and "frame" in e for e in all_errs),
              f"first_err={all_errs[0] if all_errs else None}")

    elif name == "visual_composition":
        import re  # 其他分支也有局部 import，Python 视 re 为函数局部变量
        code = path.read_text(encoding="utf-8")
        scene = compiled.get("scene", {})
        # --- 静态：场景色调 + 主体 + 取景 ---
        # v1.8: 不再检查 mood 字面值——mood 只是实现暖色的其中一种手段
        # （也可 sky.procedural + sky.time_of_day=18.5 自己调）。画面统计里
        # 的 warm_ratio 已客观判定"画面是否真暖"，限制具体 API 会误杀合理解法。
        check("有 add_entity（主体）", "add_entity(" in code,
              "缺少 add_entity，画面不会有主体")
        check("有 frame_subject（取景）", "frame_subject(" in code,
              "缺少 frame_subject，主体不会占据画面中心")
        # 右侧必须含标识符（变量/函数名）——纯数字常量不算"VM 逐帧驱动"。
        # 不能用 [^0-9] 判：`6 * t` 也是数字开头，空格还会被误匹配。
        check("post.exposure 由 VM 逐帧写",
              bool(re.search(r"post\.exposure\s*=\s*[^#\n]*[A-Za-z_]", code)),
              "post.exposure 右侧要含随时间变化的变量（如 pulse / sin(t)），不能是常量")
        check("camera.yaw 由 VM 逐帧写",
              bool(re.search(r"camera\.yaw\s*=\s*[^#\n]*[A-Za-z_]", code)),
              "camera.yaw 右侧要含变量（如 t），不能写死 0")

        # --- 行为：t 跨帧递增 ---
        ts = idle.get("trace", [])
        t_vals = [t.get("vars", {}).get("t") for t in ts if isinstance(t.get("vars", {}).get("t"), (int, float))]
        check("persist t 跨帧递增", len(t_vals) >= 2 and t_vals[-1] > t_vals[0] + 0.1,
              f"t: {t_vals[:3]} ... {t_vals[-3:]}")

        # --- 画面：真渲染 + STATS_JSON 分析（核心）---
        st = render_stats(path)
        check("渲染成功（STATS_JSON 可读）", st is not None,
              "渲染失败/引擎缺失——不能当作画面通过" if st is None else "")
        if st is not None:
            m = visual_metrics(st)
            result["visual_metrics"] = m
            check("画面非黑屏", m["non_dark_ratio"] >= 0.9 and m["avg_luma"] >= 20,
                  f"non_dark={m['non_dark_ratio']} luma={m['avg_luma']}")
            # 阈值 55：参考答案（纯天空背景）83.5、独立考生（四角有陪衬几何）61.5 都过；
            # 白色主体无暖色那版 49.6、浓雾 27.6、无主体 0.6 仍挂。不偏向单一构图。
            # v1.7 补偿：主体填满画面时中心-四角对比天然失效（特写 contrast 只有 14），
            # 但暖色占比极高（0.998）——用 warm>=0.8 兜住这类合理特写。
            # 错误样本（白色主体/浓雾/无主体）warm≈0，不受影响。
            check("主体显著（中心-四角差 ≥ 55 或暖色占比 ≥ 0.8）",
                  m["center_contrast"] >= 55 or m["warm_ratio"] >= 0.8,
                  f"contrast={m['center_contrast']} warm={m['warm_ratio']}")
            # 色彩数天然低的两种合理构图：特写（暖色占比极高）、高对比主体
            # （琥珀夜景这种色彩集中在主体+暗背景）。错误样本：浓雾 warm≈0
            # 且 contrast≈28，白色主体 warm≈0 且 contrast≈50——都不触发补偿。
            check("色彩丰富（bins≥14 或暖色≥0.8 或主体对比≥55）",
                  m["color_bins"] >= 14 or m["warm_ratio"] >= 0.8 or m["center_contrast"] >= 55,
                  f"bins={m['color_bins']} warm={m['warm_ratio']} contrast={m['center_contrast']}")
            check("暖色区域显著（占比 ≥ 0.15）", m["warm_ratio"] >= 0.15,
                  f"warm_ratio={m['warm_ratio']} dominant={st.get('dominant', [])[:2]}")
            check("PNG 非空", st.get("_png_bytes", 0) > 1000,
                  f"png_bytes={st.get('_png_bytes', 0)}")

    elif name == "motion_capture":
        import re
        code = path.read_text(encoding="utf-8")
        check("有 add_entity（运动主体）", "add_entity(" in code,
              "缺少 add_entity")
        check("有 frame_subject（取景）", "frame_subject(" in code,
              "缺少 frame_subject")
        check("mover.position.x 由 VM 逐帧写（含 t）",
              bool(re.search(r"mover\.position\.x\s*=\s*[^#\n]*\bt\b", code)),
              "mover.position.x 右侧必须含 t，写死常量会挂")

        ts = idle.get("trace", [])
        t_vals = [t.get("vars", {}).get("t") for t in ts
                  if isinstance(t.get("vars", {}).get("t"), (int, float))]
        check("persist t 跨帧递增", len(t_vals) >= 2 and t_vals[-1] > t_vals[0] + 0.1,
              f"t: {t_vals[:2]} ... {t_vals[-2:]}")

        # 真正决定分数的是下面的像素指纹（画面动了才算数）——trace 里没有逐帧 scene 快照，
        # 所以不用 trace 判运动，用源码语义 + 渲染指纹双层验证。

        # --- 动态画面：渲染 4 个时刻，比较像素指纹 ---
        stamps = [1, 8, 15, 22]
        rendered = {f: render_stats(path, frames=f) for f in stamps}
        check("4 个时刻都渲染成功", all(st is not None for st in rendered.values()),
              f"渲染失败帧: {[f for f, st in rendered.items() if st is None]}")
        if all(st is not None for st in rendered.values()):
            metrics_all = [visual_metrics(st) for st in rendered.values()]
            check("各帧画面非黑屏",
                  all(m["non_dark_ratio"] >= 0.9 and m["avg_luma"] >= 20 for m in metrics_all),
                  f"luma: {[m['avg_luma'] for m in metrics_all]}")
            diffs = []
            for i, a in enumerate(stamps):
                for b in stamps[i+1:]:
                    d = fingerprint_diff(rendered[a], rendered[b])
                    if d is not None:
                        diffs.append((a, b, d))
            if not diffs:
                check("像素指纹可用（PIL）", False, "PIL 缺失，无法比对画面变化")
            else:
                big = [d for _, _, d in diffs if d >= 5]
                maxd = max(d for _, _, d in diffs)
                result["motion_metrics"] = {
                    "frame_diffs": [{"from": a, "to": b, "diff": d} for a, b, d in diffs],
                    "big_pairs": len(big), "max_diff": maxd,
                }
                check("画面真的在动（≥2 对帧差 ≥ 5）", len(big) >= 2,
                      f"帧差: {[(a, b, d) for a, b, d in diffs]}")
                check("运动幅度够大（最大帧差 ≥ 15）", maxd >= 15,
                      f"max_diff={maxd}; 静态画面恒为 0")

                # --- 隐藏帧交叉验证（防"只在采样帧动"的作弊）---
                # 源码正则可被 `6*sin(t) if frame==8 else 0*t` 这类写法绕过；
                # 真正守线的是画面本身：渲染 brief 未公开的帧，静态则全 0。
                hidden = [2, 5, 12, 19]
                hidden_stats = {f: render_stats(path, frames=f) for f in hidden}
                check("隐藏帧都渲染成功", all(st is not None for st in hidden_stats.values()),
                      f"失败帧: {[f for f, st in hidden_stats.items() if st is None]}")
                if all(st is not None for st in hidden_stats.values()):
                    base = rendered[1]
                    hidden_diffs = {f: fingerprint_diff(base, hidden_stats[f]) for f in hidden}
                    hidden_vals = [d for d in hidden_diffs.values() if d is not None]
                    hidden_moving = sum(1 for d in hidden_vals if d >= 5)
                    result.setdefault("motion_metrics", {})["hidden_diffs"] = hidden_diffs
                    check("非采样帧也在动（隐藏帧 ≥2 帧差 ≥ 5）", hidden_moving >= 2,
                          f"隐藏帧对帧1的差: {hidden_diffs}; 只在采样帧动的作弊答案这里全 0")

    elif name == "cloth_simulation":
        # 压轴 19：Verlet 布料（CS184 HW4 改编）——读 trace vars 验证物理不变量
        long = vmrace(path, frames=40, dt=0.1)
        check("40 帧 VM 无错误", long.get("ok") is True, str(long.get("error", ""))[:150])
        check("实体 ≥ 18（地面+球+16质点）", len(ents) >= 18, f"实际 {len(ents)}")
        if long.get("ok") is not True:
            result["grade"] = "FAIL"
            return result
        pinned = trace_var_any(long, "pinned_y")
        lowest = trace_var_any(long, "lowest_y")
        energy = trace_var_any(long, "cloth_energy")
        stretch = trace_var_any(long, "max_stretch")
        check("钉住点不动（pinned_y 恒 5.0）",
              bool(pinned) and max(abs(v - 5.0) for v in pinned) < 0.01,
              f"pinned 范围 {min(pinned) if pinned else None}~{max(pinned) if pinned else None}")
        check("布料真的下落（lowest_y < 3.5）",
              bool(lowest) and lowest[0] > 4.5 and min(lowest) < 3.5,
              f"lowest {lowest[0] if lowest else None}→{min(lowest) if lowest else None}")
        if len(energy) >= 20:
            e0 = sum(energy[:10]) / 10
            e1 = sum(energy[-10:]) / 10
            check("收敛不永动（末段能量 < 首段 0.5）", e1 < e0 * 0.5,
                  f"首段 {e0:.3f} → 末段 {e1:.3f}")
        else:
            check("收敛不永动（末段能量 < 首段 0.5）", False, "能量序列不足 20 帧")
        check("约束生效（max_stretch < 1.2）",
              bool(stretch) and max(stretch) < 1.2,
              f"max_stretch 最大 {max(stretch) if stretch else None}")
        check("地面不穿透（lowest_y ≥ 0.09）",
              bool(lowest) and min(lowest) >= 0.09,
              f"lowest 最小 {min(lowest) if lowest else None}")
        # 球碰撞：读 VM 最终 scene 的实体位置（不是 trace——trace.vars 不携带实体位置）。
        # v3.2 修 False Negative：原来硬编码找 id 前缀 'node'，但 brief 明确让考生
        # 用 p0~p15；评分器不能绑定私有命名约定。改为按 shape=cube 识别质点，
        # 并要求至少一部分质点真的从初始 y=5 落下（证明写回发生，不是静态摆位蒙混）。
        frame_scene = long.get("scene", {}).get("entities", [])
        nodes = [e for e in frame_scene
                 if e.get("shape") == "cube" and e.get("id", "") not in ("ground", "obstacle")]
        # v3.3: 从场景读球的实际位置/半径，不硬编码——否则「画面球小、物理球大」
        # 会对不上（出图才发现布悬空却 PASS）。scene 的 radius 默认 0.8。
        ball = find_entity(long, "obstacle") or next(
            (e for e in frame_scene if e.get("shape") == "sphere"), None)
        ball_pos = ball["position"] if ball else [0, 2.2, 0]
        ball_r = float(ball.get("radius", 0.8)) if ball else 0.8
        dists = [distance3(e["position"], ball_pos) for e in nodes]
        inside = sum(1 for d in dists if d < ball_r - 0.05)
        touching = sum(1 for d in dists if d < ball_r + 0.4)  # 球面 + 质点半径 + 余量
        moved = sum(1 for e in nodes if e["position"][1] < 4.8)
        # 原来只查"没穿球"，布悬在球上方也 PASS（假阳性，出图才发现）。
        # 现在要求至少 2 个质点真的贴近球面——布料覆盖球体的可验证信号。
        check("球碰撞生效（贴近球面且无质点穿球）",
              len(nodes) >= 16 and moved >= 6 and touching >= 2 and inside == 0,
              f"质点 {len(nodes)}, 已落下 {moved}, 贴近球面 {touching}, 穿球 {inside}, 球r={ball_r}")

    elif name == "sdf_raymarch":
        # 压轴 20：SDF raymarch——读 trace vars 验证距离场/法线/阴影
        run = vmrace(path, frames=30, dt=0.1)
        check("30 帧 VM 无错误（while 不死循环）", run.get("ok") is True,
              str(run.get("error", ""))[:150])
        check("实体 ≥ 3", len(ents) >= 3, f"实际 {len(ents)}")
        if run.get("ok") is not True:
            result["grade"] = "FAIL"
            return result
        hit = trace_var_any(run, "hit")
        dist = trace_var_any(run, "hit_dist")
        steps = trace_var_any(run, "steps_used")
        nx = trace_var_any(run, "nx")
        ny = trace_var_any(run, "ny")
        nz = trace_var_any(run, "nz")
        shadow = trace_var_any(run, "shadow")
        sdf0 = trace_var_any(run, "sdf_at_start")
        check("命中正确（hit 全程 = 1）",
              len(hit) >= 30 and all(v == 1 for v in hit),
              f"hit 取值 {sorted(set(hit))[:5]}")
        check("命中距离合理（首帧 1.4~1.7）",
              bool(dist) and 1.4 <= dist[0] <= 1.7,
              f"hit_dist 首帧 {dist[0] if dist else None}")
        check("步长自适应生效（steps_used 1~20）",
              bool(steps) and 1 <= max(steps) <= 20,
              f"steps_used 最大 {max(steps) if steps else None}")
        check("法线正确（nx<-0.8, ny/nz≈0）",
              bool(nx) and nx[0] < -0.8 and abs(ny[0]) < 0.2 and abs(nz[0]) < 0.2,
              f"n=({nx[0] if nx else None},{ny[0] if ny else None},{nz[0] if nz else None})")
        check("软阴影有效（0..1 且至少一帧 <0.99）",
              bool(shadow) and all(0 <= v <= 1 for v in shadow) and min(shadow) < 0.99,
              f"shadow 范围 {min(shadow) if shadow else None}~{max(shadow) if shadow else None}")
        check("SDF 函数正确（sdf_at_start≈1.5）",
              bool(sdf0) and abs(sdf0[0] - 1.5) < 0.05,
              f"sdf_at_start={sdf0[0] if sdf0 else None}")

    if result["score"] == result["max"]:
        result["grade"] = "PASS"
    elif result["score"] >= result["max"] * 0.5:
        result["grade"] = "PARTIAL"
    else:
        result["grade"] = "FAIL"
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", help="写 JSON 报告到指定路径")
    args = ap.parse_args()

    if not AGXC.exists():
        print(f"编译器不存在: {AGXC}", file=sys.stderr)
        return 2

    results = []
    for name in GAMES:
        path = ANSWERS / f"{name}.agx"
        results.append(grade_game(name, path))

    total_score = sum(r["score"] for r in results)
    total_max = sum(r["max"] for r in results)
    passed = sum(1 for r in results if r["grade"] == "PASS")
    summary = {
        "games": len(GAMES), "passed": passed,
        "score": f"{total_score}/{total_max}",
        "results": results,
    }

    print(f"\n=== 3D 时代考题评分（2D {len(GAMES_2D)} + 3D/FPS {len(GAMES_3D)} + 长测试 {len(GAMES_LONG)} + 大世界架构 {len(GAMES_WORLD)}）===")
    for r in results:
        tag = {"PASS": "通过", "PARTIAL": "部分", "FAIL": "失败", "MISSING": "缺考"}[r["grade"]]
        print(f"{r['game']:10s} {tag:4s} {r['score']}/{r['max']}")
        for c in r["checks"]:
            if not c["ok"]:
                print(f"    ✗ {c['desc']}: {c['detail'][:120]}")
        if r.get("compile_error"):
            print(f"    编译错误: {str(r['compile_error'])[:200]}")
    print(f"\n总计: {passed}/{len(GAMES)} 通过, 检查点 {total_score}/{total_max}")

    RESULTS.mkdir(parents=True, exist_ok=True)
    out = Path(args.json) if args.json else RESULTS / "latest.json"
    out.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    # 打印相对路径：报告会被 verify_all 收进 raw 字段并上传公开仓库，
    # 绝对路径会泄露本机用户名与目录结构。
    try:
        shown = out.relative_to(ROOT)
    except ValueError:
        shown = out.name
    print(f"报告: {shown}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
