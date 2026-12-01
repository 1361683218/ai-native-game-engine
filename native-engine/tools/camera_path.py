"""数据化电影运镜：关键帧、插值、预设、可视化。

数学来源（UE 5.6 源码实证）：
  Runtime/MovieScene/Public/Channels/MovieSceneInterpolation.h:237
    FCubicInterpolation: g(x) = ax^3 + bx^2 + cx + d，即三次 Hermite
  Runtime/MovieScene/Private/Channels/MovieSceneFloatChannel.cpp:24
    默认 InterpMode = RCIM_Cubic
  Runtime/MovieScene/Private/Channels/MovieSceneCurveChannelImpl.cpp:604-657
    CalcSmartTangent：自动切线取相邻斜率均值，并用 ClampTangent 防过冲
  MovieSceneCurveChannelImpl.cpp:20-24
    CVar `Sequencer.AutoTangentNew = 2` → 默认 flatten, no overshoot

本模块实现同一思路的简化版：
  cubic  = 自动切线三次 Hermite（默认，运动最顺）
  smooth = 零切线三次 Hermite（每帧起停，稳定运镜）
  linear = 线性
  hold   = 保持到下一帧（硬切）
"""
from __future__ import annotations

import copy
import math
from typing import Any

CHANNELS = ("yaw", "distance", "height", "target_y", "fov")
EASINGS = ("cubic", "smooth", "linear", "hold")

DEFAULT_CHANNELS: dict[str, float] = {
    "yaw": 0.0, "distance": 10.0, "height": 2.0, "target_y": 1.5, "fov": 45.0,
}


def _num(v: Any, default: float) -> float:
    try:
        x = float(v)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def normalize_path(raw: Any) -> list[dict[str, Any]]:
    """把任意输入规整为按 t 排序、字段齐全的关键帧列表。"""
    if not isinstance(raw, list):
        raise ValueError("camera.path 必须是数组")
    keys: list[dict[str, Any]] = []
    for i, k in enumerate(raw):
        if not isinstance(k, dict):
            raise ValueError(f"camera.path[{i}] 必须是对象")
        key: dict[str, Any] = {"t": _num(k.get("t", i / max(len(raw) - 1, 1)), i / max(len(raw) - 1, 1))}
        for ch in CHANNELS:
            key[ch] = _num(k.get(ch), DEFAULT_CHANNELS[ch])
        # 自由相机通道：全部关键帧带 position+look_at 时引擎切换到绝对坐标运镜。
        # normalize_path 必须原样保留这两个向量，否则巨构场景的俯冲/穿越镜头被抹成轨道。
        for vec_ch in ("position", "look_at"):
            if vec_ch in k:
                v = k[vec_ch]
                if isinstance(v, (list, tuple)) and len(v) == 3:
                    key[vec_ch] = [_num(x, 0.0) for x in v]
        easing = str(k.get("easing", "cubic")).lower()
        key["easing"] = easing if easing in EASINGS else "cubic"
        keys.append(key)
    keys.sort(key=lambda k: k["t"])
    if len(keys) < 2:
        raise ValueError("camera.path 至少需要 2 个关键帧")
    if keys[0]["t"] != 0.0 or keys[-1]["t"] != 1.0:
        # 不强制首尾为 0/1：按实际时间范围重映射到 [0,1]，方便 AI 直接抄 UE 帧号
        t0, t1 = keys[0]["t"], keys[-1]["t"]
        if t1 - t0 <= 1e-6:
            raise ValueError("camera.path 关键帧时间必须递增")
        for k in keys:
            k["t"] = (k["t"] - t0) / (t1 - t0)
    for i in range(1, len(keys)):
        if keys[i]["t"] - keys[i - 1]["t"] <= 1e-5:
            raise ValueError(f"camera.path 第 {i} 帧时间与前一帧重合")
    return keys


def _auto_tangent(keys: list[dict[str, Any]], i: int, ch: str) -> float:
    """UE CalcSmartTangent 的简化：相邻斜率均值；极值点压平，防过冲。"""
    n = len(keys)
    if i == 0:
        return (keys[1][ch] - keys[0][ch]) / max(keys[1]["t"] - keys[0]["t"], 1e-5)
    if i == n - 1:
        return (keys[-1][ch] - keys[-2][ch]) / max(keys[-1]["t"] - keys[-2]["t"], 1e-5)
    prev, cur, nxt = keys[i - 1][ch], keys[i][ch], keys[i + 1][ch]
    # UE 的 ClampTangent: 局部极大/极小 → 切线归零
    if (cur > prev and cur > nxt) or (cur < prev and cur < nxt):
        return 0.0
    dp = (cur - prev) / max(keys[i]["t"] - keys[i - 1]["t"], 1e-5)
    dn = (nxt - cur) / max(keys[i + 1]["t"] - keys[i]["t"], 1e-5)
    if dp * dn <= 0.0:
        return 0.0
    return 2.0 * dp * dn / (dp + dn)  # 调和平均：比算术平均更不容易过冲


def _hermite(p0: float, m0: float, p1: float, m1: float, u: float, dt: float) -> float:
    """三次 Hermite 基函数（等价于 UE FCubicInterpolation 的 ax^3+bx^2+cx+d）。"""
    u2, u3 = u * u, u * u * u
    return (
        (2.0 * u3 - 3.0 * u2 + 1.0) * p0
        + (u3 - 2.0 * u2 + u) * dt * m0
        + (-2.0 * u3 + 3.0 * u2) * p1
        + (u3 - u2) * dt * m1
    )


def sample_path(keys: list[dict[str, Any]], u: float) -> dict[str, float]:
    """在归一化时间 u∈[0,1] 上采样所有通道。"""
    # 注：曾试过用 json.dumps 指纹缓存 normalize 结果，实测单次 4.8µs → 6.2µs
    # （序列化开销 > 归一化本身）。真实调用每帧一次，不值得缓存——已回退。
    keys = normalize_path(keys)
    u = min(1.0, max(0.0, float(u)))
    idx = 0
    for i in range(len(keys) - 1):
        if u <= keys[i + 1]["t"]:
            idx = i
            break
    else:
        idx = len(keys) - 2

    a, b = keys[idx], keys[idx + 1]
    dt = max(b["t"] - a["t"], 1e-5)
    local = min(1.0, max(0.0, (u - a["t"]) / dt))
    easing = a["easing"]
    out: dict[str, float] = {}
    for ch in CHANNELS:
        if easing == "hold" or local <= 0.0:
            out[ch] = a[ch]
        elif easing == "linear":
            out[ch] = a[ch] + (b[ch] - a[ch]) * local
        elif easing == "smooth":
            s = local * local * (3.0 - 2.0 * local)
            out[ch] = a[ch] + (b[ch] - a[ch]) * s
        else:  # cubic：自动切线三次 Hermite（UE 默认）
            out[ch] = _hermite(a[ch], _auto_tangent(keys, idx, ch),
                               b[ch], _auto_tangent(keys, idx + 1, ch), local, dt)
    return out


def sample_free_path(path: list[dict[str, Any]], u: float) -> dict[str, Any]:
    """自由相机轨道采样：返回插值后的 position/look_at/fov。

    与 Rust Scene::sample_free_camera_path 共用同一套 Hermite/easing 数学。
    全部关键帧都带 position+look_at 时才有效（引擎侧也用这个条件判定模式）。
    """
    keys = normalize_path(path)
    if any("position" not in k or "look_at" not in k for k in keys):
        raise ValueError("自由相机轨道要求全部关键帧都带 position 和 look_at")
    out: dict[str, Any] = {"fov": 0.0}
    for slot in ("position", "look_at"):
        for comp in range(3):
            channel = f"{slot}_{comp}"
            probe = []
            for k in keys:
                kc = dict(k)
                kc[channel] = float(k[slot][comp])
                probe.append(kc)
            out[slot] = out.get(slot, [0.0, 0.0, 0.0])
            out[slot][comp] = _sample_one(probe, channel, u)
    out["fov"] = _sample_one(keys, "fov", u)
    return out


def _sample_one(keys: list[dict[str, Any]], channel: str, u: float) -> float:
    """对单个标量通道做 Hermite/easing 采样（sample_path 的单通道版）。"""
    u = min(1.0, max(0.0, float(u)))
    idx = 0
    for i in range(len(keys) - 1):
        if u <= keys[i + 1]["t"]:
            idx = i
            break
    else:
        idx = len(keys) - 2
    a, b = keys[idx], keys[idx + 1]
    dt = max(b["t"] - a["t"], 1e-5)
    local = min(1.0, max(0.0, (u - a["t"]) / dt))
    easing = a["easing"]
    if easing == "hold" or local <= 0.0:
        return a[channel]
    if easing == "linear":
        return a[channel] + (b[channel] - a[channel]) * local
    if easing == "smooth":
        s = local * local * (3.0 - 2.0 * local)
        return a[channel] + (b[channel] - a[channel]) * s
    return _hermite(a[channel], _auto_tangent(keys, idx, channel),
                    b[channel], _auto_tangent(keys, idx + 1, channel), local, dt)


def camera_at_time(scene: dict[str, Any], time: float) -> dict[str, float] | None:
    """按场景的 camera.path / path_duration / path_loop 求值。无 path 则返回 None。

    全部关键帧带 position+look_at 时返回 {position, look_at, fov}（自由相机），
    否则返回旧球坐标通道字典。
    """
    cam = scene.get("camera", {})
    path = cam.get("path")
    if not path:
        return None
    duration = max(_num(cam.get("path_duration", 3.0), 3.0), 1e-3)
    loop = bool(cam.get("path_loop", False))
    u = (float(time) / duration)
    if loop:
        u %= 1.0
    if all(isinstance(k, dict) and "position" in k and "look_at" in k for k in path):
        return sample_free_path(path, u)
    return sample_path(path, u)


def validate_path(path: Any) -> list[str]:
    problems: list[str] = []
    try:
        keys = normalize_path(path)
    except ValueError as exc:
        return [str(exc)]
    if len(keys) > 32:
        problems.append("运镜关键帧超过 32 个，建议精简")
    for i, k in enumerate(keys):
        if k["distance"] <= 0.1:
            problems.append(f"关键帧[{i}] distance 太小，相机可能穿进模型")
        if not 0.1 < k["fov"] < 179.0:
            problems.append(f"关键帧[{i}] fov 应在 (0, 180)")
    return problems


# ---------- 语义预设：AI 说一句名字就得到一条可渲染的运镜 ----------

def _arc_reveal() -> list[dict[str, Any]]:
    return [
        {"t": 0.0, "yaw": -42.0, "distance": 14.5, "height": 2.4, "target_y": 1.75, "fov": 44.0, "easing": "cubic"},
        {"t": 0.35, "yaw": -15.0, "distance": 12.0, "height": 2.1, "target_y": 1.70, "fov": 42.0, "easing": "cubic"},
        {"t": 0.70, "yaw": 8.0, "distance": 10.2, "height": 1.9, "target_y": 1.65, "fov": 40.0, "easing": "cubic"},
        {"t": 1.0, "yaw": 22.0, "distance": 8.8, "height": 2.2, "target_y": 1.60, "fov": 38.0, "easing": "smooth"},
    ]


def _dolly_in() -> list[dict[str, Any]]:
    return [
        {"t": 0.0, "yaw": 0.0, "distance": 16.0, "height": 2.2, "target_y": 1.6, "fov": 50.0, "easing": "smooth"},
        {"t": 0.5, "yaw": 0.0, "distance": 9.0, "height": 1.7, "target_y": 1.5, "fov": 45.0, "easing": "cubic"},
        {"t": 1.0, "yaw": 0.0, "distance": 4.6, "height": 1.2, "target_y": 1.4, "fov": 38.0, "easing": "smooth"},
    ]


def _crane_up() -> list[dict[str, Any]]:
    return [
        {"t": 0.0, "yaw": -20.0, "distance": 12.0, "height": 0.6, "target_y": 1.4, "fov": 48.0, "easing": "cubic"},
        {"t": 0.45, "yaw": 0.0, "distance": 11.0, "height": 2.2, "target_y": 1.5, "fov": 45.0, "easing": "cubic"},
        {"t": 1.0, "yaw": 18.0, "distance": 14.0, "height": 6.5, "target_y": 1.8, "fov": 42.0, "easing": "smooth"},
    ]


def _orbit_hero() -> list[dict[str, Any]]:
    return [
        {"t": 0.0, "yaw": -60.0, "distance": 5.4, "height": 1.1, "target_y": 1.1, "fov": 42.0, "easing": "cubic"},
        {"t": 0.5, "yaw": 0.0, "distance": 5.0, "height": 1.0, "target_y": 1.1, "fov": 42.0, "easing": "cubic"},
        {"t": 1.0, "yaw": 60.0, "distance": 5.4, "height": 1.1, "target_y": 1.1, "fov": 42.0, "easing": "smooth"},
    ]


def _hold_push() -> list[dict[str, Any]]:
    """硬切两镜：UE 的 RCIM_Constant 思路，适合预告片节奏。"""
    return [
        {"t": 0.0, "yaw": -25.0, "distance": 14.0, "height": 2.0, "target_y": 1.6, "fov": 46.0, "easing": "hold"},
        {"t": 0.45, "yaw": -25.0, "distance": 14.0, "height": 2.0, "target_y": 1.6, "fov": 46.0, "easing": "cubic"},
        {"t": 1.0, "yaw": 20.0, "distance": 7.0, "height": 1.4, "target_y": 1.5, "fov": 36.0, "easing": "smooth"},
    ]


CAMERA_PATH_PRESETS: dict[str, dict[str, Any]] = {
    "arc_reveal": {"description": "侧后方绕拍到正面 + 推进 + 轻抬镜头（电影感最强）", "duration": 3.0, "keys": _arc_reveal},
    "dolly_in": {"description": "正面匀速推轨，最后定格特写", "duration": 2.6, "keys": _dolly_in},
    "crane_up": {"description": "低机位升起至俯瞰，展示场景全貌", "duration": 3.2, "keys": _crane_up},
    "orbit_hero": {"description": "主体环绕 120°，模型展示用", "duration": 4.0, "keys": _orbit_hero},
    "hold_push": {"description": "前半段硬切定镜，后半段快速推进", "duration": 2.8, "keys": _hold_push},
}


def camera_path_preset_names() -> list[str]:
    return list(CAMERA_PATH_PRESETS)


def build_camera_path(name: str, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """返回 {'path': [...], 'path_duration': float, 'path_loop': bool}，可直接塞进 camera。"""
    if name not in CAMERA_PATH_PRESETS:
        raise ValueError(f"未知运镜预设 {name}，可选 {list(CAMERA_PATH_PRESETS)}")
    preset = CAMERA_PATH_PRESETS[name]
    keys = normalize_path(copy.deepcopy(preset["keys"]()))
    result: dict[str, Any] = {"path": keys, "path_duration": float(preset["duration"]), "path_loop": False}
    for k, v in (overrides or {}).items():
        if k == "duration":
            result["path_duration"] = max(0.1, _num(v, 3.0))
        elif k == "loop":
            result["path_loop"] = bool(v)
        elif k in ("yaw", "distance", "height", "target_y", "fov"):
            # 整条轨道平移/缩放某通道：用于把预设适配到具体场景
            delta = _num(v, 0.0)
            for key in result["path"]:
                key[k] += delta
        else:
            raise ValueError(f"未知运镜覆盖项 {k}")
    return result


def describe_path(keys: Any, samples: int = 8) -> dict[str, Any]:
    """给 AI 的可读摘要：关键帧表 + 采样点 + 2D 轨迹 SVG。"""
    norm = normalize_path(keys)
    pts = [sample_path(norm, i / max(samples - 1, 1)) for i in range(samples)]
    return {
        "keyframes": norm,
        "samples": [{"u": round(i / max(samples - 1, 1), 3),
                     **{ch: round(p[ch], 2) for ch in CHANNELS}}
                    for i, p in enumerate(pts)],
        "top_down_svg": path_svg(norm),
        "note": "top_down_svg 可直接存成 .svg 查看相机轨迹；场景按 time/path_duration 求值",
    }


def path_svg(keys: Any, width: int = 480, height: int = 320) -> str:
    """俯视图：相机绕原点位置 + 关键帧连线（x = sin(yaw)*dist, z = cos(yaw)*dist）。"""
    norm = normalize_path(keys)
    pts = []
    for k in norm:
        rad = math.radians(k["yaw"])
        pts.append((math.sin(rad) * k["distance"], math.cos(rad) * k["distance"]))
    m = max(max(abs(x) for x, _ in pts), max(abs(z) for _, z in pts), 1.0) * 1.15
    def px(x: float) -> float:
        return width / 2 + x / m * (width / 2 - 24)
    def py(z: float) -> float:
        return height / 2 + z / m * (height / 2 - 24)
    poly = " ".join(f"{px(x):.1f},{py(z):.1f}" for x, z in pts)
    dots = []
    for i, (x, z) in enumerate(pts):
        dots.append(f'<circle cx="{px(x):.1f}" cy="{py(z):.1f}" r="4" fill="#2563eb"/>'
                    f'<text x="{px(x) + 7:.1f}" y="{py(z) - 7:.1f}" font-size="10" fill="#334155">K{i}</text>')
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}">'
        f'<rect width="{width}" height="{height}" fill="#f8fafc"/>'
        f'<line x1="0" y1="{height/2}" x2="{width}" y2="{height/2}" stroke="#cbd5e1"/>'
        f'<line x1="{width/2}" y1="0" x2="{width/2}" y2="{height}" stroke="#cbd5e1"/>'
        f'<circle cx="{width/2}" cy="{height/2}" r="6" fill="#f59e0b"/>'
        f'<text x="{width/2 + 9}" y="{height/2 - 9}" font-size="11" fill="#92400e">主体</text>'
        f'<polyline points="{poly}" fill="none" stroke="#2563eb" stroke-width="2" stroke-dasharray="5 3"/>'
        + "".join(dots) + "</svg>"
    )
