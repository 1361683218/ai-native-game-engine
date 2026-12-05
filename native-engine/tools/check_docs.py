#!/usr/bin/env python3
"""文档代码块自检 —— 把 AGX_LANG.md 里的 gdscript 代码块实际编译，防止文档撒谎。

背景：子代理 A/B 测试发现"文档写 target_height= 但实现只收位置参数，
AI 照文档抄必踩"。文档和编译器必须同步——这个工具就是那道门禁。

规则：
- ```gdscript 块含 `scene ` 和 `func ` → 完整程序，直接编译
- 否则是片段 → 先包 func _ready() 编译（编译期语义校验最严）
- 编译期失败时改走运行时路径：包 func _update(dt) 跑 VM（try/print/位运算/for-in
  等运行时语法在 _ready 里本来就非法，不能算文档撒谎）
- VM 报「未定义变量/越界」→ 片段依赖上下文变量，放行；报「没有属性/未知方法/
  语法错」→ 真撒谎，判 FAIL
- ```gdscript-expect-error / agx-expect-error → 反例块：必须被编译期拒绝才 PASS
  （文档写"这样写会报错"时，门禁验证它真的报错，防止文档承诺与实际行为脱节）
- ```python / 其他语言块 → 跳过
- 任一代码块校验失败 → 退出码 1，列出失败块和行号

用法：python3 tools/check_docs.py [其他.md ...]
默认检查 agx/AGX_LANG.md。
"""
from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import agx  # noqa: E402

DEFAULT_DOCS = [ROOT / "agx" / "AGX_LANG.md"]


def extract_blocks(md_path: Path) -> list[tuple[int, str, str]]:
    """返回 [(起始行号, 语言, 代码), ...]"""
    text = md_path.read_text(encoding="utf-8")
    blocks = []
    pattern = re.compile(r"^```([\w-]*)\s*\n(.*?)^```", re.MULTILINE | re.DOTALL)
    for m in pattern.finditer(text):
        line = text[:m.start()].count("\n") + 1
        blocks.append((line, m.group(1), m.group(2)))
    return blocks


def wrap_snippet(code: str, func: str = "_ready()") -> str:
    """片段包成完整程序：缩进后放进指定函数体。_update(dt) 用于运行时语法示例。"""
    indented = "\n".join("    " + ln if ln.strip() else ln for ln in code.rstrip().split("\n"))
    return f"func {func}:\n" + indented + "\n"


# 片段常引用上文假设的变量（d / world_x / total…），VM 单跑必然「未定义」——
# 这不是文档撒谎，是片段的天然属性；放行。其余错误（属性/方法/语法/类型）照旧拦截。
_CONTEXT_MISSING = ("未定义", "找不到变量", "读不到变量", "越界", "下标越界")


def is_context_missing(err: str) -> bool:
    return any(k in err for k in _CONTEXT_MISSING)


def check_doc(md_path: Path) -> list[dict]:
    results = []
    for line, lang, code in extract_blocks(md_path):
        expect_error = lang.endswith("-expect-error")
        base_lang = lang[:-len("-expect-error")] if expect_error else lang
        if base_lang not in ("gdscript", "gd", "agx"):
            results.append({"line": line, "lang": lang, "status": "skipped"})
            continue
        # 完整程序 or 片段
        full = bool(re.search(r"^\s*scene\s+", code, re.M) and
                    re.search(r"^\s*func\s+", code, re.M))
        source = code if full else wrap_snippet(code)
        r = agx.compile_source(source)
        kind = "full" if full else "snippet"

        if expect_error:
            # 反例块：编译期必须拒绝。VM 运行时才拒不算——文档承诺的是"这样写编译不过"。
            ok = r.get("ok") is not True
            results.append({
                "line": line, "lang": lang,
                "status": "pass" if ok else "FAIL",
                "kind": "expect-error",
                "error": None if ok else "反例块竟然编译通过（文档说会报错）",
                "stage": None, "next": None, "vm_error": None,
            })
            continue

        if not r.get("ok"):
            # 编译期两条路都试过了：完整程序已是 _update 则直接跑；片段改包 _update
            rt_source = source if full else wrap_snippet(code, "_update(dt)")
            v = agx.run_vm(rt_source, frames=1, dt=0.1)
            if v.get("ok") or is_context_missing(v.get("error", "")):
                # 运行时示例通过，或仅因片段缺少上下文变量——都算文档示例有效
                r = {"ok": True}
                kind += "+runtime"
            else:
                # 运行时也失败且不是上下文缺失：把 VM 错误附上，便于定位真撒谎
                r = dict(r)
                r["vm_error"] = v.get("error")
                r["vm_stage"] = v.get("stage")

        results.append({
            "line": line, "lang": lang,
            "status": "pass" if r.get("ok") else "FAIL",
            "kind": kind,
            "error": r.get("error") if not r.get("ok") else None,
            "stage": r.get("stage") if not r.get("ok") else None,
            "next": r.get("next") if not r.get("ok") else None,
            "vm_error": r.get("vm_error"),
        })
    return results


def main() -> int:
    docs = [Path(p) for p in sys.argv[1:]] or DEFAULT_DOCS
    all_results = []
    failed = 0
    for doc in docs:
        p = doc if doc.is_absolute() else ROOT / doc
        if not p.exists():
            print(f"SKIP 文档不存在: {p}")
            continue
        results = check_doc(p)
        for r in results:
            if r["status"] == "skipped":
                continue
            tag = "PASS" if r["status"] == "pass" else "FAIL"
            detail = f" ({r['kind']})" if r["status"] == "pass" else \
                     f" [{r['stage']}] {r['error']} → {r['next']}"
            # 外部路径（如 /tmp 临时测试文档）不在仓库内，relative_to 会崩——安全显示
            try:
                shown = p.relative_to(ROOT)
            except ValueError:
                shown = p
            print(f"{tag} {shown}:{r['line']}{detail}")
            if r["status"] == "FAIL":
                failed += 1
        all_results.extend(results)
    total = sum(1 for r in all_results if r["status"] in ("pass", "FAIL"))
    print(f"\n文档代码块自检: {total - failed}/{total} 通过")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
