#!/usr/bin/env python3
"""区域级视觉断言（v5.7）——让 AI 渲染后能机器化验证画面，不靠肉眼猜。

背景：v5.6 时 AI 搭四材质展示台，肉眼看图才发现砖块正面纯灰——
全图 STATS_JSON 抓不到（其它面有纹理，均值正常）。本模块对**指定区域**采样，
返回颜色/亮度方差、主色、是否纯色，并能对期望做断言。

用法：
  from visual_probe import probe_region, assert_region
  r = probe_region("projects/show/render.png", [0.35, 0.3, 0.15, 0.4])
  # r: {"ok":True,"variance":..., "is_flat":..., "dominant":...}
  a = assert_region(png, region, {"min_variance": 100.0})
  # a: {"ok":False,"error":"区域几乎是纯色（方差 12 < 100）","next":"..."}
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    from PIL import Image
except ImportError:  # pragma: no cover - 环境没 Pillow 时给明确指引
    Image = None  # type: ignore


def _sample(png: str | Path, region: list[float] | tuple[float, ...]) -> tuple[list[tuple[int, int, int]], tuple[int, int]]:
    """从 PNG 的归一化区域 [x,y,w,h] 采样像素，返回 (rgb列表, 原图尺寸)。"""
    p = Path(png)
    if not p.exists():
        raise FileNotFoundError(f"PNG 不存在: {png}")
    if Image is None:
        raise RuntimeError("缺少 Pillow：pip install pillow（视觉断言需要解码 PNG）")
    if len(region) != 4 or any(not isinstance(v, (int, float)) for v in region):
        raise ValueError("region 必须是 [x, y, w, h] 四个归一化数字（0~1）")
    x, y, w, h = region
    if any(v < 0 or v > 1 for v in (x, y)) or w <= 0 or h <= 0 or x + w > 1.001 or y + h > 1.001:
        raise ValueError("region 越界：x+y 是左上角，w/h 是宽高，都需在 0~1 内且 x+w<=1, y+h<=1")
    with Image.open(p) as im:
        im = im.convert("RGB")
        iw, ih = im.size
        box = (int(x * iw), int(y * ih), int((x + w) * iw), int((y + h) * ih))
        crop = im.crop(box)
        # 区域可能很大，降采样到 128×128 上限即可反映纹理统计
        crop.thumbnail((128, 128))
        px = list(crop.getdata())
    return px, (iw, ih)


def probe_region(png: str | Path, region: list[float] | tuple[float, ...]) -> dict[str, Any]:
    """采样区域，返回可机器判断的视觉统计。"""
    try:
        px, size = _sample(png, region)
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        return {"ok": False, "error": str(e), "next": "检查 png 路径与 region 格式 [x,y,w,h]"}
    n = len(px)
    if n == 0:
        return {"ok": False, "error": "区域为空", "next": "region 的 w/h 太小，放大区域"}
    rs = [p[0] for p in px]
    gs = [p[1] for p in px]
    bs = [p[2] for p in px]
    luma = [0.2126 * r + 0.7152 * g + 0.0722 * b for r, g, b in px]

    def var(vals: list[float]) -> float:
        m = sum(vals) / len(vals)
        return sum((v - m) ** 2 for v in vals) / len(vals)

    # 量化主色（每通道 32 一档 = 8 档，256/8），取占比最高的色桶。
    # v5.7 修正：原来 64 一档（仅 4 档）把红砖和纯灰都归到 [96,96,96]，无法区分。
    step = 32
    bins: dict[tuple[int, int, int], int] = {}
    for r, g, b in px:
        k = (r // step, g // step, b // step)
        bins[k] = bins.get(k, 0) + 1
    top = sorted(bins.items(), key=lambda kv: -kv[1])[:3]
    dominant = [{"rgb": [k[0] * step + step // 2, k[1] * step + step // 2, k[2] * step + step // 2],
                 "ratio": round(c / n, 3)} for k, c in top]

    color_var = (var(rs) + var(gs) + var(bs)) / 3
    luma_var = var(luma)
    mean_r, mean_g, mean_b = sum(rs) / n, sum(gs) / n, sum(bs) / n
    # 色度：RGB 通道间的平均差异。纯灰面即使有光照渐变（方差高）色度也接近 0。
    # v5.6 brick 正面纯灰 bug：方差 74 但色度只有 ~5；修好后色度 ~13。
    chroma = (abs(mean_r - mean_g) + abs(mean_g - mean_b) + abs(mean_r - mean_b)) / 3
    # 纯色判定 v5.7：色度低即判纯色，不再要求方差低——
    # 光照渐变让纯灰面的方差也有 74，原来 is_flat=False 会骗过 not_flat 断言。
    is_flat = chroma < 8.0
    return {
        "ok": True,
        "png": str(png),
        "region": list(region),
        "image_size": list(size),
        "samples": n,
        "mean_rgb": [round(mean_r, 1), round(mean_g, 1), round(mean_b, 1)],
        "chroma": round(chroma, 1),
        "color_variance": round(color_var, 1),
        "luma_variance": round(luma_var, 1),
        "dominant": dominant,
        "is_flat": is_flat,
        "next": ("区域几乎是纯色——检查该面的材质/贴图/法线投影（v5.6 brick 正面纯灰就是这类 bug）"
                 if is_flat else "区域有纹理变化，符合预期"),
    }


def assert_region(png: str | Path, region: list[float] | tuple[float, ...],
                  expect: dict[str, Any] | None = None) -> dict[str, Any]:
    """对区域做断言。expect 支持 min_chroma（最关键，抓灰面退化）/ min_variance /
    max_variance / not_flat（等价 chroma>=8）/ mean_rgb_near (含 tolerance) /
    min_dominant_ratio。失败时给可执行 next。"""
    r = probe_region(png, region)
    if not r["ok"]:
        return r
    expect = expect or {}
    failures = []
    cv = r["color_variance"]
    if "min_variance" in expect and cv < float(expect["min_variance"]):
        failures.append(f"颜色方差 {cv} < 要求 {expect['min_variance']}（区域太纯）")
    if "max_variance" in expect and cv > float(expect["max_variance"]):
        failures.append(f"颜色方差 {cv} > 上限 {expect['max_variance']}（太花）")
    if "min_chroma" in expect and r["chroma"] < float(expect["min_chroma"]):
        failures.append(f"色度 {r['chroma']} < 要求 {expect['min_chroma']}（区域偏灰/无色，可能是材质退化）")
    if expect.get("not_flat") and r["is_flat"]:
        failures.append("区域判定为纯色，但期望有纹理")
    if "mean_rgb_near" in expect:
        target = expect["mean_rgb_near"]
        tol = float(expect.get("tolerance", 40.0))
        if isinstance(target, list) and len(target) == 3:
            diff = [abs(a - b) for a, b in zip(r["mean_rgb"], target)]
            if max(diff) > tol:
                failures.append(f"主色偏差 {[round(d, 1) for d in diff]} > 容差 {tol}")
    if "min_dominant_ratio" in expect:
        top_ratio = r["dominant"][0]["ratio"] if r["dominant"] else 0.0
        if top_ratio < float(expect["min_dominant_ratio"]):
            failures.append(f"主色占比 {top_ratio} < 要求 {expect['min_dominant_ratio']}")
    r["expect"] = expect
    r["pass"] = not failures
    if failures:
        r["error"] = "; ".join(failures)
        r["next"] = ("检查该面的材质/贴图/法线投影；用 render 看区域位置，"
                     "再用 scene_doctor / field_info 核对参数")
    return r


def locate_entity(scene: dict[str, Any], entity_id: str,
                  shrink: float = 0.15) -> dict[str, Any]:
    """从场景几何算出实体在屏幕上的归一化区域 [x,y,w,h]，给 visual_probe 用。

    复用 camera_framing.project_bbox（与 Rust Camera 完全对齐的投影），
    把实体中心±scale/2 的 AABB 投到 NDC 再转像素坐标。shrink 是边缘收缩比例
    （默认 0.15，避免采到相邻物体/抗锯齿边缘）。

    AI 不用再猜坐标：locate_entity(scene, "brick") → region → visual_probe(region)。
    """
    import math
    ents = scene.get("entities", [])
    ent = next((e for e in ents if e.get("id") == entity_id), None)
    if not ent:
        return {"ok": False, "error": f"场景里没有实体 '{entity_id}'",
                "suggest": [e.get("id", "?") for e in ents][:8],
                "next": "用 reflect() 看全部实体 id"}
    pos = ent.get("position") or [0.0, 0.0, 0.0]
    scl = ent.get("scale") or [1.0, 1.0, 1.0]
    if len(pos) != 3 or len(scl) != 3:
        return {"ok": False, "error": "实体的 position/scale 必须是三元组", "next": "检查场景 JSON"}
    shape = str(ent.get("shape", "cube")).lower()
    # 程序化几何 local bbox：cube/sphere 是 ±0.5；plane 压扁 y；cylinder/cone 高度 ±0.5
    half = [abs(float(scl[i])) * 0.5 for i in range(3)]
    if shape == "plane":
        half[1] = 0.02
    bmin = [float(pos[i]) - half[i] for i in range(3)]
    bmax = [float(pos[i]) + half[i] for i in range(3)]
    cam = {k: v for k, v in (scene.get("camera") or {}).items() if v is not None}
    # 与 engine-math::Mat4::look_at 完全一致的约定：z=eye-target（不是 forward），x=up×z。
    # camera_framing.project_bbox 用 forward=target-eye、right=up×forward，水平轴正好反——
    # 那边只做出画检测（对左右不敏感），但定位区域必须对齐引擎渲染矩阵。
    yaw = math.radians(float(cam.get("yaw", 0.0)))
    dist = max(float(cam.get("distance", 10.0)), 1e-3)
    height = float(cam.get("height", 2.0))
    pitch = max(0.05, min(1.2, math.atan(height / dist)))
    target = [0.0, float(cam.get("target_y", 1.5)), 0.0]
    eye = [target[0] + math.sin(yaw) * math.cos(pitch) * dist,
           target[1] + math.sin(pitch) * dist,
           target[2] + math.cos(yaw) * math.cos(pitch) * dist]

    def sub(a, b): return [a[i] - b[i] for i in range(3)]
    def dot(a, b): return sum(a[i] * b[i] for i in range(3))
    def cross(a, b): return [a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]]
    def norm(v):
        m = math.sqrt(dot(v, v)) or 1.0
        return [c / m for c in v]
    z = norm(sub(eye, target))
    ax = norm(cross([0.0, 1.0, 0.0], z))
    ay = cross(z, ax)
    fov = max(float(cam.get("fov", 45.0)), 1.0)
    f = 1.0 / math.tan(math.radians(fov) / 2.0)
    aspect = 16.0 / 9.0
    ndc = []
    for i in range(8):
        pt = [bmin[0] if i & 1 == 0 else bmax[0],
              bmin[1] if i & 2 == 0 else bmax[1],
              bmin[2] if i & 4 == 0 else bmax[2]]
        v = sub(pt, eye)
        depth = -dot(v, z)  # 相机前方 depth>0（z 指向后方）
        if depth <= 1e-6:
            return {"ok": False, "error": f"实体 '{entity_id}' 在相机后方",
                    "next": "调整 camera 或实体位置后重试"}
        ndc.append((dot(v, ax) * f / aspect / depth, dot(v, ay) * f / depth))
    xs = [q[0] for q in ndc]; ys = [q[1] for q in ndc]
    xmin, xmax, ymin, ymax = min(xs), max(xs), min(ys), max(ys)
    visible = xmin >= -1 and xmax <= 1 and ymin >= -1 and ymax <= 1
    # NDC [-1,1] → 归一化像素 [0,1]，注意 Y 翻转
    x = (xmin + 1.0) / 2.0
    y = (1.0 - ymax) / 2.0
    w = (xmax - xmin) / 2.0
    h = (ymax - ymin) / 2.0
    # 收缩边缘，避免采到相邻实体
    sx, sy = w * shrink, h * shrink
    x, y, w, h = x + sx, y + sy, w - 2 * sx, h - 2 * sy
    region = [round(max(0.0, min(1.0, x)), 4), round(max(0.0, min(1.0, y)), 4),
              round(max(0.001, min(1.0, w)), 4), round(max(0.001, min(1.0, h)), 4)]
    if region[0] + region[2] > 1.0: region[2] = round(1.0 - region[0], 4)
    if region[1] + region[3] > 1.0: region[3] = round(1.0 - region[1], 4)
    return {"ok": True, "entity_id": entity_id, "shape": shape,
            "region": region, "visible": visible,
            "overflow": [] if visible else ["out_of_frame"], "shrink": shrink,
            "next": ("实体出画，region 可能不准——先 frame_subject 或调相机"
                     if not visible
                     else "把 region 传给 visual_probe 做区域断言")}
