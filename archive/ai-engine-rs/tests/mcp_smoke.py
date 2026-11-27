"""MCP server 冒烟测试：真实 stdio 协议握手 + 工具调用。

运行: python3 tests/mcp_smoke.py
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "target" / "release" / "mcp_server"


def rpc(msg_id: int, method: str, params: dict | None = None) -> str:
    obj = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        obj["params"] = params
    return json.dumps(obj)


def main() -> None:
    if not SERVER.exists():
        print("请先运行: cargo build --release --bin mcp_server")
        sys.exit(1)

    messages = [
        rpc(1, "initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "smoke-test", "version": "1"},
        }),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        rpc(2, "tools/list"),
        rpc(20, "resources/list"),
        rpc(21, "resources/read", {"uri": "engine://view"}),
        rpc(22, "resources/read", {"uri": "engine://state"}),
        rpc(23, "resources/read", {"uri": "engine://nope"}),
        rpc(24, "prompts/list"),
        rpc(25, "prompts/get", {"name": "play_level", "arguments": {"seed": "7"}}),
        rpc(26, "prompts/get", {"name": "nope"}),
        rpc(3, "tools/call", {"name": "reset", "arguments": {"seed": 42}}),
        rpc(4, "tools/call", {"name": "step", "arguments": {"ticks": 100, "inputs": {"right": True}}}),
        rpc(5, "tools/call", {"name": "get_status", "arguments": {}}),
        rpc(6, "ping"),
        rpc(7, "no_such_method"),
    ]

    proc = subprocess.run(
        [str(SERVER)],
        input="\n".join(messages) + "\n",
        capture_output=True,
        text=True,
        timeout=10,
    )

    responses = {}
    for line in proc.stdout.splitlines():
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            print(f"FAIL: 非 JSON 输出: {line}")
            sys.exit(1)
        if "id" in data:
            responses[data["id"]] = data

    checks = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, ok, detail))

    init = responses.get(1, {}).get("result", {})
    check("initialize 握手", init.get("protocolVersion") == "2024-11-05"
          and init.get("serverInfo", {}).get("name") == "ai-native-game-engine")
    check("声明三类能力", set(init.get("capabilities", {}).keys()) == {"tools", "resources", "prompts"})

    check("通知无响应", 0 not in responses)

    tools = responses.get(2, {}).get("result", {}).get("tools", [])
    names = [t["name"] for t in tools]
    check(
        "tools/list 返回 12 个工具",
        names == [
            "reset", "step", "query", "spawn", "get_state", "get_status",
            "render", "render_ansi", "generate_level", "load_level", "evaluate_levels", "optimize_level",
        ],
        str(names),
    )
    check("工具带 inputSchema", all("inputSchema" in t for t in tools))

    resources = responses.get(20, {}).get("result", {}).get("resources", [])
    uris = [r["uri"] for r in resources]
    check(
        "resources/list 返回 5 个资源",
        uris == [
            "engine://protocol", "engine://tools", "engine://state",
            "engine://view", "engine://verification",
        ],
        str(uris),
    )

    def resource_text(msg_id: int) -> str:
        return responses.get(msg_id, {}).get("result", {}).get("contents", [{}])[0].get("text", "")

    view = resource_text(21)
    check("resources/read 画面 24 行且含玩家", len(view.splitlines()) == 24 and "@" in view)
    state_text = resource_text(22)
    check("resources/read 状态含 tick", "tick" in state_text and "entities" in state_text)
    check("未知资源返回错误", responses.get(23, {}).get("error", {}).get("code") == -32602)

    prompts = responses.get(24, {}).get("result", {}).get("prompts", [])
    check(
        "prompts/list 返回 4 个模板",
        [p["name"] for p in prompts]
        == ["play_level", "verify_change", "read_state", "generate_level"],
    )
    prompt_text = responses.get(25, {}).get("result", {}).get("messages", [{}])[0].get("content", {}).get("text", "")
    check("prompts/get 参数注入 seed", "seed=7" in prompt_text, prompt_text[:80])
    check("未知提示词返回错误", responses.get(26, {}).get("error", {}).get("code") == -32602)

    def tool_text(msg_id: int) -> dict:
        content = responses.get(msg_id, {}).get("result", {}).get("content", [])
        if not content:
            return {}
        try:
            return json.loads(content[0]["text"])
        except (json.JSONDecodeError, KeyError, IndexError):
            return {}

    reset = tool_text(3)
    check("reset 返回已知哈希", reset.get("state_hash", "").startswith("8760c7af"), str(reset))

    step = tool_text(4)
    check("step 推进 100 帧", step.get("tick") == 100 and step.get("ok") is True, str(step))

    status = tool_text(5)
    check("状态跨调用保持", status.get("tick") == 100 and status.get("seed") == 42, str(status))

    check("ping", "result" in responses.get(6, {}))

    err = responses.get(7, {})
    check("未知方法返回错误", err.get("error", {}).get("code") == -32601, str(err))

    for name, ok, detail in checks:
        print(f"  {'PASS' if ok else 'FAIL'} {name}" + (f" — {detail}" if detail and not ok else ""))

    failed = [name for name, ok, _ in checks if not ok]
    print(f"\n结果: {len(checks) - len(failed)}/{len(checks)} 通过")
    sys.exit(0 if not failed else 1)


if __name__ == "__main__":
    main()
