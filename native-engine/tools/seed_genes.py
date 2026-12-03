#!/usr/bin/env python3
"""生成并发布 4 个种子基因到公共库——社区冷启动的第一批样本。

用法：python3 tools/seed_genes.py [--force]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import gene as G  # noqa: E402


SEEDS = [
    {
        "schema": "agx-gene/1", "id": "core.player", "name": "WASD 玩家方块",
        "description": "蓝色玩家方块，WASD 移动，暴露 player 实体与 px/pz 坐标",
        "author": "core", "tags": ["player", "input", "movement"], "license": "MIT",
        "contract": {
            "provides": {"entities": ["player"], "vars": ["px", "pz"], "events": []},
            "requires": {"entities": [], "vars": [],
                         "inputs": ["input_w", "input_a", "input_s", "input_d"]},
            "forbids": {},
        },
        "source": {
            "scene": "    quality draft\n    height 8",
            "ready": '    add_entity("player", "cube", Vector3(0, 0.6, 0), color=Vector3(0.1, 0.3, 0.95))\n'
                     '    camera.distance = 24\n    camera.height = 18\n'
                     '    camera.target_y = 0\n    sky.time_of_day = 12',
            "update": '    persist px = 0\n    persist pz = 0\n'
                      '    var mx = input_d - input_a\n    var mz = input_s - input_w\n'
                      '    px = player.position.x + mx * dt * 7\n'
                      '    pz = player.position.z + mz * dt * 7\n'
                      '    player.position.x = px\n    player.position.z = pz',
        },
    },
    {
        "schema": "agx-gene/1", "id": "core.collect", "name": "宝石收集计分",
        "description": "三颗绿色宝石，玩家靠近就得分并瞬移；依赖 player 与 px/pz",
        "author": "core", "tags": ["collect", "score", "progression"], "license": "MIT",
        "contract": {
            "provides": {"entities": ["gem1", "gem2", "gem3"], "vars": ["score"],
                         "events": ["collect"]},
            "requires": {"entities": ["player"], "vars": ["px", "pz"], "inputs": []},
            "forbids": {},
        },
        "source": {
            "scene": "",
            "ready": '    add_entity("gem1", "sphere", Vector3(4, 0.6, 0), color=Vector3(0.1, 0.9, 0.25))\n'
                     '    add_entity("gem2", "sphere", Vector3(0, 0.6, 5), color=Vector3(0.1, 0.9, 0.25))\n'
                     '    add_entity("gem3", "sphere", Vector3(-4, 0.6, -3), color=Vector3(0.1, 0.9, 0.25))',
            "update": '    persist score = 0\n'
                      '    var spots = [4, 0, 0, 5, -4, -3, 3, 3, -3, 3, 3, -3, -3, -3, 0, 0]\n'
                      '    var idx = (score * 2) % 16\n'
                      '    var d1x = px - gem1.position.x\n    var d1z = pz - gem1.position.z\n'
                      '    if sqrt(d1x * d1x + d1z * d1z) < 1.3:\n'
                      '        score = score + 1\n        gem1.position.x = spots[idx]\n        gem1.position.z = spots[idx + 1]\n'
                      '    var d2x = px - gem2.position.x\n    var d2z = pz - gem2.position.z\n'
                      '    if sqrt(d2x * d2x + d2z * d2z) < 1.3:\n'
                      '        score = score + 1\n        gem2.position.x = spots[idx]\n        gem2.position.z = spots[idx + 1]\n'
                      '    var d3x = px - gem3.position.x\n    var d3z = pz - gem3.position.z\n'
                      '    if sqrt(d3x * d3x + d3z * d3z) < 1.3:\n'
                      '        score = score + 1\n        gem3.position.x = spots[idx]\n        gem3.position.z = spots[idx + 1]',
        },
    },
    {
        "schema": "agx-gene/1", "id": "core.hud", "name": "HUD 分数显示",
        "description": "屏幕左上显示 SCORE；依赖 score 变量",
        "author": "core", "tags": ["hud", "feedback"], "license": "MIT",
        "contract": {
            "provides": {"entities": [], "vars": [], "events": []},
            "requires": {"entities": [], "vars": ["score"], "inputs": []},
            "forbids": {},
        },
        "source": {
            "scene": "", "ready": "",
            "update": '    hud_text("score", "SCORE " + str(score), 0.02, 0.02)',
        },
    },
    {
        "schema": "agx-gene/1", "id": "core.chaser", "name": "追踪敌人",
        "description": "红色敌人朝玩家移动，碰到玩家扣分；依赖 player 与 px/pz/score",
        "author": "core", "tags": ["enemy", "chase", "hazard"], "license": "MIT",
        "contract": {
            "provides": {"entities": ["chaser"], "vars": ["chaser_hp"], "events": ["hit"]},
            "requires": {"entities": ["player"], "vars": ["px", "pz", "score"], "inputs": []},
            "forbids": {},
        },
        "source": {
            "scene": "",
            "ready": '    add_entity("chaser", "cube", Vector3(8, 0.6, 8), '
                     'scale=Vector3(0.8, 0.8, 0.8), color=Vector3(0.9, 0.15, 0.1))',
            "update": '    persist chaser_hp = 3\n'
                      '    var cdx = px - chaser.position.x\n    var cdz = pz - chaser.position.z\n'
                      '    var clen = sqrt(cdx * cdx + cdz * cdz)\n'
                      '    if clen > 0.5:\n'
                      '        chaser.position.x = chaser.position.x + (cdx / clen) * dt * 2.5\n'
                      '        chaser.position.z = chaser.position.z + (cdz / clen) * dt * 2.5\n'
                      '    else:\n        score = score - 1',
        },
    },
]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="已存在则覆盖")
    args = parser.parse_args()
    lib = G.GeneLibrary()
    for gene in SEEDS:
        if args.force:
            result = lib.overwrite(gene)
        else:
            result = lib.publish(gene)
        cert = result.get("certificate", {})
        print(f"{gene['id']:16s} ok={result['ok']} stage={result.get('stage', '-')} "
              f"fitness={cert.get('fitness')} verdict={cert.get('verdict')} "
              f"err={str(cert.get('error', ''))[:100]}")


if __name__ == "__main__":
    main()
