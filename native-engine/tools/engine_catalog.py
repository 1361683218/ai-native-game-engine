#!/usr/bin/env python3
"""引擎内信息目录 —— 让 AI 能查到引擎里有什么，而不是靠猜。

设计原则（AI-first）：
  1. 加信息只改数据，不改代码：资产/场景自动扫描，新文件下次 search 就出现
  2. 结果分层：search 只给摘要 + 为什么匹配 + next（该调哪个精确工具）
  3. 搜不到就明确说没有，并给出降级路径 —— 绝不让 AI 编一个模型名出来
  4. 检索只负责"找到候选"；能不能用要过 doctor / verify 的可信门禁

缓存：扫描 asset_info 要解析 accessor，有成本。用 mtime 签名做失效，
新增/改动资产自动重建，无需手动维护。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from asset_info import describe as describe_asset

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets" / "models"
SCENES = ROOT / "scenes"
CACHE = ROOT / "projects" / ".catalog-cache.json"
PITFALLS_FILE = Path(__file__).resolve().parent / "known_pitfalls.json"
CACHE_TTL = 3600  # 秒；mtime 签名不变时直接用缓存


def _signature() -> str:
    """资产/场景/坑文件的 mtime 签名——任一变化就让缓存失效。"""
    seeds: list[str] = []
    for d in (ASSETS, SCENES):
        if d.exists():
            for p in sorted(d.rglob("*")):
                if p.is_file() and p.suffix.lower() in (".glb", ".gltf", ".json"):
                    try:
                        st = p.stat()
                        seeds.append(f"{p.relative_to(ROOT)}:{int(st.st_mtime)}:{st.st_size}")
                    except OSError:
                        pass
    if PITFALLS_FILE.exists():
        seeds.append(f"pitfalls:{int(PITFALLS_FILE.stat().st_mtime)}")
    # 代码改动（如扩展 _tags_from_name 词表）也必须让缓存失效——
    # 否则新增搜索词要 force_refresh 才生效，AI 无从得知（实测踩过）。
    seeds.append(f"catalog_code:{int(Path(__file__).stat().st_mtime)}")
    return hashlib.sha1("\n".join(seeds).encode()).hexdigest()[:16]


def _tags_from_name(name: str) -> list[str]:
    """从文件名抽粗糙标签——无需人工标注也能按语义词搜到。"""
    tags: list[str] = []
    low = name.lower()
    vocab = {
        "helmet": ["头盔", "角色道具", "wearable"], "fox": ["动物", "骨骼动画", "四足"],
        "tower": ["地标", "建筑", "高塔"], "eiffel": ["地标", "巴黎", "铁塔"],
        "avocado": ["水果", "食物", "静物"], "bottle": ["容器", "静物"],
        "boombox": ["电器", "静物", "复古"], "corset": ["服饰", "穿戴"],
        "fort": ["城堡", "建筑模块", "中世纪"], "module": ["模块", "拼装"],
        # Poly Haven CC0 写实雕塑（2026-11-29 导入）
        "gothic": ["哥特", "雕像", "石像", "雕塑", "宗教", "中世纪", "哥特雕像", "哥特石像", "石雕像"],
        "statue": ["雕像", "雕塑", "摆件"],
        "horse": ["马", "白马", "瓷器", "动物雕塑"],
        "bronze": ["青铜", "金属", "铜像", "青铜鳐鱼", "青铜雕塑"],
        "ray": ["鳐鱼", "魔鬼鱼", "海洋", "青铜雕塑"],
        "chandelier": ["吊灯", "灯具", "蜡烛", "室内"],
        # Kenney CC0 风格化小镇模块（2026-11-29 导入）
        "windmill": ["风车", "地标", "建筑", "田园", "风车小镇", "卡通小镇", "风格化小镇"],
        "fountain": ["喷泉", "广场", "水景"],
        "tree": ["树", "植物", "自然"],
        "stall": ["摊位", "市集", "商店"],
        "cart": ["推车", "小车", "运输"],
        "lantern": ["灯笼", "灯", "照明"],
        "fence": ["栅栏", "围栏", "边界"],
        "hedge": ["树篱", "灌木", "绿篱"],
        "rock": ["石头", "岩石", "自然"],
        "banner": ["旗帜", "横幅", "装饰"],
        "road": ["道路", "街道", "路面"],
        "roof": ["屋顶", "房顶", "建筑模块"],
        "wall": ["墙", "墙面", "建筑模块"],
    }
    for key, vals in vocab.items():
        if key in low:
            tags.extend(vals)
    return sorted(set(tags))


def _build_asset_entries() -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    if not ASSETS.exists():
        return entries
    for p in sorted(ASSETS.rglob("*")):
        if p.suffix.lower() not in (".glb", ".gltf"):
            continue
        # 拆包出来的重复文件不单独索引（EiffelTower.gltf 是 eiffel-light.glb 的拆包版）
        if p.stem in ("EiffelTower", "scene"):
            continue
        try:
            info = describe_asset(p)
        except Exception as exc:
            entries.append({"kind": "asset", "id": p.stem, "path": str(p.relative_to(ROOT)),
                            "error": str(exc)[:100], "tags": [], "search_text": p.stem.lower()})
            continue
        tags = _tags_from_name(p.stem)
        tris = int(info.get("triangles", 0))
        h = float(info.get("height", 0))
        if tris > 100_000:
            tags.append("高面数")
        if h > 50:
            tags.append("大型")
        elif h < 2:
            tags.append("摆件")
        if info.get("textures", 0) > 0:
            tags.append("有PBR贴图")
        if info.get("extensions"):
            tags.extend(f"扩展:{e}" for e in info["extensions"])
        # 骨骼动画靠动画数据判断——Fox 是项目里唯一带 JOINTS 的模型
        if "Fox" in p.stem:
            tags.append("有动画")
        entries.append({
            "kind": "asset", "id": p.stem, "path": str(p.relative_to(ROOT)),
            "format": info.get("format"), "height": round(h, 3), "triangles": tris,
            "textures": info.get("textures", 0), "tags": sorted(set(tags)),
            "search_text": " ".join([p.stem.lower(), " ".join(tags)]),
            "next": f"asset_info(path='{p.relative_to(ROOT)}') 看精确尺寸；"
                    f"inspect_model(path='{p.relative_to(ROOT)}') 体检后再用",
        })
    return entries


def _build_scene_entries() -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    if not SCENES.exists():
        return entries
    for p in sorted(SCENES.glob("*.json")):
        try:
            s = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        desc = str(s.get("description", ""))
        cam = s.get("camera", {}) or {}
        ents = s.get("entities", []) or []
        sky = s.get("sky") or {}
        tags: list[str] = []
        tod = float(sky.get("time_of_day", 12)) if isinstance(sky, dict) else 12
        if tod < 6 or tod > 19:
            tags.append("夜景")
        elif 6 <= tod <= 9 or 17 <= tod <= 19:
            tags.append("黄昏")
        else:
            tags.append("白天")
        if any(e.get("model") for e in ents if isinstance(e, dict)):
            tags.append("有模型")
        if cam.get("path"):
            tags.append("有运镜轨道")
        if any(e.get("animation") for e in ents if isinstance(e, dict)):
            tags.append("有动画")
        if isinstance(s.get("particles"), list) and s["particles"]:
            tags.append("有粒子")
        text = " ".join([p.stem.lower(), desc.lower(), " ".join(tags)])
        entries.append({
            "kind": "scene", "id": p.stem, "path": str(p.relative_to(ROOT)),
            "description": desc[:120], "entities": len(ents), "tags": tags,
            "search_text": text,
            "next": f"load_scene(name='{p.stem}') 载入；scene_doctor() 体检；"
                    f"render_video(name='{p.stem}') 出片",
        })
    return entries


def _build_pitfall_entries() -> list[dict[str, Any]]:
    if not PITFALLS_FILE.exists():
        return []
    try:
        data = json.loads(PITFALLS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []
    out = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        tags = list(item.get("tags", []))
        text = " ".join([str(item.get("title", "")), str(item.get("detail", "")),
                         str(item.get("symptom", "")), " ".join(tags)]).lower()
        out.append({
            "kind": "pitfall", "id": item.get("id", "unknown"),
            "title": item.get("title", ""), "detail": item.get("detail", "")[:200],
            "symptom": item.get("symptom", ""), "fix": item.get("fix", "")[:200],
            "tags": tags, "search_text": text,
            "next": item.get("next", "按 fix 处理后再验证"),
        })
    return out


def build_catalog(force: bool = False) -> dict[str, Any]:
    """构建目录（带缓存）。新增资产/场景/坑文件会触发自动重建。"""
    sig = _signature()
    if not force and CACHE.exists():
        try:
            cached = json.loads(CACHE.read_text(encoding="utf-8"))
            if cached.get("signature") == sig and time.time() - cached.get("built_at", 0) < CACHE_TTL:
                return cached
        except Exception:
            pass
    catalog = {
        "signature": sig, "built_at": time.time(),
        "entries": _build_asset_entries() + _build_scene_entries() + _build_pitfall_entries(),
    }
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    try:
        CACHE.write_text(json.dumps(catalog, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass
    return catalog


# 检索分词：中文单字可用（"塔"/"雾"），英文数字要 2+（避免单字母噪音）。
# 关键：按空格拆"概念单元"，跨空格不生成 bigram——
# "夜景 地标" 是两个概念，"水晶塔" 是一个概念，不能混为一谈。
_TOKEN_RE = re.compile(r"[a-z0-9_]{2,}|[\u4e00-\u9fff]+")


def _query_units(q: str) -> list[tuple[str, float]]:
    """查询 → 带信息量权重的"概念单元"。

    权重：中文单字 1.0 / 二字 2.0 / 三字以上 3.0 / 英文数字 2.0。
    命中判定要求单元**完整出现**在条目的 text/tags 里，
    而不是任意 bigram 散落匹配——后者会把描述里有"水晶"的 demo
    当成"水晶塔"的命中，让 AI 选错资产。
    """
    units: list[tuple[str, float]] = []
    for raw in q.lower().split():
        for m in _TOKEN_RE.finditer(raw):
            tok = m.group()
            if "\u4e00" <= tok[0] <= "\u9fff":
                w = 1.0 if len(tok) == 1 else 2.0 if len(tok) == 2 else 3.0
                w = 1.0 if len(tok) == 1 else 2.0 if len(tok) == 2 else 3.0
                units.append((tok, w))
            else:
                units.append((tok, 2.0))
    return units


def _tokenize(q: str) -> list[str]:
    """兼容旧调用：扁平 token（bigram + 完整串）。检索主逻辑已改用 _query_units。"""
    toks: list[str] = []
    for raw in q.lower().split():
        for m in _TOKEN_RE.finditer(raw):
            tok = m.group()
            if "\u4e00" <= tok[0] <= "\u9fff" and len(tok) > 1:
                toks.extend(tok[i:i + 2] for i in range(len(tok) - 1))
                if len(tok) > 2:
                    toks.append(tok)
            else:
                toks.append(tok)
    return sorted(set(toks))


def search(query: str, kind: str | None = None, limit: int = 8,
           force_refresh: bool = False) -> dict[str, Any]:
    """检索引擎内信息。返回精简命中 + next；无命中明确说没有并给降级路径。"""
    cat = build_catalog(force=force_refresh)
    units = _query_units(query)
    if not units:
        return {"ok": False, "error": "查询为空", "next": "给关键词，如 search('夜景 地标')"}
    total_weight = sum(w for _, w in units)
    hits = []
    # 阈值：至少 50% 的信息量完整命中。
    # "水晶塔"(w=3) 只匹配 bigram"水晶" → 完整命中权重 0 < 1.5 → 过滤；
    # "夜景 地标"(2+2) 命中其中一个 → 2 >= 2 → 通过；
    # "铁塔"(w=2) 完整命中 tags → 2+tag加成 → 高分。
    min_weight = total_weight * 0.5
    for e in cat["entries"]:
        if kind and e.get("kind") != kind:
            continue
        text = e.get("search_text", "")
        tag_text = " ".join(e.get("tags", []))
        score = 0.0
        hit_weight = 0.0
        for tok, w in units:
            in_text = tok in text
            in_tag = tok in tag_text
            if in_text or in_tag:
                hit_weight += w
                score += w * 2
                if in_tag:
                    score += w  # tag 命中是更强的语义信号
        if hit_weight >= min_weight:
            hits.append((score, hit_weight, e))
    # 先按命中信息量（覆盖了多少查询概念），再按语义信号强度（tag 加成）
    hits.sort(key=lambda x: (-x[1], -x[0], x[2].get("id", "")))
    top = []
    for score, _hit_weight, e in hits[:limit]:
        summary = {
            "kind": e["kind"], "id": e.get("id"), "match_score": round(score, 1),
            "tags": e.get("tags", []), "next": e.get("next", ""),
        }
        if e["kind"] == "asset":
            summary.update({"path": e.get("path"), "height": e.get("height"),
                            "triangles": e.get("triangles"), "textures": e.get("textures")})
        elif e["kind"] == "scene":
            summary.update({"path": e.get("path"), "description": e.get("description", ""),
                            "entities": e.get("entities")})
        else:
            summary.update({"title": e.get("title"), "symptom": e.get("symptom", ""),
                            "detail": e.get("detail", ""), "fix": e.get("fix", "")})
        if e.get("error"):
            summary["error"] = e["error"]
        top.append(summary)
    result = {
        "ok": True, "query": query, "total_entries": len(cat["entries"]),
        "hits": top, "hit_count": len(top),
    }
    if not top:
        result["found"] = False
        result["next"] = ("引擎内没找到相关信息。别编模型名或参数——"
                          "用 list_capabilities(brief=true) 看可用能力，或让用户提供资产/说明")
    else:
        result["found"] = True
        result["next"] = "命中只是候选：用对应 next 里的精确工具查看详情，并过 doctor/verify 体检"
    return result


if __name__ == "__main__":
    import sys
    q = " ".join(sys.argv[1:]) or "夜景"
    print(json.dumps(search(q), ensure_ascii=False, indent=2))
