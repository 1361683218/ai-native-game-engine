#!/usr/bin/env python3
"""游戏胶囊：内容寻址 + 行为证书 + 版本锁 + 基因血缘 DAG。

设计见 docs/distribution_architecture.md 第三节；P0b 实现。
复用地基：gene.py 的 certify（行为证书）与 source_sha12（展示用短哈希）。

借鉴的 LLM 工程机制（均注明出处，见 docs/capsule_and_lineage.md）：
- 内容寻址用完整 sha256，绑定 digest 而非 tag（OCI / DVC 的实践）
- 血缘 DAG + identity-based replay：基因 identity 变了 → 下游胶囊失效待重验
  （From Agent Loops to Deterministic Graphs, alphaXiv 2605.06365v1）
- 四类血缘查询：上游/下游/根因/影响面（PROV-AGENT, arXiv 2508.02866）
- 边界声明：验证通过 ≠ 内容为真（Sigstore/OMS/C2PA 共同声明）

胶囊四层：
  1. source       AGX 源码（完整 sha256 寻址）
  2. certificate  行为证书（gene.certify：编译+fitness+长跑+对抗）
  3. version_lock 引擎版本 + 能力清单（不满足直接拒收，兼容变验证）
  4. lineage      基因血缘 DAG（基因完整 hash + 作者 + 版本）

用法：
  python3 tools/capsule.py seal core.player core.collect core.hud --name my_game
  python3 tools/capsule.py verify capsules/my_game.capsule.json
  python3 tools/capsule.py affected <gene_sha256>
  from tools.capsule import seal, verify, Lineage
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

import gene as G  # noqa: E402

SCHEMA = "agx-capsule/1"
CAPSULE_DIR = ROOT / "capsules"

# 玩家端画像：完整引擎两种方言 / 两层能力都支持。
# 瘦运行时可以只声明 ["compatible"] / ["core"]，加载时按画像协商，不做静默降级。
DEFAULT_PLAYER = {
    "supported_dialects": ["compatible", "agx-native"],
    "supported_tiers": ["core", "extended"],
}


# ---------- 内容寻址 ----------

def sha256_text(text: str) -> str:
    """完整 sha256——寻址必须完整，不能像 source_sha12 那样截取（抗碰撞）。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical(obj: Any) -> str:
    """规范化 JSON：同内容必同哈希，避免键序/空格造成假差异。"""
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sha256_obj(obj: Any) -> str:
    return sha256_text(canonical(obj))


# ---------- 能力清单（version lock 层） ----------

def language_requirements(source: str) -> dict[str, str]:
    """从编译后的 scene 读方言与有效能力层——封印时写进 version_lock。

    compatible 方言不在 scene 里记录 dialect/tier（零回归设计），所以缺字段一律视为
    compatible + core。这样旧胶囊没有语言字段也能按默认画像加载。
    """
    try:
        compiled = G.agx_bridge.compile_source(source)
    except Exception:
        compiled = {}
    scene = compiled.get("scene") if isinstance(compiled, dict) else None
    if not isinstance(scene, dict):
        scene = {}
    return {
        "dialect": str(scene.get("dialect") or "compatible"),
        "capability_tier": str(scene.get("capability_tier") or "core"),
    }


def engine_capabilities() -> dict[str, Any]:
    """胶囊封印时记录引擎能力指纹。runtime 加载前比对，不满足拒收。

    注意：这是"能力协商"不是"版本兼容层"——只声明本胶囊需要哪些能力，
    不试图让新引擎兼容旧胶囊。调研结论：兼容的正确做法是协商而非适配层。
    """
    try:
        caps = G.agx_bridge.capabilities() if hasattr(G.agx_bridge, "capabilities") else None
    except Exception:
        caps = None
    if caps is None:
        try:
            from engine_agx import capabilities  # type: ignore
            caps = capabilities()
        except Exception:
            caps = {"source": "unavailable"}
    return {
        "engine_version": "v8.0",
        # 胶囊只依赖 AGX 封闭词汇表的核心能力；实际 runtime 按此核对。
        "required": ["agx_vm", "entities", "events", "persist"],
        "capabilities_sha256": sha256_obj(caps),
        # v10.6 方言协商：玩家端按画像声明支持范围，不满足直接拒收。
        "supported_dialects": list(DEFAULT_PLAYER["supported_dialects"]),
        "supported_tiers": list(DEFAULT_PLAYER["supported_tiers"]),
    }


# ---------- 血缘 DAG ----------

class Lineage:
    """基因血缘 DAG。节点=基因完整 hash，边=capsule → gene（用了哪些基因）。

    借鉴 execution lineage：identity-based replay——基因 identity 变化即下游失效，
    无需重跑 AI 生成过程就能判断哪些胶囊要重新体检。
    """

    def __init__(self, edges: dict[str, list[str]] | None = None):
        # capsule_digest -> [gene_sha256, ...]
        self.edges: dict[str, list[str]] = edges or {}

    def add(self, capsule_digest: str, gene_hashes: list[str]) -> None:
        self.edges[capsule_digest] = sorted(set(gene_hashes))

    def to_json(self) -> dict[str, Any]:
        return {"schema": "agx-lineage/1", "edges": self.edges}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "Lineage":
        return cls(data.get("edges", {}))

    def affected_by(self, gene_hash: str) -> list[str]:
        """哪些胶囊用了这个基因（identity-based replay 的失效传播）。"""
        return sorted(c for c, gens in self.edges.items() if gene_hash in gens)

    def upstream(self, capsule_digest: str) -> list[str]:
        """某胶囊用了哪些基因（PROV-AGENT Q: 哪个输入导致这个产物）。"""
        return list(self.edges.get(capsule_digest, []))

    def genes(self) -> list[str]:
        return sorted({g for gens in self.edges.values() for g in gens})

    def author_index(self, library: G.GeneLibrary | None = None) -> dict[str, list[str]]:
        """作者 → 基因 hash 列表（分账基础，靠溯源不靠 DRM）。"""
        lib = library or G.GeneLibrary()
        index: dict[str, list[str]] = {}
        for gene in lib.list():
            h = gene_hash(gene)
            author = str(gene.get("author", "unknown"))
            index.setdefault(author, []).append(h)
        return {a: sorted(set(v)) for a, v in sorted(index.items())}


def gene_hash(gene: dict[str, Any]) -> str:
    """基因的完整内容哈希：只哈希 source + contract，不含证书（证书可变）。"""
    core = {"source": gene.get("source"), "contract": gene.get("contract")}
    return sha256_obj(core)


# ---------- 封印与验证 ----------

def seal(gene_ids: list[str], *, name: str = "capsule",
         library: G.GeneLibrary | None = None, frames: int = 350,
         visibility: str = "public") -> dict[str, Any]:
    """从基因组合封印胶囊：复用 gene.compose 拼装+体检，再包四层。"""
    lib = library or G.GeneLibrary()
    composed = G.compose(gene_ids, name=name, library=lib, verify=True, frames=frames)
    if not composed.get("ok"):
        return {"ok": False, "stage": composed.get("stage", "compose"),
                "error": composed.get("error"), "next": composed.get("next")}

    source = composed["source"]
    source_digest = sha256_text(source)

    # 层 1+2：源码寻址 + 行为证书（引擎生成，作者伪造不了）
    certificate = composed["certificate"]
    certificate["idempotency_key"] = sha256_obj({
        "source": source_digest, "frames": frames,
        "engine": certificate.get("engine_version"),
    })

    # 层 3：版本锁 + 能力清单 + 语言契约（方言/有效能力层）
    version_lock = engine_capabilities()
    version_lock.update(language_requirements(source))

    # 层 4：血缘 DAG —— 基因完整 hash + 作者（可见性由 gene 的 license 决定）
    gene_records = [lib.get(gid) for gid in gene_ids]
    gene_records = [g for g in gene_records if g]
    lineage = Lineage()
    lineage.add(source_digest, [gene_hash(g) for g in gene_records])

    capsule = {
        "schema": SCHEMA,
        "name": name,
        "source": source,
        "certificate": certificate,
        "version_lock": version_lock,
        "lineage": lineage.to_json(),
        "visibility": visibility,  # public=公开源码; private=只公开哈希证书
        "sealed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    # digest 覆盖全部四层（canonical 后哈希），任一字节改动都能查出
    capsule["digest"] = sha256_obj({k: v for k, v in capsule.items() if k != "digest"})

    path = CAPSULE_DIR / f"{name}.capsule.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(capsule, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "ok": True, "name": name, "digest": capsule["digest"],
        "source_digest": source_digest, "path": str(path),
        "genes": gene_ids, "gene_hashes": [gene_hash(g) for g in gene_records],
        "fitness": certificate.get("fitness"), "verdict": certificate.get("verdict"),
        "visibility": visibility,
    }


def verify(capsule: dict[str, Any], *, check_capabilities: bool = False,
           player: dict[str, Any] | None = None) -> dict[str, Any]:
    """复核胶囊：重算每层哈希 + 玩家端方言/能力层协商，任一不满足拒收。

    边界声明：本验证只证明"字节未被篡改 + 引擎曾验证过该行为 + 玩家端能加载"，
    不证明游戏有价值、安全无害或适合所有玩家。
    """
    errors: list[str] = []
    if capsule.get("schema") != SCHEMA:
        errors.append(f"schema 必须为 {SCHEMA}")

    stored = capsule.get("digest")
    if not stored:
        errors.append("缺 digest")
    else:
        recomputed = sha256_obj({k: v for k, v in capsule.items() if k != "digest"})
        if recomputed != stored:
            errors.append(f"胶囊摘要不符：存 {stored[:12]} 算 {recomputed[:12]}")

    source = capsule.get("source", "")
    source_digest = sha256_text(source)
    # 血缘边必须指向本胶囊的源码 digest，否则是把别人的血缘贴上来
    lineage = Lineage.from_json(capsule.get("lineage", {}))
    if source_digest not in lineage.edges:
        errors.append("血缘 DAG 没有指向本胶囊源码 digest 的边")

    cert = capsule.get("certificate", {})
    if not cert.get("verified"):
        errors.append("行为证书未通过验证")
    if cert.get("source_sha12") and cert["source_sha12"] != G._sha12(source):
        errors.append("行为证书的 source_sha12 与源码不符")

    want = capsule.get("version_lock", {})
    if not isinstance(want, dict):
        want = {}

    if check_capabilities:
        current = engine_capabilities()
        if want.get("engine_version") != current.get("engine_version"):
            errors.append(f"引擎版本不符：胶囊 {want.get('engine_version')} / 当前 {current.get('engine_version')}")
        if want.get("capabilities_sha256") != current.get("capabilities_sha256"):
            errors.append("引擎能力清单不符，拒收（兼容=验证，不做兼容层）")

    # v10.6 方言协商：旧胶囊缺字段 → compatible/core，零回归；
    # 瘦运行时只声明自己支持的方言/能力层，不满足直接拒收，不静默降级。
    profile: dict[str, Any] = dict(DEFAULT_PLAYER)
    if player:
        for key in ("supported_dialects", "supported_tiers"):
            if key in player:
                profile[key] = player[key]
    language = {
        "dialect": str(want.get("dialect") or "compatible"),
        "capability_tier": str(want.get("capability_tier") or "core"),
        "player": profile,
    }
    if language["dialect"] not in profile["supported_dialects"]:
        errors.append(f"玩家端不支持方言 {language['dialect']}（胶囊需要），拒收；\
升级玩家端或让作者改用 compatible 方言重封")
    if language["capability_tier"] not in profile["supported_tiers"]:
        errors.append(f"玩家端不支持能力层 {language['capability_tier']}（胶囊需要），拒收；\
升级玩家端或让作者收窄到 core 重封")

    return {
        "ok": not errors,
        "errors": errors,
        "digest": stored,
        "source_digest": source_digest,
        "cert_fitness": cert.get("fitness"),
        "lineage_genes": lineage.upstream(source_digest),
        "language": language,
        "boundary": "验证仅证明字节未被篡改、引擎曾验证该行为且玩家端可加载；\
不证明游戏价值或安全性",
    }


def load(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def handle_affected(gene_hash: str, capsule_dir: Path | None = None) -> dict[str, Any]:
    """血缘反查（CLI 与 MCP 共用的单一实现）：哪些胶囊用了这个基因。"""
    if not gene_hash:
        return {"ok": False, "error": "gene_hash 不能为空"}
    directory = capsule_dir or CAPSULE_DIR
    index = Lineage()
    for p in sorted(directory.glob("*.capsule.json")):
        try:
            c = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        index.add(c.get("digest", ""), Lineage.from_json(c.get("lineage", {})).genes())
    affected = index.affected_by(gene_hash)
    return {"ok": True, "gene_hash": gene_hash, "count": len(affected),
            "capsules": affected,
            "next": "对这些胶囊重新体检（identity-based replay：只重算受影响下游）"}


# ---------- CLI ----------

def _cli() -> None:
    ap = argparse.ArgumentParser(description="游戏胶囊：内容寻址 + 行为证书 + 血缘 DAG")
    sub = ap.add_subparsers(dest="cmd", required=True)

    seal_p = sub.add_parser("seal", help="从基因组合封印胶囊")
    seal_p.add_argument("genes", nargs="+", help="基因 id 列表")
    seal_p.add_argument("--name", default="capsule")
    seal_p.add_argument("--visibility", choices=["public", "private"], default="public")
    seal_p.add_argument("--frames", type=int, default=350)

    ver_p = sub.add_parser("verify", help="复核胶囊完整性 + 玩家端方言协商")
    ver_p.add_argument("path")
    ver_p.add_argument("--check-capabilities", action="store_true")
    ver_p.add_argument("--player", help='玩家端能力 JSON，如 \'{"supported_dialects":["compatible"]}\'')

    aff_p = sub.add_parser("affected", help="查哪些胶囊用了某基因 hash")
    aff_p.add_argument("gene_hash")

    sub.add_parser("list", help="列出胶囊库")
    args = ap.parse_args()

    if args.cmd == "seal":
        r = seal(args.genes, name=args.name, visibility=args.visibility, frames=args.frames)
    elif args.cmd == "verify":
        try:
            player = json.loads(args.player) if args.player else None
        except json.JSONDecodeError as e:
            r = {"ok": False, "error": f"--player 不是合法 JSON: {e}"}
        else:
            r = verify(load(args.path), check_capabilities=args.check_capabilities,
                       player=player)
    elif args.cmd == "affected":
        r = handle_affected(args.gene_hash)
    else:
        r = {"ok": True, "capsules": [p.name for p in sorted(CAPSULE_DIR.glob("*.capsule.json"))]}
    print(json.dumps(r, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _cli()
