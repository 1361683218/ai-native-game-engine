"""Web Engine 冒烟测试：验证 AI 工具层 + 打包 + 场景校验全链路。

运行: python3 tests/smoke.py
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from scene import PRESETS, Scene, validate_scene  # noqa: E402


def rpc(id: int, method: str, params: dict | None = None) -> str:
    obj = {"jsonrpc": "2.0", "id": id, "method": method}
    if params:
        obj["params"] = params
    return json.dumps(obj)


def main() -> None:
    checks = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, ok, detail))

    # 1. 预设表
    check("预设组完整", set(PRESETS) == {"atmosphere", "terrain", "water", "foliage", "postfx", "feel"})

    # 2. 场景构建器
    s = Scene({"title": "测试"})
    s.set("atmosphere", "rain-harbor")
    s.set("foliage", ["wind-grass", "bamboo"])
    s.add_entity("player", x=1, y=2, z=3)
    check("场景设置", s.data["atmosphere"] == "rain-harbor" and s.data["foliage"][1] == "bamboo")
    check("实体添加", s.data["entities"][0]["id"] == "player")

    # 3. 校验
    problems = validate_scene(s.to_dict())
    check("场景校验通过", not problems, str(problems))

    # 错误路径
    bad = s.to_dict()
    bad["foliage"] = ["no-such-plant"]
    check("校验捕获错误植被", any("foliage" in p for p in validate_scene(bad)))

    # 4. MCP 工具层
    calls = "\n".join([
        rpc(1, "initialize"),
        rpc(2, "tools/list"),
        rpc(3, "tools/call", {"name": "new_scene", "arguments": {"title": "冒烟"}}),
        rpc(4, "tools/call", {"name": "set_scene", "arguments": {"key": "foliage", "value": ["pine-forest"]}}),
        rpc(5, "tools/call", {"name": "validate", "arguments": {}}),
    ]) + "\n"
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "mcp_server.py")],
        input=calls, capture_output=True, text=True, timeout=10,
    )
    responses = {}
    for line in proc.stdout.splitlines():
        try:
            d = json.loads(line)
            responses[d.get("id")] = d
        except json.JSONDecodeError:
            pass

    check("MCP 握手", responses.get(1, {}).get("result", {}).get("protocolVersion") == "2024-11-05")
    tools = responses.get(2, {}).get("result", {}).get("tools", [])
    check("MCP 8 个工具", len(tools) == 8, str(len(tools)))
    check("MCP set_scene", json.loads(responses[4]["result"]["content"][0]["text"])["ok"])
    check("MCP validate", json.loads(responses[5]["result"]["content"][0]["text"])["passed"])

    # 5. 打包
    from build import build
    scene_path = ROOT / "projects" / "smoke_scene.json"
    scene_path.write_text(json.dumps(s.to_dict(), ensure_ascii=False), encoding="utf-8")
    html = build(scene_path, ROOT / "projects" / "smoke.html")
    content = html.read_text(encoding="utf-8")
    check("打包含引擎", "class WebGameEngine" in content)
    check("打包含场景", "rain-harbor" in content)
    check("打包单文件", html.stat().st_size > 20000)
    scene_path.unlink()
    html.unlink()

    for name, ok, detail in checks:
        print(f"  {'PASS' if ok else 'FAIL'} {name}" + (f" — {detail}" if detail and not ok else ""))
    failed = [n for n, ok, _ in checks if not ok]
    print(f"\n结果: {len(checks) - len(failed)}/{len(checks)} 通过")
    sys.exit(0 if not failed else 1)


if __name__ == "__main__":
    main()
