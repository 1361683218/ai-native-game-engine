#!/usr/bin/env python3
"""P2 发布工位：从基因组合一键封印并发布游戏胶囊。

工位链：gene_compose → capsule.seal → capsule.verify → player-runtime 冒烟
       → 发布证书 manifest → 公开索引（private 不进公开索引）。

设计见 docs/distribution_architecture.md 第六节 P2。
玩家端只拿胶囊；公开模板进索引可 gene_compose 做同款，私密小巧思只留哈希证书可分账。

用法：
  python3 tools/publish.py --genes core.player core.collect --name my_game
  python3 tools/publish.py --genes core.player --name my_private --visibility private
  from tools.publish import publish
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import capsule as C  # noqa: E402

PLAYER_BIN = ROOT / "target" / "release" / "player-runtime"
INDEX_PATH = C.CAPSULE_DIR / "index.json"
PUBLISH_SCHEMA = "agx-publish/1"
INDEX_SCHEMA = "agx-capsule-index/1"


def runtime_smoke(capsule_path: Path, *, frames: int = 30,
                  player: dict[str, Any] | None = None) -> dict[str, Any]:
    """用 P1 玩家端瘦运行时冒烟。二进制缺失时明确标注跳过，不假装验过。"""
    if not PLAYER_BIN.exists():
        return {"ok": False, "skipped": True,
                "next": "cargo build -p player-runtime --release 后重跑 publish 获得 runtime smoke"}
    cmd = [str(PLAYER_BIN), str(capsule_path), "--frames", str(frames)]
    if player:
        cmd += ["--player", json.dumps(player, ensure_ascii=False)]
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "玩家运行时超时（60s）",
                "next": "减少 --smoke-frames 或检查胶囊源码长循环"}
    text = (proc.stdout or proc.stderr).strip()
    try:
        result = json.loads(text)
    except ValueError:
        return {"ok": False, "error": "玩家运行时输出不是 JSON", "raw": text[-500:]}
    # 只回摘要：发布证书不是调试 trace，AI 不该为一堆 vars 付上下文。
    return {
        "ok": bool(result.get("ok")),
        "frames": result.get("frames"),
        "language": result.get("language"),
        "resource_first": result.get("resource_first"),
        "resource_last": result.get("resource_last"),
    }


def _index() -> dict[str, Any]:
    if INDEX_PATH.exists():
        try:
            data = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
            if data.get("schema") == INDEX_SCHEMA:
                return data
        except (ValueError, OSError):
            pass
    return {"schema": INDEX_SCHEMA, "public": [], "private_count": 0}


def _private_count() -> int:
    """私密计数靠 manifest 扫描，不把 private 条目写进公开索引。"""
    count = 0
    for p in C.CAPSULE_DIR.glob("*.publish.json"):
        try:
            m = json.loads(p.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        if m.get("schema") == PUBLISH_SCHEMA and m.get("visibility") == "private":
            count += 1
    return count


def update_index(manifest: dict[str, Any]) -> dict[str, Any]:
    idx = _index()
    entry = {
        "name": manifest["name"],
        "digest": manifest["capsule_digest"],
        "fitness": manifest.get("fitness"),
        "verdict": manifest.get("verdict"),
        "language": manifest.get("language"),
        "published_at": manifest.get("published_at"),
    }
    public = [e for e in idx.get("public", []) if e.get("name") != entry["name"]]
    if manifest["visibility"] == "public":
        public.append(entry)
    idx["public"] = sorted(public, key=lambda e: str(e.get("name", "")))
    idx["private_count"] = _private_count()
    INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)
    INDEX_PATH.write_text(json.dumps(idx, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return idx


def publish(genes: list[str], *, name: str = "capsule",
            visibility: str = "public", frames: int = 350,
            smoke_frames: int = 30, player: dict[str, Any] | None = None,
            require_runtime: bool = False,
            library: Any = None) -> dict[str, Any]:
    """一键发布：封印 → 复核 → 冒烟 → 发布证书 + 公开索引。"""
    if not genes:
        return {"ok": False, "stage": "args", "error": "genes 不能为空",
                "next": "gene_list 查看可用基因"}
    if visibility not in ("public", "private"):
        return {"ok": False, "stage": "args", "error": "visibility 只能是 public / private",
                "next": "public=公开模板；private=小巧思不进公开索引"}

    sealed = C.seal(genes, name=name, visibility=visibility,
                    library=library, frames=frames)
    if not sealed.get("ok"):
        return {"ok": False, "stage": "seal",
                "error": sealed.get("error"), "next": sealed.get("next", "修好基因组合再发布")}

    capsule_path = Path(sealed["path"])
    capsule = C.load(capsule_path)
    checked = C.verify(capsule)
    if not checked.get("ok"):
        return {"ok": False, "stage": "verify", "errors": checked["errors"],
                "next": "胶囊复核失败，不要发布；检查源码/证书/血缘"}

    smoke = runtime_smoke(capsule_path, frames=smoke_frames, player=player)
    if require_runtime and not smoke.get("ok"):
        return {"ok": False, "stage": "runtime", "runtime_smoke": smoke,
                "next": smoke.get("next", "玩家端冒烟失败，不要发布")}

    published_at = time.strftime("%Y-%m-%dT%H:%M:%S")
    manifest: dict[str, Any] = {
        "schema": PUBLISH_SCHEMA,
        "name": name,
        "visibility": visibility,
        "capsule_digest": sealed["digest"],
        "source_digest": sealed["source_digest"],
        "genes": genes,
        "gene_hashes": sealed["gene_hashes"],
        "fitness": sealed.get("fitness"),
        "verdict": sealed.get("verdict"),
        "language": checked["language"],
        "verify": {"ok": True, "boundary": checked["boundary"]},
        "runtime_smoke": smoke,
        "published_at": published_at,
    }
    manifest["digest"] = C.sha256_obj(manifest)

    manifest_path = C.CAPSULE_DIR / f"{name}.publish.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
    idx = update_index(manifest)

    return {
        "ok": True,
        "name": name,
        "visibility": visibility,
        "capsule_path": str(capsule_path),
        "manifest_path": str(manifest_path),
        "digest": manifest["digest"],
        "capsule_digest": manifest["capsule_digest"],
        "source_digest": manifest["source_digest"],
        "fitness": manifest["fitness"],
        "verdict": manifest["verdict"],
        "language": manifest["language"],
        "runtime_smoke": smoke,
        "public_count": len(idx.get("public", [])),
        "private_count": idx.get("private_count", 0),
        "next": ("公开模板已进索引，别人可 gene_compose 做同款"
                 if visibility == "public" else
                 "私密小巧思不进公开索引；血缘仍记作者 hash 可分账"),
    }


def _cli() -> None:
    ap = argparse.ArgumentParser(description="P2 发布工位：基因组合一键封印+发布胶囊")
    ap.add_argument("--genes", nargs="+", required=True, help="基因 id 列表")
    ap.add_argument("--name", default="capsule", help="游戏/胶囊名")
    ap.add_argument("--visibility", choices=["public", "private"], default="public")
    ap.add_argument("--frames", type=int, default=350, help="封印时长跑帧数")
    ap.add_argument("--smoke-frames", type=int, default=30, help="玩家端冒烟帧数")
    ap.add_argument("--player", help='玩家端画像 JSON，如 {"supported_dialects":["compatible"]}')
    ap.add_argument("--require-runtime", action="store_true",
                    help="玩家端冒烟失败即拒发（默认记录但不阻断）")
    args = ap.parse_args()
    try:
        player = json.loads(args.player) if args.player else None
    except json.JSONDecodeError as e:
        print(json.dumps({"ok": False, "error": f"--player 不是合法 JSON: {e}"}, ensure_ascii=False))
        return
    r = publish(args.genes, name=args.name, visibility=args.visibility,
                frames=args.frames, smoke_frames=args.smoke_frames,
                player=player, require_runtime=args.require_runtime)
    print(json.dumps(r, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _cli()
