#!/usr/bin/env python3
"""玩法表达力边界：用现有原语能否写出旧答案标注"做不到"的复杂玩法。

测试三个经典"语言做不到"声明：
A) 真实堆叠（旧答案：只能覆盖最近一次）
B) 网格占用 + 消行（旧答案：persist数组不可写——已证伪）
C) 蛇式增长（旧答案：长度固定3段，无法增长）

不是评分考试——是探天花板：能做到就报实现，做不到就报第一处阻塞点。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import boundary_probe as bp

# A) 真实堆叠：实体池 + 落定计分
STACK = '''scene "stack":
    quality draft
func _ready():
    for i in range(12):
        add_entity("stack"+str(i), "cube", Vector3(0,-100,0))
    add_entity("piece", "cube", Vector3(0,6,0))
func _update(dt):
    persist landed = 0
    if input_d == 1:
        piece.position.x = piece.position.x + 4*dt
    if piece.position.y > 1:
        piece.position.y = piece.position.y - 4*dt
    if piece.position.y <= 1:
        pool_spawn("stack", piece.position.x, 1 + landed, 0)
        landed = landed + 1
        piece.position.x = 0
        piece.position.y = 6
'''

# B) 网格占用 + 消行：persist 数组写
GRID = '''scene "grid":
    quality draft
func _ready():
    add_entity("p","cube",Vector3(0,1,0))
func _update(dt):
    persist row = [0,0,0,0,0,0,0,0,0]
    persist cleared = 0
    if input_d == 1:
        row[0] = 1
    if input_a == 1:
        row[1] = 1
    var full = 0
    for i in range(9):
        full = full + row[i]
    if full == 9:
        cleared = cleared + 1
        row = [0,0,0,0,0,0,0,0,0]
'''

# C) 蛇式增长：实体池逐段激活 + persist 数组存网格
SNAKE = '''scene "snake":
    quality draft
func _ready():
    random_seed(42)
    for i in range(16):
        add_entity("body"+str(i), "cube", Vector3(0,-100,0))
    add_entity("head", "cube", Vector3(0,1,0))
    add_entity("food", "sphere", Vector3(4,1,0))
func _update(dt):
    persist length = 1
    persist score = 0
    if input_d == 1:
        head.position.x = head.position.x + 5*dt
    if input_a == 1:
        head.position.x = head.position.x - 5*dt
    if overlap("head","food") == 1:
        pool_spawn("body", head.position.x, 1, head.position.z)
        length = length + 1
        score = score + 10
        audio_play("coin")
        food.position.x = rand_range(-6, 6)
'''

# D) 完整俄罗斯方块：网格 + 堆叠 + 判定（最复杂）
TETRIS_FULL = '''scene "tetris-full":
    quality draft
func _ready():
    random_seed(7)
    for i in range(20):
        add_entity("stack"+str(i), "cube", Vector3(0,-100,0))
    for i in range(4):
        add_entity("piece"+str(i), "cube", Vector3(0,6,0))
    add_entity("floor","plane",Vector3(0,0,0),scale=Vector3(12,1,8))
func _update(dt):
    persist score = 0
    persist landed = 0
    persist shape = 0
    if input_d == 1:
        move_all("piece", 4*dt, 0, 0)
    if input_a == 1:
        move_all("piece", -4*dt, 0, 0)
    if input_space == 1:
        move_all("piece", 0, -5*dt, 0)
    if piece0.position.y <= 1:
        for i in range(4):
            pool_spawn("stack", piece0.position.x + i, 1 + landed, 0)
        landed = landed + 1
        score = score + 10
        audio_play("coin")
        move_all("piece", 0, 10, 0)
        shape = rand_int(0, 3)
'''

TESTS = [("A 真实堆叠", STACK), ("B 网格消行", GRID),
         ("C 蛇式增长", SNAKE), ("D 完整俄罗斯方块", TETRIS_FULL)]


def main():
    print("=== 玩法表达力边界 ===")
    for name, src in TESTS:
        r = bp.run(src, 150, held="d,space", timeout=60)
        status = "OK" if r.get("ok") else "FAIL"
        print(f"\n[{name}] {status} {r.get('elapsed','')}s")
        if not r.get("ok"):
            print(f"  阻塞点: {r.get('error','')[:200]}")
            print(f"  阶段: {r.get('stage','')}")
        else:
            tr = r.get("trace", [])
            if tr:
                v = tr[-1].get("vars", {})
                keys = {k: v[k] for k in ("landed", "score", "cleared", "length", "shape")
                        if k in v}
                print(f"  状态: {keys}")
                ents = r.get("scene", {}).get("entities", [])
                active = [e for e in ents if e["position"][1] > -50 and
                          (e["id"].startswith("stack") or e["id"].startswith("body"))]
                print(f"  激活实体: {len(active)}")


if __name__ == "__main__":
    main()
