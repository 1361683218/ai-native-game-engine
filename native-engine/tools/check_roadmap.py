#!/usr/bin/env python3
"""路线图债门禁：检测"文档还写着待办，但能力已实现"的过时声明。

背景：AGX 能力逐轮兑现（lambda/解构/方言协商…），但规划文档的"后续/仍规划"
章节常常忘记划掉，AI 查文档会误判"还没做"→ 重复造轮子或给错建议。
本工具把"能力声明跟上实现"从靠人记变成机器可验。

规则：
- 只扫"待办章节"：`## 后续` / `### 仍规划` / `## 仍规划` 等标题到下一个同级/更高级标题。
  （历史叙事段落不扫，避免篡改当时记录。）
- 已兑现能力取自 `agx_capabilities()` 的顶层键（唯一真相）；映射成文档关键词。
- 待办行里提到已兑现能力且没用 ~~删除线~~ 标记 → FAIL。
- 带删除线（~~...~~）视为已划掉，放行。

用法：python3 tools/check_roadmap.py [docs/*.md ...]
默认检查 docs/language_positioning.md docs/native_syntax_migration.md。
退出码 1 = 有过时声明。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import mcp_server as M  # noqa: E402

DEFAULT_DOCS = [
    ROOT / "docs" / "language_positioning.md",
    ROOT / "docs" / "native_syntax_migration.md",
]

# 待办章节标题特征（h2/h3）。排除含"兑现"的历史叙事段——那些讲已做的事，不是待办。
TODO_HEADING = re.compile(r"^#{2,3}\s+(?!.*兑现).*(后续|仍规划|待办|规划中|下一步)", re.M)

# 能力键 → 文档里可能出现的关键词。键必须存在于 agx_capabilities() 才算已兑现。
CAPABILITY_KEYWORDS: dict[str, list[str]] = {
    "lambda": ["lambda", "闭包", "高阶函数"],
    "destructuring": ["解构"],
    "dialects": ["dialect", "方言"],
    "capability_tiers": ["capability_tier", "能力层"],
    "effect_scopes": ["效果系统"],
    "lifecycle": ["生命周期"],
    "runtime_vm": ["运行时 VM", "VM 运行时"],
}


def capabilities() -> dict:
    r = M.handle_tool("agx_capabilities", {})
    return r if r.get("ok") else {}


def todo_sections(text: str) -> list[tuple[int, str]]:
    """返回 [(行号, 段落文本)]——只取待办章节内容。"""
    lines = text.splitlines()
    out: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        m = TODO_HEADING.match(line)
        if not m:
            continue
        heading_level = len(line) - len(line.lstrip("#"))
        body: list[str] = []
        for j in range(i + 1, len(lines)):
            nxt = lines[j]
            if nxt.startswith("#"):
                level = len(nxt) - len(nxt.lstrip("#"))
                if level <= heading_level:
                    break
            body.append(nxt)
        out.append((i + 1, "\n".join(body)))
    return out


def check(doc: Path, caps: dict) -> list[dict]:
    text = doc.read_text(encoding="utf-8")
    results: list[dict] = []
    for line_no, body in todo_sections(text):
        offset = line_no
        # 按列表项分组：续行属于同一项。整项任一处含 ~~ 即视为已划掉，放行。
        items: list[tuple[int, str]] = []  # [(相对行号, 整项文本)]
        for rel, raw in enumerate(body.splitlines(), start=1):
            if re.match(r"^\s*[-*]\s+", raw) or re.match(r"^\s*\d+\.\s+", raw):
                items.append([rel, raw])  # type: ignore[list-item]
            elif items and raw.strip():
                items[-1][1] += "\n" + raw  # type: ignore[index]
        for rel, item_text in items:
            if "~~" in item_text:
                continue  # 已划掉的历史项，放行
            stripped = item_text.strip()
            for key, keywords in CAPABILITY_KEYWORDS.items():
                if key not in caps:
                    continue  # 能力清单里没有 → 不算已兑现
                for kw in keywords:
                    if kw.lower() in stripped.lower():
                        results.append({
                            "line": offset + rel,
                            "capability": key,
                            "keyword": kw,
                            "text": stripped[:100],
                        })
                        break
                if results and results[-1]["line"] == offset + rel:
                    break
    return results


def main() -> int:
    docs = [Path(p) for p in sys.argv[1:]] or DEFAULT_DOCS
    caps = capabilities()
    if not caps:
        print("FAIL 能力清单不可用，无法判断哪些能力已兑现")
        return 1
    total = 0
    failed = 0
    for d in docs:
        p = d if d.is_absolute() else ROOT / d
        if not p.exists():
            print(f"SKIP 文档不存在: {p}")
            continue
        hits = check(p, caps)
        try:
            shown = str(p.relative_to(ROOT))
        except ValueError:
            shown = str(p)
        for h in hits:
            failed += 1
            print(f"FAIL {shown}:{h['line']} "
                  f"待办仍写已兑现能力 [{h['capability']}/{h['keyword']}]: {h['text']}")
        total += 1
    print(f"\n路线图债自检: {total - failed}/{total} 文档无过时声明")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
