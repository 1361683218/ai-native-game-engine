#!/usr/bin/env python3
"""AGX 基因库与组合器——社区模板的可验证协议层。

设计见 docs/gene_protocol.md。核心：
- 基因 = AGX 片段 + 接口契约(requires/provides/forbids) + 行为证书
- 契约静态检查 → 拓扑排序 → 拼装 AGX → 引擎体检出证书
- 证书由引擎生成不可伪造：编译 + fitness + 长跑 + 对抗

用法：
  python3 tools/gene.py list
  python3 tools/gene.py compose core.player core.collect core.hud --name combo
  from tools.gene import GeneLibrary, compose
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

import agx as agx_bridge  # noqa: E402
import playability as fit  # noqa: E402

SCHEMA = "agx-gene/1"
SYMBOL_SECTIONS = ("entities", "vars", "events", "inputs")


def _sha12(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def validate_gene(gene: dict[str, Any]) -> dict[str, Any]:
    """结构校验（不跑引擎）——发布前的第一道门。"""
    errors: list[str] = []
    if gene.get("schema") != SCHEMA:
        errors.append(f"schema 必须为 {SCHEMA}，实际 {gene.get('schema')!r}")
    if not str(gene.get("id", "")).strip():
        errors.append("缺 id")
    contract = gene.get("contract")
    if not isinstance(contract, dict):
        errors.append("缺 contract 对象")
    else:
        for section in ("provides", "requires", "forbids"):
            value = contract.get(section, {})
            if not isinstance(value, dict):
                errors.append(f"contract.{section} 必须是对象")
            else:
                for key in value:
                    if key not in SYMBOL_SECTIONS:
                        errors.append(f"contract.{section} 未知符号类别 {key!r}")
                    elif not isinstance(value[key], list):
                        errors.append(f"contract.{section}.{key} 必须是数组")
    source = gene.get("source")
    if not isinstance(source, dict):
        errors.append("缺 source 对象")
    else:
        for section in ("scene", "ready", "update"):
            if not isinstance(source.get(section, ""), str):
                errors.append(f"source.{section} 必须是字符串")
        if not source.get("ready", "").strip() and not source.get("update", "").strip():
            errors.append("source.ready / update 至少一段非空")
    return {"ok": not errors, "errors": errors}


def _symbols(section: dict[str, Any]) -> set[str]:
    """把契约段展开成 'kind:name' 符号集合。"""
    out: set[str] = set()
    for kind in SYMBOL_SECTIONS:
        for name in section.get(kind, []) or []:
            out.add(f"{kind}:{name}")
    return out


def check_contract(genes: list[dict[str, Any]]) -> dict[str, Any]:
    """静态契约检查：重复占用 / 依赖缺失 / 禁止冲突。

    符号用 kind:name 区分实体/变量/事件/输入，避免同名不同类误判。
    """
    provided: dict[str, list[str]] = {}
    for gene in genes:
        for sym in _symbols(gene["contract"].get("provides", {})):
            provided.setdefault(sym, []).append(gene["id"])

    duplicates = {s: ids for s, ids in provided.items() if len(ids) > 1}
    missing: list[str] = []
    forbidden: list[str] = []
    for gene in genes:
        gid = gene["id"]
        contract = gene["contract"]
        for sym in _symbols(contract.get("requires", {})):
            if sym.startswith("inputs:"):
                continue  # input_w/a/s/d 等由引擎逐帧注入，不是基因提供的
            if sym not in provided:
                missing.append(f"{gid} 依赖 {sym}，但没有任何基因提供")
        for sym in _symbols(contract.get("forbids", {})):
            owners = [i for i in provided.get(sym, []) if i != gid]
            if owners:
                forbidden.append(f"{gid} 禁止 {sym}，但 {', '.join(owners)} 提供了它")

    issues = ([f"符号重复占用 {s}: {', '.join(ids)}" for s, ids in duplicates.items()]
              + missing + forbidden)
    return {"ok": not issues, "issues": issues,
            "provided": sorted(provided), "gene_count": len(genes)}


def topo_sort(genes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 provides/requires 依赖排序：提供者排在消费者前面。

    inputs 是引擎注入的（input_w 等），不算基因依赖。
    """
    by_id = {g["id"]: g for g in genes}
    provider_of: dict[str, str] = {}
    for gene in genes:
        for sym in _symbols(gene["contract"].get("provides", {})):
            provider_of.setdefault(sym, gene["id"])

    deps: dict[str, set[str]] = {gid: set() for gid in by_id}
    for gene in genes:
        gid = gene["id"]
        for sym in _symbols(gene["contract"].get("requires", {})):
            provider = provider_of.get(sym)
            if provider and provider != gid:
                deps[gid].add(provider)

    ordered: list[dict[str, Any]] = []
    done: set[str] = set()
    remaining = set(by_id)
    while remaining:
        ready = [gid for gid in remaining if deps[gid] <= done]
        if not ready:
            cycle = ", ".join(sorted(remaining))
            raise ValueError(f"基因依赖成环（无法确定拼装顺序）: {cycle}")
        for gid in sorted(ready):
            ordered.append(by_id[gid])
            done.add(gid)
            remaining.discard(gid)
    return ordered


def assemble_with_stubs(gene: dict[str, Any], name: str) -> str:
    """为单基因发布验证生成 stub 源码：注入依赖的最小实体/变量，让基因能独立体检。

    相当于单元测试的 mock —— requires 的实体给一个占位 cube，requires 的变量给 persist 初值。
    inputs 由引擎注入，events 是输出，都不需要 stub。
    """
    seeded = dict(gene)
    source = dict(gene.get("source", {}))
    requires = gene.get("contract", {}).get("requires", {})
    ready_stubs = [
        f'    add_entity("{name_}", "cube", Vector3(0, 0, 0), color=Vector3(0.5, 0.5, 0.5))'
        for name_ in requires.get("entities", [])
    ]
    update_stubs = [
        f"    persist {name_} = 0"
        for name_ in requires.get("vars", [])
    ]
    if ready_stubs:
        source["ready"] = "\n".join(ready_stubs) + "\n" + source.get("ready", "")
    if update_stubs:
        source["update"] = "\n".join(update_stubs) + "\n" + source.get("update", "")
    seeded["source"] = source
    return assemble([seeded], name=name)


def assemble(genes: list[dict[str, Any]], name: str) -> str:
    """把基因片段拼成完整 AGX 源码。

    scene 头只取第一个有 scene 片段的基因（场景元数据），
    ready/update 按拓扑序拼接——AGX 的 persist 声明按出现顺序生效。
    """
    ordered = topo_sort(genes)
    scene_block = ""
    for gene in ordered:
        block = gene["source"].get("scene", "").strip("\n")
        if block.strip():
            scene_block = block
            break
    lines = [f'scene "{name}":']
    if scene_block:
        # 保留每行的原始缩进（不能用 strip()，否则首行缩进丢失）
        lines.extend(scene_block.splitlines())
    else:
        # AGX 要求 scene 块至少一行缩进内容，否则 func 会被当成 scene 续行
        lines.append("    quality draft")

    for func_name, source_key in (("_ready", "ready"), ("_update", "update")):
        arg = "dt" if func_name == "_update" else ""
        lines.append(f"func {func_name}({arg}):")
        body_count = 0
        for gene in ordered:
            block = gene["source"].get(source_key, "").strip("\n")
            if not block.strip():
                continue
            lines.append(block)
            body_count += 1
        if body_count == 0:
            # AGX 函数体不能空——放一条无害语句保底
            lines.append("    var __unused = 0")
        lines.append("")
    return "\n".join(lines)


def certify(source: str, *, frames: int = 350, fitness_frames: int = 90,
            with_adversarial: bool = True) -> dict[str, Any]:
    """引擎体检 → 行为证书。证书由引擎算，上传者伪造不了。"""
    compiled = agx_bridge.compile_source(source)
    if not compiled.get("ok", False):
        return {"verified": False, "stage": "compile",
                "error": str(compiled.get("error", ""))[:400]}

    long = fit.long_run_check(source, frames=frames)
    if not long.get("ok", False):
        return {"verified": False, "stage": "long_run",
                "error": long.get("hint", "长跑失败"), "details": long.get("failures")}

    evaluation = fit.evaluate(source=source, frames=fitness_frames)
    if not evaluation.get("ok", False):
        return {"verified": False, "stage": "fitness",
                "error": str(evaluation.get("error", ""))[:400]}

    certificate: dict[str, Any] = {
        "verified": True,
        "engine_version": "v8.0",
        "fitness": evaluation.get("fitness"),
        "dimensions": evaluation.get("dimensions", {}),
        "long_run": True,
        "long_run_frames": frames,
        "source_sha12": _sha12(source),
        "verified_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    if with_adversarial:
        adv = fit.adversarial_regret(source, frames=120)
        certificate["verdict"] = adv.get("verdict")
        certificate["regret"] = adv.get("regret")
    return certificate


class GeneLibrary:
    """本地基因库——目录即数据库，git 即分发。正式版前不引入服务端。"""

    def __init__(self, root: Path | None = None):
        self.root = root or (ROOT / "genes")

    def publish(self, gene: dict[str, Any], *, verify: bool = True) -> dict[str, Any]:
        """校验 + 体检 + 入库。体检不过的基因进不了库（GAVEL 硬约束）。"""
        structure = validate_gene(gene)
        if not structure["ok"]:
            return {"ok": False, "stage": "structure", "errors": structure["errors"]}

        record = dict(gene)
        if verify:
            probe = assemble_with_stubs(record, name=str(record["id"]).replace(".", "_"))
            certificate = certify(probe)
            if not certificate.get("verified"):
                return {"ok": False, "stage": "certificate", "certificate": certificate,
                        "next": "修好 AGX 片段再发布；证书失败原因见 certificate"}
            record["certificate"] = certificate

        gid = str(record["id"])
        if "/" in gid or ".." in gid:
            return {"ok": False, "stage": "structure", "errors": ["id 不能含 / 或 .."]}
        path = self.root / f"{gid}.json"
        if path.exists():
            return {"ok": False, "stage": "exists", "path": str(path),
                    "next": "用 overwrite=True 或换个 id"}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"ok": True, "id": gid, "path": str(path),
                "certificate": record.get("certificate")}

    def overwrite(self, gene: dict[str, Any], *, verify: bool = True) -> dict[str, Any]:
        gid = str(gene.get("id", ""))
        path = self.root / f"{gid}.json"
        if path.exists():
            path.unlink()
        return self.publish(gene, verify=verify)

    def get(self, gene_id: str) -> dict[str, Any] | None:
        path = self.root / f"{gene_id}.json"
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None

    def list(self) -> list[dict[str, Any]]:
        if not self.root.exists():
            return []
        out = []
        for path in sorted(self.root.rglob("*.json")):
            try:
                gene = json.loads(path.read_text(encoding="utf-8"))
                if gene.get("schema") == SCHEMA:
                    out.append(gene)
            except (json.JSONDecodeError, OSError):
                continue
        return out

    def search(self, tag: str | None = None, provides: str | None = None) -> list[dict[str, Any]]:
        genes = self.list()
        if tag:
            genes = [g for g in genes if tag in g.get("tags", [])]
        if provides:
            genes = [g for g in genes
                     if provides in _symbols(g["contract"].get("provides", {}))]
        return genes


def compose(gene_ids: list[str], *, name: str = "composed",
            library: GeneLibrary | None = None, verify: bool = True,
            frames: int = 350) -> dict[str, Any]:
    """组合基因 → 契约检查 → 拼装 → 体检 → 完整可玩 AGX。"""
    lib = library or GeneLibrary()
    genes: list[dict[str, Any]] = []
    missing: list[str] = []
    for gid in gene_ids:
        gene = lib.get(gid)
        if gene is None:
            missing.append(gid)
        else:
            genes.append(gene)
    if missing:
        return {"ok": False, "stage": "load", "error": f"基因不存在: {', '.join(missing)}",
                "next": "gene_list 查看可用基因 id"}

    contract = check_contract(genes)
    if not contract["ok"]:
        return {"ok": False, "stage": "contract", "contract": contract,
                "next": "换基因、或给冲突基因改符号名后重新发布"}

    try:
        source = assemble(genes, name=name)
    except ValueError as exc:
        return {"ok": False, "stage": "topo", "error": str(exc)}

    result: dict[str, Any] = {
        "ok": True, "source": source, "name": name,
        "genes": gene_ids, "order": [g["id"] for g in topo_sort(genes)],
        "contract": contract,
    }
    if verify:
        result["certificate"] = certify(source, frames=frames)
        result["ok"] = bool(result["certificate"].get("verified"))
        if not result["ok"]:
            result["next"] = "组合体体检失败——某个基因在此组合下失效，见 certificate"
    return result


def _cli() -> None:
    parser = argparse.ArgumentParser(description="AGX 基因库与组合器")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="列出所有基因")
    search_p = sub.add_parser("search", help="按 tag / 提供的符号检索")
    search_p.add_argument("--tag")
    search_p.add_argument("--provides")
    compose_p = sub.add_parser("compose", help="组合基因成完整 AGX")
    compose_p.add_argument("ids", nargs="+", help="基因 id，如 core.player")
    compose_p.add_argument("--name", default="composed")
    compose_p.add_argument("--out", help="写出 .agx 文件路径")
    compose_p.add_argument("--no-verify", action="store_true")
    args = parser.parse_args()

    lib = GeneLibrary()
    if args.cmd == "list":
        genes = lib.list()
        print(json.dumps([{"id": g["id"], "tags": g.get("tags", []),
                           "verified": g.get("certificate", {}).get("verified", False),
                           "fitness": g.get("certificate", {}).get("fitness")}
                          for g in genes], ensure_ascii=False, indent=2))
    elif args.cmd == "search":
        genes = lib.search(tag=args.tag, provides=args.provides)
        print(json.dumps([g["id"] for g in genes], ensure_ascii=False))
    elif args.cmd == "compose":
        result = compose(args.ids, name=args.name, library=lib, verify=not args.no_verify)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if args.out and result.get("source"):
            Path(args.out).write_text(result["source"], encoding="utf-8")
        sys.exit(0 if result.get("ok") else 1)


if __name__ == "__main__":
    _cli()
