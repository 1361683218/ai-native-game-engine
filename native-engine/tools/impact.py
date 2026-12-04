#!/usr/bin/env python3
"""影响分析层 —— 把 dev_loop 里那句硬编码 grep 推广成通用依赖图查询。

为什么推广：
  旧机制 `grep -rlE "import {tool}" tests/` 只能回答"哪个测试直接 import 了这个工具"。
  它有三个硬伤：
    1. 只查一层——tool_b 被 tool_a import、test_x import tool_a，改 tool_b 漏掉 test_x
    2. 只扫 tests/——工具改了要不要更新文档/能力清单？硬编码判断，新增类型就漏
    3. 靠文件前缀 if/elif 映射 crate/文档/AGX——分散逻辑，加文件类型要改多处

  这里把它变成一张图 + 一次可达查询：
    节点 = 文件归一后的 ID（tool: / test: / crate: / doc: / agx: / src:）
    边   = A 依赖 B（import / use crate:: / include_str! / 引用）
    查询 = 改了 B，谁受影响？→ 反向边传递闭包

单一数据源：dev_loop / MCP / AI 自查都查这张图，不再各写一份 if/elif。

用法：
  python3 tools/impact.py --changed tools/gene.py        # 查单个文件影响面
  python3 tools/impact.py --changed-file changes.txt     # 从文件读改动列表
  python3 tools/impact.py --json --changed tools/gene.py  # 机器可读
  python3 tools/impact.py --graph                         # 打印整张图（调试）
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parent.parent


# ---------- 节点归一 ----------

def node_id(path: str | Path) -> str:
    """文件路径 → 统一节点 ID。dev_loop 的 classify 也靠这套判定，保持一致。

    幂等：已经是 tool:/test:/crate: 形式的 ID 原样返回（方便直接查图）。
    """
    p = str(path).replace("\\", "/")
    if re.match(r"^(tool|test|crate|src|agx|doc|file):", p):
        return p
    if p.startswith("tests/test_") and p.endswith(".py"):
        return "test:" + Path(p).stem
    if p.startswith("tools/") and p.endswith(".py"):
        return "tool:" + Path(p).stem
    if p.startswith("crates/"):
        parts = p.split("/")
        return "crate:" + (parts[1] if len(parts) >= 2 else "?")
    if p.startswith("src/"):
        return "src:" + Path(p).name
    if p.startswith("agx/"):
        return "agx:" + Path(p).name
    if p.endswith(".md") or p.startswith("docs/"):
        return "doc:" + Path(p).name
    return "file:" + p


def is_test(n: str) -> bool:
    return n.startswith("test:")


# ---------- 建图 ----------

IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+([A-Za-z_][\w]*)", re.M)
RUST_USE_RE = re.compile(r"\b(?:use|crate::)\s*([a-z_][\w]*)", re.M)
INCLUDE_RE = re.compile(r'include_(?:str|bytes)!\("([^"]+)"\)')


def _module_to_node(name: str, root: Path = ROOT) -> str | None:
    """import 的模块名 → 项目内节点；标准库/第三方返回 None（不建边）。

    关键：若不排除标准库，pathlib/sys/json 会成为超级枢纽（入度 100+），
    任何传递闭包都会扩散到全部测试，dev_loop 变成事实全量，违背用户纪律。
    """
    top = name.split(".")[0]
    if (root / "tools" / f"{top}.py").exists():
        return "tool:" + top
    return None


def _py_edges(node: str, text: str, root: Path = ROOT) -> set[str]:
    """Python 文件的 import 边：A 依赖被 import 的项目内模块。"""
    edges: set[str] = set()
    # 用 AST 精确解析，跳过字符串/注释里的假 import
    try:
        tree = ast.parse(text)
    except SyntaxError:
        tree = None
    names: list[str] = []
    if tree:
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                names += [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom) and n.module:
                names.append(n.module)
    else:
        names = [m.group(1) for m in IMPORT_RE.finditer(text)]
    for name in names:
        n = _module_to_node(name, root)
        if n:
            edges.add(n)
    return edges


def build_graph(root: Path = ROOT) -> dict[str, set[str]]:
    """扫仓库建依赖图：node -> 它依赖的节点集合。"""
    graph: dict[str, set[str]] = defaultdict(set)

    for f in sorted((root / "tests").glob("test_*.py")):
        n = node_id(f.relative_to(root))
        graph[n] |= _py_edges(n, f.read_text(encoding="utf-8", errors="replace"), root)

    for f in sorted((root / "tools").glob("*.py")):
        n = node_id(f.relative_to(root))
        graph[n] |= _py_edges(n, f.read_text(encoding="utf-8", errors="replace"), root)

    # Rust：crate 之间的 use crate::<name>:: / include_str! 引用
    for rs in sorted((root / "crates").glob("*/src/**/*.rs")):
        n = node_id(rs.relative_to(root))
        text = rs.read_text(encoding="utf-8", errors="replace")
        for m in INCLUDE_RE.finditer(text):
            target = m.group(1)
            graph[n].add(node_id("agx/" + Path(target).name))
        # use crate::engine_xxx 这种跨 crate 引用
        for m in re.finditer(r"use\s+crate::([a-z_][\w]*)", text):
            cand = "crate:engine-" + m.group(1)
            if cand != n:
                graph[n].add(cand)

    # ensure every touched node exists
    return dict(graph)


def reverse_graph(graph: dict[str, set[str]]) -> dict[str, set[str]]:
    """反转成 B -> 依赖 B 的节点集合（谁依赖我）。"""
    rev: dict[str, set[str]] = defaultdict(set)
    for a, deps in graph.items():
        for b in deps:
            rev[b].add(a)
    return dict(rev)


# ---------- 查询 ----------

#: 入度超过此值的节点视为"枢纽"（如 mcp_server 被几十个测试 import）。
#: 枢纽本身算受影响，但不再向下传播——否则改任何一个工具都会波及全部测试，
#: dev_loop 变成事实全量扫描，违背"只测改动相关"的纪律。
HUB_INDEGREE = 15


def impacted(graph: dict[str, set[str]], changed: Iterable[str],
             *, include_indirect: bool = True,
             hub_threshold: int = HUB_INDEGREE) -> dict:
    """给定改动文件，返回受影响的节点（反向可达闭包，枢纽剪枝）。"""
    rev = reverse_graph(graph)
    seeds = [node_id(c) for c in changed]
    seed_set = set(seeds)
    depth = {s: 0 for s in seeds}
    reached = set(seeds)      # 所有被发现受影响的节点
    queue = list(seeds)       # 待继续向外传播的 frontier
    visited = set(seeds)      # 已从 queue 取出处理过的节点
    hubs: set[str] = set()

    while queue:
        n = queue.pop(0)
        if n in visited and n not in seed_set:
            # seed 也要处理一次（它的直接依赖者），但只处理一次
            continue
        visited.add(n)
        d = depth.get(n, 0)
        if not include_indirect and d >= 1:
            continue  # direct-only：不再从一层节点继续往外走
        for dependent in rev.get(n, ()):
            if dependent in depth:
                continue
            depth[dependent] = d + 1
            reached.add(dependent)
            # 枢纽：算受影响，但不再向下传播
            if len(rev.get(dependent, ())) >= hub_threshold:
                hubs.add(dependent)
                continue
            queue.append(dependent)

    affected = sorted(n for n in reached if n not in seed_set)
    return {
        "seeds": sorted(set(seeds)),
        "affected": affected,
        "tests": sorted(n for n in affected if is_test(n)),
        "tools": sorted(n for n in affected if n.startswith("tool:")),
        "crates": sorted(n for n in affected if n.startswith("crate:")),
        "hubs_trimmed": sorted(hubs),
        "depth": {k: v for k, v in sorted(depth.items())},
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="影响分析：改了文件，谁会受影响")
    ap.add_argument("--changed", action="append", default=[], help="改动文件路径（可多次）")
    ap.add_argument("--changed-file", help="从文件读改动列表（每行一个）")
    ap.add_argument("--direct-only", action="store_true", help="只看直接依赖，不传递")
    ap.add_argument("--graph", action="store_true", help="打印整张依赖图")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    args = ap.parse_args()

    graph = build_graph()

    if args.graph:
        out = {k: sorted(v) for k, v in sorted(graph.items())}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    changed = list(args.changed)
    if args.changed_file:
        changed += [x.strip() for x in Path(args.changed_file).read_text().splitlines() if x.strip()]
    if not changed:
        print("给 --changed <file> 或 --changed-file <path> 或 --graph", file=sys.stderr)
        return 2

    r = impacted(graph, changed, include_indirect=not args.direct_only)
    if args.json:
        print(json.dumps(r, ensure_ascii=False))
    else:
        print(f"影响分析 · 改动 {len(r['seeds'])} 个节点")
        print("=" * 48)
        print("  改动节点:", ", ".join(r["seeds"]))
        print(f"  受影响测试 ({len(r['tests'])}):", ", ".join(r["tests"]) or "(无)")
        print(f"  受影响工具 ({len(r['tools'])}):", ", ".join(r["tools"]) or "(无)")
        print(f"  受影响 crate ({len(r['crates'])}):", ", ".join(r["crates"]) or "(无)")
        print("  全部:", ", ".join(r["affected"]) or "(无)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
