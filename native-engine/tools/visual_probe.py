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
