"""MCP 两端协议对比：同一批请求发给 Python 和 Rust server，逐条比对响应。

运行: python3 tests/mcp_parity.py
前置: cd ../ai-engine-rs && cargo build --release --bin mcp_server
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUST_SERVER = ROOT.parent / "ai-engine-rs" / "target" / "release" / "mcp_server"
PY_SERVER = ROOT / "mcp_server.py"


def req(msg_id: int, method: str, params: dict | None = None) -> dict:
    obj = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        obj["params"] = params
    return obj


REQUESTS = [
    req(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "parity", "version": "1"}}),
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
    req(2, "ping"),
    req(3, "tools/list"),
    req(4, "resources/list"),
    req(5, "prompts/list"),
    req(6, "prompts/get", {"name": "play_level", "arguments": {"seed": "7"}}),
    req(7, "prompts/get", {"name": "verify_change"}),
    req(8, "prompts/get", {"name": "read_state"}),
    req(21, "prompts/get", {"name": "generate_level", "arguments": {"theme": "跳台", "difficulty": "hard"}}),
    req(9, "resources/read", {"uri": "engine://protocol"}),
    req(10, "resources/read", {"uri": "engine://verification"}),
    req(11, "resources/read", {"uri": "engine://tools"}),
    req(12, "tools/call", {"name": "reset", "arguments": {"seed": 42}}),
    req(13, "tools/call", {"name": "step", "arguments": {"ticks": 100, "inputs": {"right": True}}}),
    req(14, "tools/call", {"name": "get_status", "arguments": {}}),
    req(15, "tools/call", {"name": "render", "arguments": {}}),
    req(16, "tools/call", {"name": "query", "arguments": {"kind": "player", "fields": ["kind", "x"]}}),
    req(17, "tools/call", {"name": "no_such_tool", "arguments": {}}),
    req(18, "resources/read", {"uri": "engine://nope"}),
    req(19, "prompts/get", {"name": "nope"}),
    req(20, "no_such_method"),
    req(30, "tools/call", {"name": "generate_level", "arguments": {"seed": 42, "difficulty": "easy"}}),
    req(31, "tools/call", {"name": "evaluate_levels", "arguments": {"seeds": [0, 1, 2], "difficulty": "easy"}}),
    req(32, "tools/call", {"name": "optimize_level", "arguments": {"seed": 1, "difficulty": "easy", "target_ticks": 130, "tolerance": 0.05, "max_iterations": 6}}),
    req(33, "prompts/get", {"name": "generate_level", "arguments": {"theme": "阶梯", "difficulty": "medium"}}),
]


def run_server(command: list[str]) -> dict[int, dict]:
    text = "\n".join(json.dumps(r, ensure_ascii=False) for r in REQUESTS) + "\n"
    proc = subprocess.run(command, input=text, capture_output=True, text=True, timeout=20)
    responses = {}
    for line in proc.stdout.splitlines():
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "id" in data:
            responses[data["id"]] = data
    return responses


def normalize(value):
    """消除 JSON 键顺序差异（dict 比较本身无序，但嵌套字符串里的 JSON 需解析）"""
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                return normalize(json.loads(stripped))
            except json.JSONDecodeError:
                return value
        return value
    if isinstance(value, dict):
        return {k: normalize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [normalize(v) for v in value]
    return value


def main() -> None:
    if not RUST_SERVER.exists():
        print("请先运行: cd ../ai-engine-rs && cargo build --release --bin mcp_server")
        sys.exit(1)

    py = run_server([sys.executable, str(PY_SERVER)])
    rs = run_server([str(RUST_SERVER)])

    print("=== MCP 两端协议对比 ===\n")
    failed = 0
    for request in REQUESTS:
        if "id" not in request:
            continue
        msg_id = request["id"]
        method = request["method"]
        py_r = normalize(py.get(msg_id))
        rs_r = normalize(rs.get(msg_id))
        ok = py_r == rs_r
        if not ok:
            failed += 1
        print(f"  {'PASS' if ok else 'FAIL'} [{msg_id:2}] {method}" + (f" {request.get('params', {})}" if not ok else ""))
        if not ok:
            print(f"       Python: {json.dumps(py_r, ensure_ascii=False)[:200]}")
            print(f"       Rust:   {json.dumps(rs_r, ensure_ascii=False)[:200]}")

    total = len([r for r in REQUESTS if "id" in r])
    print(f"\n结果: {total - failed}/{total} 通过")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
