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


# 中文按二元词（bigram）切，英文按词切。
# 单字会灾难性误命中（"不存在的xyz" 匹配到含"的"的所有条目）——绝不保留单字。
_TOKEN_RE = re.compile(r"[a-z0-9_]{2,}|[\u4e00-\u9fff]{2,}")


def _tokenize(q: str) -> list[str]:
    out: list[str] = []
    for m in _TOKEN_RE.finditer(q.lower()):
        tok = m.group()
        if "\u4e00" <= tok[0] <= "\u9fff":
            # 中文整串 + 相邻二元词；"夜景地标" → 夜景/景地/地标/夜景地标
            out.extend(tok[i:i + 2] for i in range(len(tok) - 1))
            if len(tok) > 2:
                out.append(tok)
        else:
            out.append(tok)
    return sorted(set(out))


def search(query: str, kind: str | None = None, limit: int = 8,
           force_refresh: bool = False) -> dict[str, Any]:
    """检索引擎内信息。返回精简命中 + next；无命中明确说没有并给降级路径。"""
    cat = build_catalog(force=force_refresh)
    toks = _tokenize(query)
    if not toks:
        return {"ok": False, "error": "查询为空", "next": "给关键词，如 search('夜景 地标')"}
    hits = []
    # 命中阈值：至少 1/3 的查询词出现在条目里，避免"匹配到一两个字就算命中"的噪音。
    # 中文 bigram 有重叠（夜景地标→夜景/景地/地标），实际共现率会更高，1/3 足够宽松。
    min_matched = max(1, (len(toks) + 2) // 3)
    for e in cat["entries"]:
        if kind and e.get("kind") != kind:
            continue
        text = e.get("search_text", "")
        tag_text = " ".join(e.get("tags", []))
        score = 0
        matched = 0
        for t in toks:
            if t in text:
                score += 2
                matched += 1
            if t in tag_text:
                score += 2
        if matched >= min_matched:
            hits.append((score, e))
    hits.sort(key=lambda x: (-x[0], x[1].get("id", "")))
    top = []
    for score, e in hits[:limit]:
        summary = {
            "kind": e["kind"], "id": e.get("id"), "match_score": score,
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
