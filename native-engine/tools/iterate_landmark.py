#!/usr/bin/env python3
"""用地标场景演示 AI 迭代闭环：new_scene → patch_scene → render(看图) → scene_state。

所有改动都走 MCP JSON-RPC 工具调用，不直接写场景文件——这样迭代链是可复现的。
用法：python3 tools/iterate_landmark.py <基础场景> <输出图> <最终场景>
"""
from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "tools" / "mcp_server.py"
sys.path.insert(0, str(ROOT / "tools"))
from camera_path import normalize_path  # noqa: E402


def rpc(requests: list[dict]) -> list[dict]:
    payload = "\n".join(json.dumps(r) for r in requests) + "\n"
    proc = subprocess.run(
        [sys.executable, str(SERVER)], input=payload,
        capture_output=True, text=True, cwd=ROOT, timeout=180,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"MCP server 失败: {proc.stderr[-800:]}")
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def result(resp: dict) -> dict:
    if "error" in resp:
        raise RuntimeError(f"RPC error: {resp['error']}")
    return json.loads(resp["result"]["content"][0]["text"])


def call(rid: int, name: str, args: dict | None = None) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "method": "tools/call",
            "params": {"name": name, "arguments": args or {}}}


def main() -> int:
    if len(sys.argv) < 4:
        print("用法: iterate_landmark.py <base_scene> <out_png> <out_scene>", file=sys.stderr)
        return 1
    base = json.loads(Path(sys.argv[1]).read_text())
    out_png = Path(sys.argv[2])
    out_scene = Path(sys.argv[3])

    # v2 的 90 个实体由工具层一次性注入；相机关键帧修正取景（塔顶不再裁切）
    keys = [
        {"t": 0.00, "yaw": -40.0, "distance": 68.0, "height": 6.0, "target_y": 17.0, "fov": 42.0, "easing": "cubic"},
        {"t": 0.35, "yaw": -15.0, "distance": 58.0, "height": 8.0, "target_y": 17.0, "fov": 40.0, "easing": "cubic"},
        {"t": 0.70, "yaw": 10.0, "distance": 48.0, "height": 10.0, "target_y": 17.0, "fov": 38.0, "easing": "cubic"},
        {"t": 1.00, "yaw": 30.0, "distance": 40.0, "height": 12.0, "target_y": 17.0, "fov": 36.0, "easing": "smooth"},
    ]
    patch = {
        "add_entities": base["entities"],
        "camera_path": normalize_path(keys),
        "set": {
            "fog.density": 0.002, "fog.start": 18.0, "fog.height_falloff": 0.01,
            "fog.inscatter": 0.5, "fog.max_distance": 160.0,
            "light.intensity": 6.5, "light.direction": [-0.40, 0.72, 0.50],
            "post.exposure": 1.35, "post.bloom_intensity": 0.9,
            "post.ambient_sky": [0.45, 0.52, 0.65],
            "sky.time_of_day": 16.2, "sky.cloud_cover": 0.24,
        },
    }
    responses = rpc([
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        call(2, "new_scene", {"name": "eiffel-iteration"}),
        call(3, "patch_scene", {"remove_ids": ["ground"]}),  # 工具层拦截了 id 冲突，先显式移除默认地面
        call(4, "patch_scene", patch),
        call(5, "validate"),
        call(6, "render", {"name": "eiffel-iteration", "time": 1.0, "include_image": True}),
        call(7, "scene_state"),
    ])
    patch_r = result(responses[3])
    if not patch_r.get("ok"):
        print(f"patch_scene 失败: {patch_r}", file=sys.stderr)
        return 1
    print(f"工具层迭代：注入 {len(patch_r.get('scene', {}).get('entities', []))} 实体")
    print("validate:", result(responses[4]))

    render_r = result(responses[5])
    for part in responses[5]["result"].get("content", []):
        if part.get("type") == "image":
            out_png.parent.mkdir(parents=True, exist_ok=True)
            out_png.write_bytes(base64.b64decode(part["data"]))
            print(f"保存渲染图: {out_png}")
    print("诊断:", json.dumps(render_r.get("diagnosis", {}), ensure_ascii=False)[:400])

    final = result(responses[6])["scene"]
    out_scene.write_text(json.dumps(final, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"保存场景: {out_scene}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
