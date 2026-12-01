#!/usr/bin/env python3
"""AGIX 格式声明层 —— .agix 是不是一个合法格式，由这里说了算。

为什么要有这一层：
  光换后缀不叫格式——JSON 换个后缀谁都能做。真正的格式要能自声明：
  文件自己说"我是 agix 第几版"，工具先验声明再处理，不认识就明确拒绝。

格式声明就是顶层一个字段：

  {"agix": "1", "name": "...", "subject": "...", "intent": {...}}
  {"agix": "2", "name": "...", "base": {...}, "variants": {...}, ...}

  "1" = 单意图（subject + intent）
  "2" = 多维（variants / timeline / graph / meta）

职责：
  validate(spec) —— 校验声明合法性 + 声明与结构是否一致
  ensure(spec)   —— 给裸 spec 注入声明（兼容 AI 直接传对象，不落盘的场景）
  version_of()   —— 读声明版本

落盘层（agix_store）强制校验；编译层（scene_spec.compile_auto）用 ensure 兜底。
不认识的版本、声明与结构冲突，都当场报错并给 next，不瞎兼容。
"""
from __future__ import annotations

from typing import Any

FIELD = "agix"
VERSIONS = ("1", "2")
CURRENT = "2"

# v2 专属结构键——出现任一即说明内容是多维
V2_KEYS = ("base", "variants", "timeline", "graph", "meta")


def _is_v2_shape(spec: dict[str, Any]) -> bool:
    if not isinstance(spec, dict):
        return False
    if spec.get("version") == 2:
        return True
    return any(k in spec for k in V2_KEYS)


def version_of(spec: dict[str, Any]) -> str | None:
    """读格式声明。未声明返回 None（不是推断——推断用 infer_version）。"""
    if not isinstance(spec, dict):
        return None
    v = spec.get(FIELD)
    if v is None:
        return None
    return str(v)


def infer_version(spec: dict[str, Any]) -> str:
    """按结构推断版本——只用于给裸 spec 补声明，不作为权威。"""
    return "2" if _is_v2_shape(spec) else "1"


def validate(spec: dict[str, Any], *, require: bool = True) -> dict[str, Any]:
    """校验格式声明。

    require=True（落盘/读文件）：缺声明 → 错误。
    require=False（编译裸对象）：缺声明 → ok，version 给推断值。

    始终检查：声明值是否在 VERSIONS、声明与结构是否一致。
    返回 {ok, version, error?, next?}。
    """
    if not isinstance(spec, dict):
        return {"ok": False, "error": "agix 格式：内容必须是对象（dict）",
                "next": "给一个带 subject/intent 的声明式意图对象"}

    declared = version_of(spec)
    if declared is None:
        if require:
            return {
                "ok": False, "error": f"agix 格式：缺格式声明 '{FIELD}'",
                "next": f"顶层加 \"{FIELD}\": \"{infer_version(spec)}\""
                        "（1=单意图，2=多维变体/分镜/场景图）",
            }
        return {"ok": True, "version": infer_version(spec), "declared": False}

    if declared not in VERSIONS:
        return {
            "ok": False, "error": f"agix 格式：不认识的版本 '{declared}'",
            "next": f"用 \"{FIELD}\": \"1\" 或 \"2\"；当前支持 {', '.join(VERSIONS)}",
        }

    inferred = infer_version(spec)
    if declared != inferred:
        shape = "多维（variants/timeline/graph/meta/base）" if inferred == "2" else "单意图（subject+intent）"
        return {
            "ok": False,
            "error": f"agix 格式：声明版本 {declared} 与内容不符——内容是{shape}",
            "next": f"把 \"{FIELD}\" 改成 \"{inferred}\"，或删掉 v2 专属结构",
        }

    return {"ok": True, "version": declared, "declared": True}


def ensure(spec: dict[str, Any]) -> dict[str, Any]:
    """给裸 spec 注入格式声明，返回新对象（不修改入参）。

    已有合法声明 → 原样返回（仍校验一致性，冲突会抛 ValueError）。
    没有声明 → 按结构推断并注入，让 AI 直接传对象也能用。
    """
    check = validate(spec, require=False)
    if not check["ok"]:
        raise ValueError(check["error"])
    out = dict(spec)
    out[FIELD] = check["version"]
    return out


if __name__ == "__main__":
    import json
    import sys
    obj = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {
        "agix": "1", "name": "demo", "subject": "eiffel-tower",
        "intent": {"mood": "night"}}
    print(json.dumps({"check": validate(obj), "ensured": ensure(obj)},
                     ensure_ascii=False, indent=2))
