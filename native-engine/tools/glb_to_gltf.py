#!/usr/bin/env python3
"""把二进制 glTF (.glb) 拆成引擎可直读的 .gltf + .bin + 独立贴图。

native-engine 的 gltf.rs 是零依赖手写解析器，只接受 JSON 版 .gltf：
buffer 走 uri 读外部 .bin，贴图走 images[].uri 读文件。GLB 把两者都塞进
BIN chunk，所以这里做一次无损拆包：JSON chunk 原样落盘，BIN chunk 落盘，
images[].bufferView 对应的字节导出成 jpg/png 并改写成 uri。

用法: python3 tools/glb_to_gltf.py <in.glb> <out_dir> [--name scene]
"""
from __future__ import annotations

import argparse
import base64
import json
import struct
from pathlib import Path

MIME_EXT = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/ktx2": "ktx2",
}


def unpack_glb(path: Path) -> tuple[dict, bytes]:
    raw = path.read_bytes()
    if len(raw) < 20 or raw[:4] != b"glTF":
        raise ValueError(f"{path} 不是 GLB（magic={raw[:4]!r}）")
    _magic, version, declared = struct.unpack_from("<4sII", raw, 0)
    if version != 2:
        raise ValueError(f"只支持 glTF 2.0，实际 version={version}")
    if declared != len(raw):
        raise ValueError(f"GLB 长度不符：声明 {declared}，实际 {len(raw)}")

    doc = None
    binary = b""
    off = 12
    while off + 8 <= len(raw):
        size, ctype = struct.unpack_from("<I4s", raw, off)
        payload = raw[off + 8: off + 8 + size]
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


def data_uri_to_file(uri: str, out_dir: Path, index: int) -> str:
    for prefix, mime in (
        ("data:image/jpeg;base64,", "image/jpeg"),
        ("data:image/png;base64,", "image/png"),
        ("data:image/webp;base64,", "image/webp"),
    ):
        if uri.startswith(prefix):
            ext = MIME_EXT[mime]
            name = f"texture-{index}.{ext}"
            (out_dir / name).write_bytes(base64.b64decode(uri[len(prefix):]))
            return name
    raise ValueError(f"不支持的 data URI 贴图 #{index}: {uri[:60]}")


def convert(source: Path, out_dir: Path, name: str) -> dict:
    doc, binary = unpack_glb(source)
    out_dir.mkdir(parents=True, exist_ok=True)

    bin_name = f"{name}.bin"
    (out_dir / bin_name).write_bytes(binary)
    doc["buffers"] = [{"byteLength": len(binary), "uri": bin_name}]

    views = doc.get("bufferViews", [])
    for i, image in enumerate(doc.get("images", [])):
        if "uri" in image and image["uri"].startswith("data:"):
            image["uri"] = data_uri_to_file(image["uri"], out_dir, i)
        elif "bufferView" in image:
            view = views[image["bufferView"]]
            start = view.get("byteOffset", 0)
            blob = binary[start:start + view["byteLength"]]
            mime = image.get("mimeType", "image/png")
            ext = MIME_EXT.get(mime, "png")
            tex_name = f"texture-{i}.{ext}"
            (out_dir / tex_name).write_bytes(blob)
            image["uri"] = tex_name
            image.pop("bufferView", None)
            image.pop("mimeType", None)

    target = out_dir / f"{name}.gltf"
    target.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")

    tris = sum(
        acc["count"] // 3
        for mesh in doc.get("meshes", [])
        for prim in mesh.get("primitives", [])
        if "indices" in prim
        for acc in [doc["accessors"][prim["indices"]]]
    )
    print(f"转换完成: {source} -> {target}")
    print(f"  meshes={len(doc.get('meshes', []))} materials={len(doc.get('materials', []))} "
          f"images={len(doc.get('images', []))} triangles≈{tris} bin={len(binary)}B")
    return {"gltf": str(target), "meshes": len(doc.get("meshes", [])), "triangles": tris}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("out_dir", type=Path)
    parser.add_argument("--name", default="scene")
    args = parser.parse_args()
    convert(args.source, args.out_dir, args.name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
