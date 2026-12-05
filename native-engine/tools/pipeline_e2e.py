#!/usr/bin/env python3
"""P5 端到端验收：让真工具链走完整条工位流水线（不喂伪造证书）。

每一步的证书字段都来自工具真实返回：
  requirement  ← list_capabilities（查真实能力，规格来自目标）
  creation     ← gene_compose（真实 AGX 源码 + 契约）
  validation   ← playability_check（真实 fitness）
  publishing   ← publish_game（真实封印 + 冒烟 + agx-publish/1 证书）
  verify       ← pipeline.verify（整链复核）

失败定位到具体工位；同 run_id 可重跑。发布产物默认 private，不污染公开索引。

用法：
  python3 tools/pipeline_e2e.py
  python3 tools/pipeline_e2e.py --genes core.player core.collect --name e2e_run
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import capsule as C  # noqa: E402
import mcp_server as M  # noqa: E402
import pipeline as P  # noqa: E402


def _call(tool: str, args: dict[str, Any], station: str) -> dict[str, Any]:
    """调真工具，失败就带工位信息抛出——端到端失败要能定位到具体工位。"""
    r = M.handle_tool(tool, args)
    if not r.get("ok"):
        raise RuntimeError(f"[{station}] {tool} 失败: {r.get('error') or r.get('errors') or r}")
    return r


def run_e2e(*, genes: list[str] | None = None, name: str = "e2e_pipeline",
            goal: str | None = None) -> dict[str, Any]:
    genes = genes or ["core.player", "core.collect"]
    goal = goal or f"用 {', '.join(genes)} 组合出一个可玩的收集游戏"
    trace: list[dict[str, Any]] = []

    # ---- 建 run（有状态落盘）----
    # run_id 用 name 派生而非 goal：端到端"一次验收运行"以 name 为标识，
    # 同名重跑幂等回断点，异名则是独立 run——不会因 goal 相同撞到已完成的链。
    run_id = C.sha256_text(f"e2e:{name}")[:12]
    r0 = P.start(goal, run_id=run_id)
    if not r0.get("ok"):
        return {"ok": False, "station": "start", "error": r0.get("error"), "trace": trace}
    rid = r0["run_id"]
    trace.append({"station": "start", "run_id": rid, "state": r0["state"]})

    # 同名重跑：run 已完成，start 幂等回断点，直接返回成功，不重复推进。
    if r0.get("state") == "done" or r0.get("done"):
        v = P.verify(rid)
        return {"ok": v.get("ok", False), "run_id": rid, "name": name,
                "idempotent": True, "checked": v.get("checked"),
                "errors": v.get("errors"), "trace": trace,
                "cleanup": []}

    def step(station: str, cert: dict[str, Any]) -> dict[str, Any]:
        r = P.advance(rid, cert)
        trace.append({"station": station, "ok": r.get("ok"),
                      "errors": r.get("errors"), "state": r.get("state")})
        if not r.get("ok"):
            return {"ok": False, "station": station, "run_id": rid,
                    "errors": r.get("errors"), "trace": trace}
        return r

    try:
        # ---- ① requirement：查真实能力目录，规格证书来自目标 ----
        caps = _call("list_capabilities", {}, "requirement")
        spec = {"goal": goal,
                "success_criteria": ["能移动", "能收集计分", "长跑资源不增长"],
                "capability_source": "list_capabilities",
                "max_entities": caps.get("max_entities")}
        r1 = step("requirement", spec)
        if not r1.get("ok"):
            return r1
        spec_digest = r1["certificate"]["certificate_digest"]

        # ---- ② creation：gene_compose 产真实 AGX 源码 ----
        composed = _call("gene_compose", {"ids": genes}, "creation")
        source = composed["source"]
        source_cert = {"source": source, "name": composed.get("name", "composed"),
                       "spec_digest": spec_digest,
                       "genes": composed.get("genes"),
                       "order": composed.get("order")}
        r2 = step("creation", source_cert)
        if not r2.get("ok"):
            return r2

        # ---- ③ validation：playability_check 产真实 fitness + 源码真短哈希 ----
        play = _call("playability_check", {"source": source}, "validation")
        behavior = {"verified": bool(play.get("ok")),
                    "fitness": float(play.get("fitness", 0.0)),
                    "source_sha12": C.sha256_text(source)[:12],
                    "fitness_source": "playability_check",
                    "dimensions": play.get("dimensions")}
        r3 = step("validation", behavior)
        if not r3.get("ok"):
            return r3

        # ---- ④ publishing：publish_game 真实封印 + 冒烟；读落盘完整证书 ----
        pub = _call("publish_game", {
            "genes": genes, "name": name, "visibility": "private",
            "frames": 120, "smoke_frames": 5, "require_runtime": True,
        }, "publishing")
        manifest_path = Path(pub["manifest_path"])
        if not manifest_path.is_absolute():
            manifest_path = ROOT / manifest_path
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        # 发布证书字段全部取自真实 manifest（含 schema/digest/语言）
        publish_cert = {k: manifest.get(k) for k in
                        ("schema", "digest", "capsule_digest", "visibility", "language",
                         "source_digest", "fitness", "verdict", "gene_hashes", "runtime_smoke")}
        r4 = step("publishing", publish_cert)
        if not r4.get("ok"):
            return r4

        # ---- ⑤ verify：整链复核 ----
        v = P.verify(rid)
        trace.append({"station": "verify", "ok": v.get("ok"), "errors": v.get("errors")})
        if not v.get("ok"):
            return {"ok": False, "station": "verify", "run_id": rid,
                    "errors": v["errors"], "trace": trace}

        return {
            "ok": True, "run_id": rid, "name": name, "genes": genes,
            "fitness": behavior["fitness"],
            "capsule_digest": manifest.get("capsule_digest"),
            "checked": v.get("checked"),
            "trace": trace,
            "cleanup": [pub.get("capsule_path"), str(manifest_path)],
        }
    except RuntimeError as e:
        return {"ok": False, "station": "tool_call", "run_id": rid,
                "error": str(e), "trace": trace}


def _cli() -> None:
    ap = argparse.ArgumentParser(description="P5 端到端验收：真工具链走完整流水线")
    ap.add_argument("--genes", nargs="+", default=["core.player", "core.collect"])
    ap.add_argument("--name", default="e2e_pipeline")
    args = ap.parse_args()
    print(json.dumps(run_e2e(genes=args.genes, name=args.name),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _cli()
