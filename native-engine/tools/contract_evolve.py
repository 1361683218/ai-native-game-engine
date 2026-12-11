#!/usr/bin/env python3
"""契约自进化：评审发现的问题 → 候选 → 用户批准 → 沉淀进契约库。

借鉴 VibeGame 的 `vibegame evolve`（arXiv:2610.33106）：
- 成功的经验要能沉淀复利，但**绝不自动写进契约库**——错误经验一旦被采纳会污染后续所有生成。
- 因此分两步：record 落候选（内容寻址、去重），promote 需显式 --id 批准才生效。

边界（诚实）：
- 候选只是"评审器声称发现了问题"，本工具不验证问题是否真实存在。
- promote 把问题写成 anti_pattern（禁止项），因为评审发现的是"不该这么写"；
  若某问题反复出现（hits >= 3），额外补一条 check 给评审器下次重点查。
- 不自动改契约索引/顺序，不加关键词猜测——这些由人决定。

用法：
  python3 tools/contract_evolve.py record --issues @review.json --source "按R重开的收集游戏"
  python3 tools/contract_evolve.py list
  python3 tools/contract_evolve.py promote --id <candidate_id>
  python3 tools/contract_evolve.py reject --id <candidate_id>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

CONTRACTS = ROOT / "agx" / "contracts.json"
CANDIDATES = ROOT / "agx" / "contract_candidates.json"
SCHEMA = "agx-contract-evolve/1"


def sha12(obj: Any) -> str:
    text = json.dumps(obj, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def _load(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return dict(default)
    return data if isinstance(data, dict) else dict(default)


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _candidates() -> dict[str, Any]:
    return _load(CANDIDATES, {"schema": SCHEMA, "items": []})


def _issues_from(raw: Any) -> list[dict[str, str]]:
    """从评审 JSON 里抽 issues。

    兼容三种外层形状：顶层 issues、Studio 落盘的 verdict.issues、直接给数组。
    另兼容裹了 ```json 的字符串。
    """
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("```"):
            text = text[3:]
            if text.startswith("json"):
                text = text[4:]
        text = text.rstrip("`").strip()
        try:
            raw = json.loads(text)
        except ValueError:
            return []

    items: Any = []
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        if isinstance(raw.get("issues"), list):
            items = raw["issues"]
        elif isinstance(raw.get("verdict"), dict) and isinstance(
                raw["verdict"].get("issues"), list):
            items = raw["verdict"]["issues"]

    out: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        problem = str(item.get("problem", "")).strip()
        if not problem:
            continue
        fix = str(item.get("fix", "")).strip()
        out.append({
            "contract": str(item.get("contract", "")).strip(),
            "problem": problem,
            "fix": fix,
            # 只打标不丢弃：工具不替人做语义判断，混合型条目（既说没问题又提建议）
            # 一旦丢弃就丢了真建议。promote 时默认拦截，见 promote()。
            "suspect_pass": _is_pass(item),
        })
    return out


# reviewer 偶尔会把"检查通过"的项也塞进 issues 数组（即使 prompt 明确要求只报真问题）。
# 这些不是问题，沉淀进契约库会污染知识，所以在这里挡掉。判定只认显式短语，不做语义猜测。
_PASS_PHRASES = (
    "无需修改", "不需要修改", "没有问题", "未发现问题", "没有发现问题",
    "无问题", "不需修改", "符合契约", "检查通过", "no changes needed",
)


def _is_pass(item: dict[str, Any]) -> bool:
    """判断这条是不是"检查通过"的假问题。"""
    problem = str(item.get("problem", ""))
    fix = str(item.get("fix", ""))
    for phrase in _PASS_PHRASES:
        if phrase in problem or phrase in fix:
            return True
    return False


def record(issues: Any, *, source: str = "") -> dict[str, Any]:
    """把评审问题落成候选。内容寻址去重：同一问题再出现只累加 hits。"""
    parsed = _issues_from(issues)
    if not parsed:
        return {"ok": False, "error": "没有可用 issues（需含 problem 字段）",
                "next": "reviewer 输出 JSON 形如 {\"ok\":false,\"issues\":[{\"contract\":...,\"problem\":...,\"fix\":...}]}"}

    data = _candidates()
    items = data.setdefault("items", [])
    added: list[str] = []
    hits: list[str] = []
    for issue in parsed:
        suspect = bool(issue.get("suspect_pass"))
        # 内容寻址只认问题本身，不认我们打的标记——否则规则一改，旧候选 id 全变。
        key = {k: v for k, v in issue.items() if k != "suspect_pass"}
        cid = sha12(key)
        found = next((x for x in items if x.get("id") == cid), None)
        if found:
            found["hits"] = int(found.get("hits", 1)) + 1
            found["last_seen"] = int(time.time())
            hits.append(cid)
        else:
            items.append({
                "id": cid,
                "contract": issue["contract"],
                "problem": issue["problem"],
                "fix": issue["fix"],
                "suspect_pass": suspect,
                "source": source,
                "hits": 1,
                "status": "candidate",
                "at": int(time.time()),
            })
            added.append(cid)
    _write(CANDIDATES, data)
    suspects = [x["id"] for x in items if x.get("suspect_pass") and x["id"] in added]
    return {"ok": True, "added": added, "hits": hits,
            "count": len(added), "total_candidates": len(items),
            "suspect_pass": suspects,
            "next": "contract_evolve(list) 查看；确认问题真实后 contract_evolve(promote, id=...) 才写进契约库"
                    + ("；标了 suspect_pass 的像'检查通过'，promote 需加 force=true" if suspects else "")}


def list_candidates(*, status: str = "") -> dict[str, Any]:
    items = _candidates().get("items", [])
    if status:
        items = [x for x in items if x.get("status") == status]
    return {"ok": True, "count": len(items), "items": items,
            "next": "确认后 contract_evolve(promote, id=...)；不要批量 promote 未核实的问题"}


def _find(cid: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    data = _candidates()
    item = next((x for x in data.get("items", []) if x.get("id") == cid), None)
    return (data, item) if item else None


def promote(cid: str, *, force: bool = False) -> dict[str, Any]:
    """用户批准后，把候选写进契约库。重复出现 3 次以上额外补 check。

    标了 suspect_pass 的候选（看起来像"检查通过"）默认拒绝—— reviewer 常把
    通过项也塞进 issues，直接沉淀会污染契约库。要强行批准必须显式 force。
    """
    found = _find(cid)
    if found is None:
        return {"ok": False, "error": f"候选不存在: {cid}", "next": "contract_evolve(list) 查 id"}
    data, item = found
    if item.get("status") != "candidate":
        return {"ok": False, "error": f"候选状态不是 candidate: {item.get('status')}",
                "next": "只能 promote 未处理的候选"}
    if item.get("suspect_pass") and not force:
        return {"ok": False,
                "error": "这条像'检查通过'而非真问题，promote 会污染契约库",
                "problem": item["problem"][:120],
                "next": f"确认它真是问题就 contract_evolve(promote, id='{cid}', force=true)；"
                        f"否则 contract_evolve(reject, id='{cid}')"}

    contracts = _load(CONTRACTS, {"schema": "agx-contracts/1", "patterns": []})
    patterns = contracts.setdefault("patterns", [])
    target = next((p for p in patterns if p.get("id") == item["contract"]), None)
    if target is None:
        return {"ok": False,
                "error": f"契约库没有 {item['contract']}，不能凭空新建契约（加新类型需人工设计）",
                "next": "人工在 agx/contracts.json 加契约，或 reject 该候选"}
    anti = target.setdefault("anti_patterns", [])
    rule = item["problem"]
    added_anti = rule not in anti
    added_check = False
    if added_anti:
        anti.append(rule)
    if int(item.get("hits", 1)) >= 3:
        checks = target.setdefault("checks", [])
        check = f"复核：{rule}"
        if check not in checks:
            checks.append(check)
            added_check = True
    _write(CONTRACTS, contracts)

    item["status"] = "promoted"
    item["promoted_at"] = int(time.time())
    _write(CANDIDATES, data)
    return {"ok": True, "id": cid, "contract": item["contract"],
            "added_anti_pattern": added_anti,
            "added_check": added_check,
            "next": "契约已生效，下次生成会带上这条禁止项；可 reject 其它未核实候选"}


def reject(cid: str) -> dict[str, Any]:
    found = _find(cid)
    if found is None:
        return {"ok": False, "error": f"候选不存在: {cid}", "next": "contract_evolve(list) 查 id"}
    data, item = found
    item["status"] = "rejected"
    _write(CANDIDATES, data)
    return {"ok": True, "id": cid, "next": "已丢弃；如确实重要可直接编辑 agx/contracts.json"}


def _cli() -> None:
    ap = argparse.ArgumentParser(description="契约自进化：评审问题 → 候选 → 批准 → 沉淀")
    ap.add_argument("action", choices=["record", "list", "promote", "reject"])
    ap.add_argument("--issues", help="record 用：评审 JSON 字符串或 @文件路径")
    ap.add_argument("--source", default="", help="record 用：来源描述")
    ap.add_argument("--id", help="promote/reject 用：候选 id")
    ap.add_argument("--status", default="", help="list 用：按状态过滤")
    ap.add_argument("--force", action="store_true",
                    help="promote 用：候选标了 suspect_pass 时强行批准")
    args = ap.parse_args()

    if args.action == "record":
        raw = args.issues or ""
        if raw.startswith("@"):
            raw = Path(raw[1:]).read_text(encoding="utf-8")
        if not raw:
            raw = sys.stdin.read()
        r = record(raw, source=args.source)
    elif args.action == "list":
        r = list_candidates(status=args.status)
    elif args.action == "promote":
        r = promote(args.id or "", force=args.force)
    else:
        r = reject(args.id or "")
    print(json.dumps(r, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _cli()
