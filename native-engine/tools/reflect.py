"""运行时反射：从 Rust 结构体源码抽取字段 schema，避免 Python 表与引擎结构漂移。

UE 的反射（UProperty）在运行时由宏注册；这里用编译期源码抽取 + 运行时值读取
达成同样的目的——AI 问"这个实体有什么字段、什么类型、现在什么值"能拿到真答案。

设计原则：
  1. schema 来自 Rust 源码（单一真相源），不手工维护第二份字段列表
  2. 反射读的是**当前场景实际值**，不是默认值——这是"运行时"反射与静态文档的区别
  3. 类型推导保守：Rust 类型 → 粗略 kind（vec3/float/int/bool/string/object），
     复杂类型标 object 且给出 Rust 原类型，AI 不会误以为是标量

用法：
    schema()                     -> 所有可反射结构的字段表
    reflect_entity(entity_dict)  -> 单个实体的运行时字段 + 类型 + 当前值
    reflect_scene(scene_dict)    -> 整个场景的结构镜子（AI 自查入口）
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
RUST_SCENE = ROOT / "crates" / "engine-scene" / "src" / "lib.rs"

# Rust 类型 → AI 友好的 kind
_TYPE_MAP = {
    "f32": "float", "f64": "float", "i32": "int", "u32": "int", "u64": "int",
    "usize": "int", "bool": "bool", "String": "string",
}


def _kind(rust_type: str) -> str:
    t = rust_type.strip()
    if t in _TYPE_MAP:
        return _TYPE_MAP[t]
    if t.startswith("Option<"):
        inner = t[7:-1].strip()
        return _kind(inner)
    if t.startswith("["):
        # [f32; 3] → vec3, [f32; 4] → vec4, 其它 → array
        m = re.match(r"\[\s*(\w+)\s*;\s*(\d+)\s*\]", t)
        if m:
            n = int(m.group(2))
            if m.group(1) == "f32" and n in (2, 3, 4):
                return f"vec{n}"
            return "array"
    if t.startswith("Vec<"):
        return "array"
    return "object"


def _parse_struct(name: str, src: str) -> dict[str, dict[str, str]]:
    """从 Rust 源码抽一个 pub struct 的字段：名字 → {rust_type, kind}。"""
    m = re.search(rf"pub struct {name}\s*\{{(.*?)\n\}}", src, re.S)
    if not m:
        return {}
    fields: dict[str, dict[str, str]] = {}
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line.startswith("pub "):
            continue
        fm = re.match(r"pub\s+(\w+)\s*:\s*([^,]+),", line)
        if not fm:
            continue
        fname, ftype = fm.group(1), fm.group(2).strip()
        # 去掉行尾注释（如 "// plane 半边长"）
        ftype = re.sub(r"\s*//.*$", "", ftype).strip()
        fields[fname] = {"rust_type": ftype, "kind": _kind(ftype)}
    return fields


def schema() -> dict[str, Any]:
    """所有可反射结构的字段表（从 Rust 源码抽取，单一真相源）。"""
    src = RUST_SCENE.read_text(encoding="utf-8")
    structs = ("Entity", "ParticleEmitter", "PointLight", "Decal", "Scene")
    out: dict[str, Any] = {}
    for name in structs:
        fields = _parse_struct(name, src)
        if fields:
            out[name] = {"field_count": len(fields), "fields": fields}
    return out


def reflect_entity(entity: dict[str, Any]) -> dict[str, Any]:
    """反射单个实体的运行时字段：类型 + 当前值。"""
    ent_schema = schema().get("Entity", {}).get("fields", {})
    result: dict[str, Any] = {}
    for fname, meta in ent_schema.items():
        if fname in entity:
            result[fname] = {
                "kind": meta["kind"],
                "rust_type": meta["rust_type"],
                "value": entity[fname],
            }
    # 实体上的自定义组件（组件系统挂载的）——不在 Rust struct schema 里，
    # 但属于运行时反射的一部分：AI 能看到挂了什么
    if "components" in entity:
        result["components"] = {
            "kind": "array",
            "rust_type": "Vec<Component>",
            "value": entity["components"],
            "note": "组件在 Scene::from_value 时展开为场景级 particles/lights，渲染真生效",
        }
    unknown = sorted(set(entity) - set(result))
    return {
        "ok": True,
        "field_count": len(result),
        "fields": result,
        "unknown_fields": unknown,  # scene JSON 里有但 Rust 结构不认的 → 死元数据警告
    }


def reflect_scene(scene: dict[str, Any]) -> dict[str, Any]:
    """场景镜子：返回当前场景的实际结构，AI 自查用。"""
    entities = scene.get("entities", [])
    out: dict[str, Any] = {
        "ok": True,
        "entity_count": len(entities),
        "particle_count": len(scene.get("particles", [])),
        "light_count": len(scene.get("lights", [])),
        "decal_count": len(scene.get("decals", [])),
        "entities": [],
    }
    for e in entities:
        r = reflect_entity(e)
        out["entities"].append({
            "id": e.get("id", "?"),
            "shape": e.get("shape", "?"),
            "field_count": r["field_count"],
            "fields": r["fields"],
            "unknown_fields": r["unknown_fields"],
        })
    # 死锁检测：任何实体有未知字段都要报出来，避免 scene.subject 那类假功能
    dead = [{"id": x["id"], "fields": x["unknown_fields"]}
            for x in out["entities"] if x["unknown_fields"]]
    out["dead_metadata_warning"] = dead if dead else None
    return out
