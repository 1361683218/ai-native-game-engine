#!/usr/bin/env python3
"""读取 glTF/GLB 的几何自描述信息，让 AI 自己决定怎么摆模型。

引擎场景用"世界单位"，而网上资产单位千差万别（Corset 高 0.058、铁塔高 330）。
以前每个新模型都要人肉量尺寸再写进 MODEL_SCALES——这是 AI 能力缺口：
它看不到资产有多大，只能靠人喂常量。这里直接从 accessor 的 min/max 算出
包围盒、三角形数、材质与贴图清单，AI 拿到就能自己算 scale。

用法: python3 tools/asset_info.py <path.gltf|path.glb> [--target-height 2.0]
"""
from __future__ import annotations

import argparse
import json
import struct
from pathlib import Path
from typing import Any

MIME_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


def load_doc(path: Path) -> tuple[dict, bytes]:
    raw = path.read_bytes()
    if raw[:4] == b"glTF":
        if len(raw) < 20:
            raise ValueError("GLB 文件过短")
        version, declared = struct.unpack_from("<II", raw, 4)
        if version != 2:
            raise ValueError(f"只支持 glTF 2.0，实际 {version}")
        if declared != len(raw):
            raise ValueError(f"GLB 长度不符：声明 {declared}，实际 {len(raw)}")
        off, doc, binary = 12, None, b""
        while off + 8 <= len(raw):
            size, ctype = struct.unpack_from("<I4s", raw, off)
            payload = raw[off + 8:off + 8 + size]
            if len(payload) != size:
                raise ValueError("GLB chunk 截断")
            if ctype == b"JSON":
                doc = json.loads(payload.decode("utf-8"))
            elif ctype == b"BIN\x00":
                binary = payload
            off += 8 + size
        if doc is None:
            raise ValueError("GLB 缺少 JSON chunk")
        return doc, binary
    return json.loads(raw.decode("utf-8")), b""


def describe(path: Path, target_height: float | None = None) -> dict[str, Any]:
    doc, binary = load_doc(path)
    accessors = doc.get("accessors", [])
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    tris = 0
    meshes = 0
    for mesh in doc.get("meshes", []):
        meshes += 1
        for prim in mesh.get("primitives", []):
            p = prim.get("attributes", {}).get("POSITION")
            if p is not None and p < len(accessors):
                a = accessors[p]
                if "min" in a and "max" in a:
                    for i in range(3):
                        lo[i] = min(lo[i], a["min"][i])
                        hi[i] = max(hi[i], a["max"][i])
            if "indices" in prim and prim["indices"] < len(accessors):
                tris += accessors[prim["indices"]]["count"] // 3
    if lo[0] == float("inf"):
        lo, hi = [0.0] * 3, [0.0] * 3

    size = [round(hi[i] - lo[i], 4) for i in range(3)]
    images = doc.get("images", [])
    result: dict[str, Any] = {
        "format": "glb" if path.suffix.lower() == ".glb" else "gltf",
        "name": path.stem,
        "bbox_min": [round(v, 4) for v in lo],
        "bbox_max": [round(v, 4) for v in hi],
        "size_xyz": size,
        "height": size[1],
        "meshes": meshes,
        "primitives": sum(len(m.get("primitives", [])) for m in doc.get("meshes", [])),
        "triangles": tris,
        "materials": len(doc.get("materials", [])),
        "textures": len(doc.get("textures", [])),
        "embedded_images": sum(1 for im in images if "bufferView" in im),
        "external_images": sum(1 for im in images if "uri" in im),
        "extensions": doc.get("extensionsUsed", []),
    }
    if target_height and size[1] > 1e-6:
        result["suggested_scale"] = round(target_height / size[1], 6)
        result["target_height"] = target_height
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path", type=Path)
    ap.add_argument("--target-height", type=float, default=None)
    args = ap.parse_args()
    print(json.dumps(describe(args.path, args.target_height), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
