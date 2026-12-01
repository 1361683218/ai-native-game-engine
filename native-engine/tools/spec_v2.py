#!/usr/bin/env python3
"""SceneSpec v2 —— 多维声明式表达。

v1 只能表达"一个场景的一个意图"。v2 加五类结构承载四个维度：

  变体与继承  variants + extends    —— 子变体只写差异，深合并继承父级
  时间与分镜  timeline[]            —— 一条片子的镜头序列，引用变体
  场景图约束  graph.entities/relations/constraints —— 实体关系与镜头约束
  推理元数据  meta                  —— 目标/理由/置信度/来源/未知项（不参与渲染）
  基线        base                  —— 所有变体的共同底子（v1 形状的 spec）

设计原则（和项目一贯一致）：
  1. 复用 v1：v2 只展开维度，每个具体变体交给 v1 compile_spec 编译
  2. 确定性优先：能确定性翻译的约束才自动应用，其余标 unresolved，不瞎猜
  3. 保持 JSON 语法 + .agix 后缀——换 YAML 解决不了继承/关系，别折腾格式
  4. 向后兼容：没写 version=2 且没有 v2 结构的 spec 仍走 v1

输出包含每个变体的编译结果 + 分镜计划 + graph 校验 + meta 原样透传。
"""
from __future__ import annotations

import copy
from typing import Any

from scene_spec import compile_spec, load_vocab


def is_v2(spec: dict[str, Any]) -> bool:
    """判定是否 v2：显式 version=2，或含任一 v2 专属结构。"""
    if not isinstance(spec, dict):
        return False
    if spec.get("version") == 2:
        return True
    return any(k in spec for k in ("base", "variants", "timeline", "graph", "meta"))


def deep_merge(base: Any, override: Any) -> Any:
    """深合并：dict 递归合并，list/scalar 直接覆盖。不修改输入。"""
    if isinstance(base, dict) and isinstance(override, dict):
        out = copy.deepcopy(base)
        for k, v in override.items():
            if k == "extends":
                continue  # extends 是控制字段，不进结果
            out[k] = deep_merge(out.get(k), v)
        return out
    return copy.deepcopy(override)


def resolve_variant(name: str, variants: dict[str, Any],
                    base: dict[str, Any]) -> dict[str, Any]:
    """解析单个变体（含 extends 链），检测循环与未定义引用。"""
    seen: list[str] = []

    def walk(n: str) -> dict[str, Any]:
        if n in seen:
            cycle = " -> ".join(seen + [n])
            raise ValueError(f"变体继承循环: {cycle}")
        seen.append(n)
        if n == "base":
            result = copy.deepcopy(base)
        elif n in variants:
            node = variants[n]
            if not isinstance(node, dict):
                raise ValueError(f"变体 {n} 必须是对象")
            parent = node.get("extends", "base")
            merged = deep_merge(walk(str(parent)), node)
            merged.pop("extends", None)
            result = merged
        else:
            raise ValueError(f"变体 '{n}' 未定义；可选 base / {list(variants)}")
        seen.pop()
        return result

    out = walk(name)
    out.setdefault("name", name)
    return out


def _entity_center(e: dict[str, Any]) -> list[float] | None:
    """实体中心点（v1 spec 加上 graph 实体后）。只有明确 position 才算。"""
    p = e.get("position")
    if isinstance(p, list) and len(p) == 3:
        return [float(p[0]), float(p[1]), float(p[2])]
    return None


def apply_graph(scene: dict[str, Any], graph: dict[str, Any],
                vocab: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, str]], list[dict[str, str]]]:
    """把 graph 的实体/关系/约束应用到已编译场景。

    确定性才自动做；做不到的一律进 unresolved 并说明原因——不让 AI 以为生效了。
    返回 (scene, applied, unresolved)。
    """
    scene = copy.deepcopy(scene)
    applied: list[dict[str, str]] = []
    unresolved: list[dict[str, str]] = []
    ents = scene.setdefault("entities", [])

    # ref 别名：graph 里的逻辑名（如 tower）→ 场景中真实实体 id（如 subject）
    aliases: dict[str, str] = {}
    for ge in graph.get("entities", []) or []:
        if isinstance(ge, dict) and ge.get("ref"):
            aliases[str(ge.get("id"))] = str(ge["ref"])

    # 1) 额外实体：有 shape 且不是 ref 的，加进场景（ref 表示引用已有实体）
    for ge in graph.get("entities", []) or []:
        if not isinstance(ge, dict):
            continue
        if ge.get("ref") or ge.get("role") == "subject":
            continue  # 指向已编译的主体
        shape = ge.get("shape")
        if not shape:
            unresolved.append({"item": str(ge.get("id", "?")), "reason": "无 shape 也无 ref，无法落地"})
            continue
        eid = str(ge.get("id", "graph_entity"))
        if any(x.get("id") == eid for x in ents):
            continue
        ent = copy.deepcopy(ge)
        ent.pop("role", None)
        ent.setdefault("id", eid)
        ents.append(ent)
        applied.append({"item": eid, "action": "added_entity", "detail": f"shape={shape}"})

    # 2) 关系：只做确定性校验（supports：b 不能明显悬空于 a 之上）
    by_id = {e.get("id"): e for e in ents}
    for logical, real in aliases.items():
        if real in by_id:
            by_id[logical] = by_id[real]  # 逻辑名也能查到同一个实体
    for rel in graph.get("relations", []) or []:
        if not isinstance(rel, dict):
            continue
        typ = str(rel.get("type", ""))
        a, b = by_id.get(rel.get("a")), by_id.get(rel.get("b"))
        if not a or not b:
            unresolved.append({"item": typ, "reason": f"引用了未定义实体 {rel.get('a')}/{rel.get('b')}"})
            continue
        if typ == "supports":
            ca, cb = _entity_center(a), _entity_center(b)
            if ca and cb and cb[1] > ca[1] + 5:
                unresolved.append({"item": f"supports({rel.get('a')},{rel.get('b')})",
                                   "reason": f"被支撑实体 y={cb[1]:.1f} 高于支撑面 y={ca[1]:.1f} 超过 5，可能悬空"})
            else:
                applied.append({"item": f"supports({rel.get('a')},{rel.get('b')})",
                                "action": "validated", "detail": "位置关系合理"})
        else:
            unresolved.append({"item": typ, "reason": "关系类型暂不能确定性翻译，仅作语义记录"})

    # 3) 约束：look_at 能确定性设置 target_y（相机看向目标的中心高度）
    for con in graph.get("constraints", []) or []:
        if not isinstance(con, dict):
            continue
        typ = str(con.get("type", ""))
        target = by_id.get(con.get("target"))
        if typ == "look_at" and target:
            c = _entity_center(target)
            if c:
                scene.setdefault("camera", {})["target_y"] = c[1]
                for kf in scene["camera"].get("path", []):
                    kf["target_y"] = c[1]
                applied.append({"item": "look_at", "action": "set camera.target_y",
                                "detail": f"= {c[1]:.2f} ({con.get('target')})"})
            else:
                unresolved.append({"item": "look_at", "reason": "目标无 position，无法确定 target_y"})
        elif typ == "keep_in_frame":
            # frame_subject 已保证主体入画——记录为已满足，不改参数
            applied.append({"item": "keep_in_frame", "action": "already_satisfied",
                            "detail": "v1 编译已按 bbox 取景"})
        else:
            unresolved.append({"item": typ, "reason": "约束类型暂不能确定性翻译，仅作语义记录"})
    return scene, applied, unresolved


def compile_v2(spec: dict[str, Any], vocab: dict[str, Any] | None = None) -> dict[str, Any]:
    """展开多维 spec → 每个变体的编译结果 + 分镜计划 + graph + meta。"""
    vocab = vocab or load_vocab()
    name = spec.get("name", "untitled")
    base = copy.deepcopy(spec.get("base") or {})
    base.setdefault("name", name)
    variants = spec.get("variants") or {}
    if not isinstance(variants, dict):
        raise ValueError("variants 必须是对象（变体名 → spec）")
    graph = spec.get("graph") or {}
    meta = spec.get("meta") or {}
    timeline = spec.get("timeline") or []

    # 没给 variants 时，把 base 当作唯一变体
    variant_names = list(variants) or ["base"]
    include_scenes = bool(spec.get("include_scenes", False))
    compiled: dict[str, Any] = {}
    for vname in variant_names:
        resolved = resolve_variant(vname, variants, base)
        # graph 的实体要影响 scene_doctor 体检，所以先编译 v1，再套 graph 后复检
        c = compile_spec(resolved, vocab)
        if graph:
            scene2, applied, unresolved = apply_graph(c["scene"], graph, vocab)
            c["scene"] = scene2
            c["graph"] = {"applied": applied, "unresolved": unresolved}
            c["scene_json_chars"] = len(__import__("json").dumps(scene2, ensure_ascii=False))
        entry: dict[str, Any] = {
            "resolved": c["resolved"], "qa": c["qa"], "estimate": c["estimate"],
            "plan": c["plan"], "warnings": c.get("warnings", []),
            "scene_json_chars": c["scene_json_chars"],
            **({"graph": c["graph"]} if "graph" in c else {}),
        }
        # 默认不回传完整 scene：变体多了会把 AI 上下文撑爆；需要时显式开
        if include_scenes:
            entry["scene"] = c["scene"]
        else:
            entry["_scene"] = c["scene"]  # 内部保留，仅 execute 用；返回前剥离
        compiled[vname] = entry

    # 分镜计划：校验引用 + 汇总时长/帧数
    shots: list[dict[str, Any]] = []
    total_frames = 0
    for i, shot in enumerate(timeline):
        if not isinstance(shot, dict):
            raise ValueError(f"timeline[{i}] 必须是对象")
        v = str(shot.get("variant", "base"))
        if v not in compiled:
            raise ValueError(f"timeline[{i}] 引用了未定义变体 '{v}'；可选 {list(compiled)}")
        dur = float(shot.get("duration", 3.0))
        fps = int(compiled[v]["estimate"]["fps"] or 24)
        frames = int(shot.get("frames", round(dur * fps)))
        total_frames += frames
        shots.append({"index": i, "variant": v, "duration_s": round(dur, 2),
                      "frames": frames, "transition": shot.get("transition", "cut")})

    # meta 完整性提示（不参与渲染，只帮 AI 审计自己的决策）
    meta_warnings: list[str] = []
    for k in ("goal", "source", "confidence"):
        if k not in meta:
            meta_warnings.append(f"meta 缺 {k}：这套意图的来龙去脉不可追溯")
    conf = meta.get("confidence")
    if isinstance(conf, (int, float)) and 0 <= conf < 0.6:
        meta_warnings.append(f"置信度只有 {conf}，建议先 outpaint 约束再出片")

    plan = [
        f"v2 展开 {len(compiled)} 个变体: {', '.join(compiled)}",
        f"分镜 {len(shots)} 段 / 共 {total_frames} 帧",
        f"graph: entities={len((graph.get('entities') or []))} constraints={len((graph.get('constraints') or []))}",
        f"meta: goal={str(meta.get('goal', '未声明'))[:40]}",
    ]
    return {
        "ok": True, "version": 2, "name": name,
        "variants": compiled, "timeline": shots,
        "meta": copy.deepcopy(meta), "meta_warnings": meta_warnings,
        "totals": {"variants": len(compiled), "shots": len(shots),
                   "frames": total_frames, "triangles": sum(
                       v["estimate"]["triangles"] for v in compiled.values())},
        "plan": plan,
        "next": ("确认变体/分镜后 compile_scene(spec, execute=true) 出片；"
                 "execute 会用第一个变体渲染（多分镜合成待后续）"),
    }


if __name__ == "__main__":
    import json
    from pathlib import Path
    import sys
    s = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")) if len(sys.argv) > 1 else {
        "version": 2, "name": "demo", "base": {"subject": "eiffel-tower"},
        "variants": {"hero": {"extends": "base", "intent": {"mood": "夜景", "shot": "主角"}}},
    }
    out = compile_v2(s)
    print(json.dumps({k: v for k, v in out.items() if k != "variants"},
                     ensure_ascii=False, indent=2))
