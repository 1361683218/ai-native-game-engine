#!/usr/bin/env python3
"""模型体检：AI 不建模，但要能验收模型——判断它跟本引擎兼不兼容、哪里会出问题。

面向 Tripo / Meshy / 混元 这类 AI 生成模型的典型坑：
  - 坐标轴：Blender/glTF 是 Y-up，Unreal 是 Z-up；模型"躺倒"多半是轴错
  - 尺度：AI 导出单位不明，可能 5000 单位高或 0.05 单位高
  - 原点：不在底部 → 悬浮/入地
  - 几何：非流形边、退化三角面、法线翻转（本引擎 GBuffer 背面剔除 → 直接看不见）
  - 材质：UV 缺失、贴图引用断裂、用了引擎不支持的扩展（Draco/KTX2）
  - 预算：三角形数 / primitive 数超过引擎 slot 上限

体检分两部分：
  static  —— 纯 Python 读 glTF JSON + buffer，不依赖渲染器，快
  runtime —— 交给 mcp_server 的 inspect_model 工具真正 load + render 验证

用法: python3 tools/model_doctor.py <model.gltf|model.glb> [--target-height 2.0]
"""
from __future__ import annotations

import argparse
import json
import math
import struct
from collections import Counter
from pathlib import Path
from typing import Any

from asset_info import describe, load_doc

# 引擎真实能力边界（与 src/gltf.rs / renderer.rs 对齐，不要臆测）
ENGINE_CAPS = {
    "up_axis": "Y",              # glTF 规范 + 本引擎相机/光照均按 Y-up
    "cull_mode": "Back",         # GBuffer / Shadow pipeline 都是 Back 剔除
    "max_primitives": 240,       # uniform slot 512 字节 stride，每 primitive 占实体+阴影 2 slot
    "triangle_budget": 500_000,  # 单模型实时渲染的实用上限（再多会拖垮离屏逐帧视频）
    "supported_extensions": [],  # 解析器不处理任何 KHR_* 扩展
    "unsupported_extensions": {
        "KHR_draco_mesh_compression": "几何被 Draco 压缩，本引擎解析器读不了",
        "EXT_meshopt_compression": "buffer 被 meshopt 压缩，本引擎解析器读不了",
        "KHR_texture_basisu": "贴图是 KTX2/Basis，本引擎 image crate 解不了",
        "KHR_materials_pbrSpecularGlossiness": "高光-光泽度材质，本引擎只吃 metallic-roughness",
    },
    "normal_fallback": True,     # 无 NORMAL 时解析器按面法线自动算
    "uv_fallback": False,        # 无 TEXCOORD_0 时 UV 全 0 → 贴图采样一点
}


def _read_accessor(acc: dict, views: list[dict], buffers: list[bytes]) -> bytes:
    """读出 accessor 指向的原始字节（只处理 bufferView，稀疏/压缩交给体检报告）"""
    bv = views[acc["bufferView"]]
    data = buffers[bv.get("buffer", 0)]
    start = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    comp = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}.get(acc["type"], 1)
    size = {"5120": 1, "5121": 1, "5122": 2, "5123": 2, "5125": 4, "5126": 4}.get(str(acc.get("componentType")), 4)
    stride = bv.get("byteStride", comp * size)
    n = acc["count"]
    if stride == comp * size:
        return data[start:start + n * stride]
    return b"".join(data[start + i * stride: start + i * stride + comp * size] for i in range(n))


def _floats(raw: bytes) -> list[float]:
    return list(struct.unpack(f"<{len(raw) // 4}f", raw[: len(raw) // 4 * 4]))


def _indices(acc: dict, views: list[dict], buffers: list[bytes]) -> list[int]:
    raw = _read_accessor(acc, views, buffers)
    ct = acc.get("componentType")
    if ct == 5123:
        return list(struct.unpack(f"<{len(raw) // 2}H", raw[: len(raw) // 2 * 2]))
    if ct == 5125:
        return list(struct.unpack(f"<{len(raw) // 4}I", raw[: len(raw) // 4 * 4]))
    if ct == 5121:
        return list(raw)
    return []


def examine(path: Path, target_height: float | None = None) -> dict[str, Any]:
    """体检主入口：返回 findings（问题）+ verdict（结论）+ fixes（可执行修复）。"""
    doc, binary = load_doc(path)
    info = describe(path, target_height)
    accessors = doc.get("accessors", [])
    views = doc.get("bufferViews", [])
    # .gltf 的外部 bin 也要读进来才能查几何
    buffers = [binary] if binary else []
    if not buffers:
        for b in doc.get("buffers", []):
            uri = b.get("uri", "")
            if uri.startswith("data:application/octet-stream;base64,"):
                import base64
                buffers.append(base64.b64decode(uri.split(",", 1)[1]))
            elif (path.parent / uri).exists():
                buffers.append((path.parent / uri).read_bytes())
            else:
                buffers.append(b"")

    findings: list[dict[str, Any]] = []

    def add(level: str, code: str, msg: str, fix: str | None = None) -> None:
        findings.append({"level": level, "code": code, "message": msg, "fix": fix})

    # ---- 1. 扩展兼容性（引擎实测前就能判死刑）----
    used = set(doc.get("extensionsUsed", [])) | set(doc.get("extensionsRequired", []))
    required = set(doc.get("extensionsRequired", []))
    for ext in sorted(used):
        if ext in ENGINE_CAPS["unsupported_extensions"]:
            add("error" if ext in required else "warning", "unsupported_extension",
                f"{ext}: {ENGINE_CAPS['unsupported_extensions'][ext]}",
                "导出时选 glTF 2.0 标准 PBR + 未压缩 buffer/贴图")

    # ---- 2. 轴向：AI 模型最常见的"躺倒"----
    size = info["size_xyz"]
    w, h, d = size
    if h > 1e-6 and w > 1e-6 and d > 1e-6:
        # 竖直物体（人或建筑）应 Y 最高；若某一水平轴远大于 Y，怀疑 Z-up 躺倒
        horiz = max(w, d)
        if horiz > h * 3.0:
            add("warning", "possible_z_up",
                f"水平跨度 {horiz:.3g} 是高度 {h:.3g} 的 {horiz / h:.1f} 倍——可能 Z-up 躺倒或本来就是扁平物体",
                "先 render 看图；若确实躺倒，实体 rotation=[-90,0,0] 转回 Y-up")
        elif h > horiz * 8.0:
            add("info", "tall_object", f"细高物体（高/宽≈{h / horiz:.1f}），适合做塔/柱/角色")

    # ---- 3. 尺度 ----
    if h < 0.01:
        add("warning", "too_small", f"模型高度仅 {h:.4g} 单位，放进场景几乎看不见",
            f"scale 至少 ×{0.5 / h:.0f}（或用 asset_info(target_height) 自动算）")
    elif h > 500:
        add("warning", "too_large", f"模型高度 {h:.0f} 单位，会撑爆默认相机/雾/阴影范围",
            f"scale 约 ×{2.0 / h:.5f}（或用 asset_info(target_height) 自动算）")

    # ---- 4. 原点：底部是否贴 y=0、水平是否居中 ----
    bmin = info["bbox_min"]
    bmax = info["bbox_max"]
    if abs(bmin[1]) > max(h * 0.05, 1e-4):
        add("warning", "off_ground",
            f"包围盒底部 y={bmin[1]:.4g} 不在地面，直接摆入会悬浮/入地",
            f"实体 position.y 设为 {-bmin[1]:.4g}（未缩放时）")
    cx = (bmin[0] + bmax[0]) / 2
    cz = (bmin[2] + bmax[2]) / 2
    if max(abs(cx), abs(cz)) > max(w, d) * 0.1:
        add("info", "off_center", f"水平中心偏移 ({cx:.3g}, {cz:.3g})，绕自身旋转时会画圈",
            "若需要旋转动画，先用建模工具把轴心归中")

    # ---- 5. UV / 法线 ----
    prims = [p for m in doc.get("meshes", []) for p in m.get("primitives", [])]
    no_uv = sum(1 for p in prims if "TEXCOORD_0" not in p.get("attributes", {}))
    if no_uv:
        add("error" if no_uv == len(prims) else "warning", "missing_uv",
            f"{no_uv}/{len(prims)} 个 primitive 无 TEXCOORD_0",
            "本引擎无 UV 时采样点 (0,0)，贴图会退化成单色——需在建模工具里展开 UV")
    no_nrm = sum(1 for p in prims if "NORMAL" not in p.get("attributes", {}))
    if no_nrm:
        add("info", "computed_normals", f"{no_nrm}/{len(prims)} 个 primitive 无 NORMAL",
            "引擎会按面法线自动计算，平滑表面可能显棱")

    # ---- 6. 几何质量：退化面 / 非流形边 / 索引越界 ----
    degenerate = 0
    total_tris = 0
    nonmanifold = 0
    boundary_edges = 0
    for p in prims:
        if p.get("mode", 4) != 4:
            add("error", "unsupported_primitive_mode",
                f"primitive mode={p.get('mode')}（非 TRIANGLES），引擎只能画三角形",
                "导出时勾选三角化")
        pos_i = p.get("attributes", {}).get("POSITION")
        if pos_i is None or pos_i >= len(accessors):
            continue
        pos = _floats(_read_accessor(accessors[pos_i], views, buffers))
        idx_i = p.get("indices")
        idx = _indices(accessors[idx_i], views, buffers) if idx_i is not None and idx_i < len(accessors) else list(range(len(pos) // 3))
        # 关键：按"量化后的空间位置"统计边，不能按顶点索引——
        # UV seam / 硬边会让同一位置拆成多个索引，按索引统计会把所有 UV 缝误报成洞。
        def vkey(i: int) -> tuple[int, int, int]:
            x, y, z = pos[i * 3:i * 3 + 3]
            return (round(x * 1e5), round(y * 1e5), round(z * 1e5))

        edge_count: Counter[tuple[tuple[int, int, int], tuple[int, int, int]]] = Counter()
        for t in range(0, len(idx) - 2, 3):
            a, b, c = idx[t], idx[t + 1], idx[t + 2]
            if max(a, b, c) >= len(pos) // 3:
                add("error", "index_out_of_range", f"索引 {max(a, b, c)} 超出顶点数 {len(pos) // 3}")
                break
            total_tris += 1
            pa = pos[a * 3:a * 3 + 3]
            pb = pos[b * 3:b * 3 + 3]
            pc = pos[c * 3:c * 3 + 3]
            if len(pa) < 3 or len(pb) < 3 or len(pc) < 3:
                continue
            u = [pb[i] - pa[i] for i in range(3)]
            v = [pc[i] - pa[i] for i in range(3)]
            cross = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
            area = math.sqrt(sum(x * x for x in cross)) * 0.5
            if area < 1e-10:
                degenerate += 1
            ka, kb, kc = vkey(a), vkey(b), vkey(c)
            for e in ((ka, kb), (kb, kc), (kc, ka)):
                if e[0] != e[1]:  # 退化点不参与拓扑统计
                    edge_count[tuple(sorted(e))] += 1
        boundary_edges += sum(1 for n in edge_count.values() if n == 1)
        nonmanifold += sum(1 for n in edge_count.values() if n > 2)
    if degenerate and total_tris:
        ratio = degenerate / total_tris
        # 少量退化面在渲染里几乎看不出；超过 1% 才会产生可见阴影伪影
        add("warning" if ratio > 0.01 else "info", "degenerate_triangles",
            f"{degenerate}/{total_tris} 个零面积三角面（{ratio:.1%}）",
            "超过 1% 会在建模工具里 Merge by Distance / 删除退化面")
    if boundary_edges:
        # 开放边不影响引擎渲染（背面剔除 + 光栅化不管拓扑水密性），只在需要碰撞/3D 打印时才修
        add("info", "open_edges", f"{boundary_edges} 条开放边（几何未水密）",
            "不影响本引擎渲染；做碰撞体/3D 打印才需要焊接")
    if nonmanifold:
        add("info", "nonmanifold_edges", f"{nonmanifold} 条非流形边（>2 面共享）",
            "不影响渲染；重拓扑时才处理")

    # ---- 7. 引擎预算 ----
    if info["primitives"] > ENGINE_CAPS["max_primitives"]:
        add("error", "too_many_primitives",
            f"{info['primitives']} 个 primitive 超过引擎 {ENGINE_CAPS['max_primitives']} slot 上限",
            "合并材质/primitive 后重新导出")
    if total_tris > ENGINE_CAPS["triangle_budget"]:
        add("warning", "heavy_mesh", f"{total_tris} 三角形超出实时预算 {ENGINE_CAPS['triangle_budget']}",
            "减面或做 LOD；离屏视频逐帧渲染对面数尤其敏感")

    # ---- 8. 贴图引用完整性 ----
    for i, im in enumerate(doc.get("images", [])):
        if "uri" in im:
            uri = im["uri"]
            if uri.startswith("data:"):
                continue
            if not (path.parent / uri).exists():
                add("error", "missing_texture", f"image[{i}] 引用 {uri} 不存在",
                    "重新导出时勾选内嵌贴图，或把贴图放到同目录")
        elif "bufferView" not in im:
            add("error", "broken_image", f"image[{i}] 既无 uri 也无 bufferView")
    material_with_tex = sum(1 for m in doc.get("materials", [])
                            if m.get("pbrMetallicRoughness", {}).get("baseColorTexture"))
    if doc.get("images") and material_with_tex == 0:
        add("info", "unreferenced_textures", f"{len(doc['images'])} 张贴图但无材质引用——模型可能显示纯色")

    # ---- 结论 ----
    errors = [f for f in findings if f["level"] == "error"]
    warns = [f for f in findings if f["level"] == "warning"]
    if errors:
        verdict = "incompatible"
        summary = f"发现 {len(errors)} 个阻断点、{len(warns)} 个警告——引擎很可能无法正确渲染"
    elif warns:
        verdict = "needs_fixes"
        summary = f"可加载，但有 {len(warns)} 个问题需要先修/调参"
    else:
        verdict = "compatible"
        summary = "结构健康，与引擎能力匹配"

    fixes: dict[str, Any] = {}
    # 默认把主体归一到 2 世界单位（不依赖调用方传 target_height）
    if h > 1e-6:
        fixes["scale"] = [round(2.0 / h, 6)] * 3
        fixes["target_height"] = 2.0
    if abs(bmin[1]) > max(h * 0.05, 1e-4):
        # 引擎 T*R*S：先缩放再平移，position.y 要抵消缩放后的底部
        fixes["position_y"] = round(-bmin[1] * fixes["scale"][0], 6)
    if horiz > h * 3.0 and h > 1e-6:
        fixes["rotation_if_lying_down"] = [-90.0, 0.0, 0.0]

    return {
        "ok": True,
        "path": str(path),
        "verdict": verdict,
        "summary": summary,
        "findings": findings,
        "counts": {"errors": len(errors), "warnings": len(warns),
                   "info": sum(1 for f in findings if f["level"] == "info")},
        "geometry": {k: info[k] for k in ("bbox_min", "bbox_max", "size_xyz", "triangles",
                                          "primitives", "materials", "textures")},
        "suggested_fixes": fixes,
        "engine_caps": ENGINE_CAPS,
        "next": "inspect_model 工具会进一步真正 load + render 验证；修完用 asset_info/frame_subject 摆入场景",
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path", type=Path)
    ap.add_argument("--target-height", type=float, default=None)
    args = ap.parse_args()
    print(json.dumps(examine(args.path, args.target_height), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
