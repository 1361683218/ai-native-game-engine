#!/usr/bin/env python3
"""材质视觉契约（v5.9）——引擎自己知道"对的材质长什么样"，不用 AI 写 expect。

背景：前四轮 AI 得手动写 `expect={min_chroma:10}` 才知道该断言什么。
但 AI 不一定知道 brick 该偏红、terrazzo 靠彩点（色度反而低）。
本模块给每种 material 内置一份"视觉指纹"，渲染后自动遍历场景里的实体，
定位 → 采样 → 比对指纹 → 报告哪个实体视觉退化。

阈值来自真实黄金渲染（ai_material_fixed.png）提取，不是拍脑袋：
  marble   chroma~10  var~193  r-g~-7  g-b~-8  （偏冷 + 高方差纹理）
  brick    chroma~13  var~36   r-g~+18 g-b~+2  （强红）
  wood     chroma~10  var~29   r-g~+9  g-b~+7  （暖棕）
  terrazzo chroma~2   var~344  r-g~+1  g-b~+2  （中性灰 + 超高方差彩点）
退化对照（ai_material_out.png）：brick 的 r-g 从 +18 掉到 -2.8 → 契约 r-g>=8 精确抓到。

用法：
  from visual_contract import verify_visuals
  r = verify_visuals(scene, "projects/x/render.png")
  # {"ok":False, "checked":4, "failures":[...], "summary":"..."}
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from visual_probe import locate_entity, probe_region

# 每种材质的视觉契约：字段名对应 probe_region 返回值 / mean_rgb 派生量。
# min/max 是宽松区间——只抓"明显退化"，不因光照/抗锯齿的小波动误杀。
CONTRACTS: dict[str, dict[str, Any]] = {
    "marble": {
        "min_variance": 60.0,     # 大理石必须有灰纹（方差），不是纯色
        "max_r_minus_g": 2.0,     # 偏冷/中性，不该发红
    },
    "brick": {
        "min_r_minus_g": 8.0,     # 砖必须偏红——退化成灰时 r-g≈0 会抓到
        "min_chroma": 8.0,
    },
    "wood": {
        "min_r_minus_g": 4.0,     # 木纹暖棕：R 明显高于 G
        "min_g_minus_b": 3.0,     # 且 G 高于 B（棕色不是红色）
    },
    "terrazzo": {
        "min_variance": 120.0,    # 水磨石靠彩点碎石——方差极高（色度反而低）
    },
}


def _check(metric: dict[str, Any], contract: dict[str, Any]) -> tuple[bool, list[str]]:
    rg = metric["mean_rgb"][0] - metric["mean_rgb"][1]
    gb = metric["mean_rgb"][1] - metric["mean_rgb"][2]
    vals = {"min_variance": metric["color_variance"],
            "min_chroma": metric["chroma"],
            "min_r_minus_g": rg, "max_r_minus_g": rg,
            "min_g_minus_b": gb}
    failures = []
    for key, threshold in contract.items():
        v = vals.get(key)
        if v is None:
            continue
        if key.startswith("min_") and v < float(threshold):
            failures.append(f"{key}={round(v, 1)} < {threshold}")
        elif key.startswith("max_") and v > float(threshold):
            failures.append(f"{key}={round(v, 1)} > {threshold}")
    return not failures, failures


def verify_visuals(scene: dict[str, Any], png: str | Path,
                   shrink: float = 0.15) -> dict[str, Any]:
    """遍历场景里带 material 的实体，自动定位 + 采样 + 比对视觉契约。

    只看 material（语义材质预设）——pattern 是简单图案，没有色相契约。
    返回 ok=False 时 failures 里带具体实体和违约指标，next 给排查建议。
    """
    p = Path(png)
    if not p.exists():
        return {"ok": False, "error": f"PNG 不存在: {png}",
                "next": "先 render 出图，再传 png 路径"}
    results = []
    for ent in scene.get("entities", []):
        mat = ent.get("material")
        if not mat or mat == "none":
            continue
        contract = CONTRACTS.get(mat)
        if not contract:
            results.append({"entity_id": ent.get("id", "?"), "material": mat,
                            "ok": True, "skipped": f"材质 '{mat}' 暂无视觉契约"})
            continue
        loc = locate_entity(scene, str(ent.get("id", "")), shrink)
        if not loc["ok"]:
            results.append({"entity_id": ent.get("id", "?"), "material": mat,
                            "ok": False, "error": loc["error"]})
            continue
        probe = probe_region(p, loc["region"])
        if not probe["ok"]:
            results.append({"entity_id": ent.get("id", "?"), "material": mat,
                            "ok": False, "error": probe["error"]})
            continue
        passed, failures = _check(probe, contract)
        results.append({
            "entity_id": ent.get("id", "?"), "material": mat,
            "ok": passed, "region": loc["region"],
            "chroma": probe["chroma"], "variance": probe["color_variance"],
            "mean_rgb": probe["mean_rgb"],
            "failures": failures,
        })
    bad = [r for r in results if not r["ok"]]
    return {
        "ok": not bad,
        "checked": len(results),
        "passed": len(results) - len(bad),
        "failed": len(bad),
        "results": results,
        "failures": [{"entity_id": r["entity_id"], "material": r["material"],
                      "why": r.get("failures") or [r.get("error", "")]} for r in bad],
        "next": ("全部材质视觉契约通过" if not bad else
                 "有材质视觉退化：检查 material 拼写/法线投影/材质函数；"
                 "用 visual_probe(entity_id=...) 看具体区域统计"),
    }


if __name__ == "__main__":
    import json
    import sys
    scene = json.loads(Path(sys.argv[1]).read_text())
    print(json.dumps(verify_visuals(scene, sys.argv[2]), ensure_ascii=False, indent=2))
