"""考题系统自身的测试：评分器必须能区分好答案和坏答案，否则考试没意义。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import grade_exam  # noqa: E402


class TestExamGrader(unittest.TestCase):
    def test_all_answers_submitted_and_pass(self):
        results = [grade_exam.grade_game(n, grade_exam.ANSWERS / f"{n}.agx")
                   for n in grade_exam.GAMES]
        self.assertEqual(len(results), len(grade_exam.GAMES))
        self.assertGreaterEqual(len(grade_exam.GAMES_3D), 3, "3D/FPS 考题至少 3 道")
        for r in results:
            self.assertEqual(r["grade"], "PASS", f"{r['game']} 未通过: {r}")

    def test_grader_rejects_broken_answer(self):
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td) / "bad.agx"
            bad.write_text("func _ready():\n    camera.distnace = 9\n", encoding="utf-8")
            r = grade_exam.grade_game("snake", bad)
            self.assertEqual(r["grade"], "FAIL")
            self.assertIn("编译", str(r["checks"][0]))

    def test_long_test_detects_both_failure_modes(self):
        """长测试必须有区分度：大场面偷懒（敌人不动）和长流程出错（状态重置）都要抓到。"""
        import re
        good = (grade_exam.ANSWERS / "siege.agx").read_text(encoding="utf-8")
        # 兼容两种答案写法：旧的手写 12 行，新的 for + enemy[i] 批量驱动。
        static = re.sub(r"    enemy\d+\.position\.y = .*\n", "", good)
        static = re.sub(r"    for i in range\(12\):\n        enemy\[i\]\.position\.y = .*\n", "", static)
        reset = good.replace("persist wave = 0", "var wave = 0").replace(
            "persist total_kills = 0", "var total_kills = 0")
        self.assertNotEqual(static, good)
        self.assertNotEqual(reset, good)
        with tempfile.TemporaryDirectory() as td:
            for label, bad, keyword in (("敌人静止", static, "大场面"),
                                        ("状态重置", reset, "跨波")):
                path = Path(td) / f"{label}.agx"
                path.write_text(bad, encoding="utf-8")
                r = grade_exam.grade_game("siege", path)
                self.assertNotEqual(r["grade"], "PASS", f"{label} 还满分 → 长测试无区分度")
                self.assertTrue(any(not c["ok"] and keyword in c["desc"] for c in r["checks"]),
                                f"{label} 没被对应断言抓到: {r['checks']}")

    def test_grader_accepts_brief_var_names_not_only_reference_suffix(self):
        """False Negative 守护：brief 声明的变量名（wave/total_kills）必须被接受，
        不能只认参考答案的 _out 后缀——否则答对也判崩（真实踩过）。"""
        r = {"trace": [{"vars": {"wave": 1.0, "total_kills": 12.0}},
                       {"vars": {"wave": 2.0, "total_kills": 24.0}}]}
        self.assertEqual(grade_exam.trace_var_any(r, "wave", "wave_out"), [1.0, 2.0])
        self.assertEqual(grade_exam.trace_var_any(r, "total_kills", "kills_out"), [12.0, 24.0])
        # 参考答案的 _out 后缀也要兼容
        r2 = {"trace": [{"vars": {"kills_out": 5.0}}]}
        self.assertEqual(grade_exam.trace_var_any(r2, "total_kills", "kills_out"), [5.0])
        self.assertEqual(grade_exam.trace_var_any(r2, "nonexistent"), [])

    def test_world_test_detects_all_four_failure_modes(self):
        """大世界架构题必须有区分度：预算失效/不卸载/LOD写死/不做精度策略
        四种典型错误都要被对应断言抓到，否则题目无意义。"""
        import re
        good = (grade_exam.ANSWERS / "planet_streaming.agx").read_text(encoding="utf-8")

        # 1) 预算失效：把预算改成无限大（超过 3 块也不拒）
        no_budget = good.replace("stream_capacity(3 * 4096)", "stream_capacity(0)")
        # 2) 不卸载：删掉 stream_unload 分支
        no_unload = re.sub(r"        elif stream_has\(id\) == 1:\n            stream_unload\(id\)\n", "", good)
        # 3) LOD 写死 0：两处 lod 公式都换成常量 0
        flat_lod = re.sub(r"var (lod0|lod) = clamp\(floor\(log2\(max\([^)]*\) / 4\)\), 0, 5\)",
                          r"var \1 = 0", good)
        # 4) 不做原点重定位：用真实星球半径量级 + 绝对坐标算误差（f32 明显丢精度）
        no_origin = good.replace("var R = 1000.0", "var R = 6371000.0")
        no_origin = no_origin.replace("var local_err = abs(local_x - f32(local_x))",
                                      "var local_err = abs(px - f32(px))")

        for label, bad in (("预算失效", no_budget), ("不卸载", no_unload),
                           ("LOD写死", flat_lod), ("无精度策略", no_origin)):
            self.assertNotEqual(bad, good, f"测试夹具失效：{label} 没替换到")
        with tempfile.TemporaryDirectory() as td:
            for label, bad, keyword in (
                ("预算失效", no_budget, "预算生效"),
                ("不卸载", no_unload, "卸载"),
                ("LOD写死", flat_lod, "LOD"),
                ("无精度策略", no_origin, "原点重定位"),
            ):
                path = Path(td) / f"{label}.agx"
                path.write_text(bad, encoding="utf-8")
                r = grade_exam.grade_game("planet_streaming", path)
                self.assertNotEqual(r["grade"], "PASS", f"{label} 还满分 → 大世界题无区分度")
                self.assertTrue(
                    any(not c["ok"] and keyword in c["desc"] for c in r["checks"]),
                    f"{label} 没被对应断言抓到: {[c['desc'] for c in r['checks'] if not c['ok']]}")

    def test_modular_test_detects_function_abuse(self):
        """模块化题必须有区分度：函数写错 / 不用函数手写内联都要被抓。"""
        import re
        good = (grade_exam.ANSWERS / "grid_neighbors.agx").read_text(encoding="utf-8")
        # 1) cell_id 函数写错（漏掉下划线）→ center_id 格式错
        bad_id = good.replace('return "c" + str(x) + "_" + str(y)', 'return "c" + str(x) + str(y)')
        # 2) 不用函数：把两处调用改成手写内联（源码里就没有 cell_id(...) 调用）
        inlined = re.sub(r'var id = cell_id\(nx, ny\)', 'var id = "c" + str(nx) + "_" + str(ny)', good)
        inlined = inlined.replace('var center_id = cell_id(gx, gy)',
                                  'var center_id = "c" + str(gx) + "_" + str(gy)')
        for label, bad in (("函数写错", bad_id), ("不用函数", inlined)):
            self.assertNotEqual(bad, good, f"测试夹具失效：{label} 没替换到")
        with tempfile.TemporaryDirectory() as td:
            for label, bad, keyword in (("函数写错", bad_id, "center_id"),
                                        ("不用函数", inlined, "调用了这两个函数")):
                path = Path(td) / f"{label}.agx"
                path.write_text(bad, encoding="utf-8")
                r = grade_exam.grade_game("grid_neighbors", path)
                self.assertNotEqual(r["grade"], "PASS", f"{label} 还满分 → 模块化题无区分度")
                self.assertTrue(any(not c["ok"] and keyword in c["desc"] for c in r["checks"]),
                                f"{label} 没被对应断言抓到: {[c['desc'] for c in r['checks'] if not c['ok']]}")

    def test_lru_test_detects_syntax_shortcuts(self):
        """v0.6 综合题必须有区分度：不用 break / 不用 += / 不淘汰 都要被抓。"""
        import re
        good = (grade_exam.ANSWERS / "lru_cache.agx").read_text(encoding="utf-8")
        no_break = good.replace("            break\n", "")
        no_compound = good.replace("hits += 1", "hits = hits + 1")
        no_erase = re.sub(r"            recent\.erase\(0\)\n", "", good)
        for label, bad in (("无break", no_break), ("无复合赋值", no_compound), ("无淘汰", no_erase)):
            self.assertNotEqual(bad, good, f"测试夹具失效：{label} 没替换到")
        with tempfile.TemporaryDirectory() as td:
            for label, bad, keyword in (("无break", no_break, "break"),
                                        ("无复合赋值", no_compound, "复合赋值"),
                                        ("无淘汰", no_erase, "容器方法")):
                path = Path(td) / f"{label}.agx"
                path.write_text(bad, encoding="utf-8")
                r = grade_exam.grade_game("lru_cache", path)
                self.assertNotEqual(r["grade"], "PASS", f"{label} 还满分 → LRU 题无区分度")
                self.assertTrue(any(not c["ok"] and keyword in c["desc"] for c in r["checks"]),
                                f"{label} 没被对应断言抓到: {[c['desc'] for c in r['checks'] if not c['ok']]}")

    def test_parser_test_detects_unsafe_access(self):
        """v0.7 题必须有区分度：不短路/不用 get/解析错 都要被抓。"""
        good = (grade_exam.ANSWERS / "tile_parser.agx").read_text(encoding="utf-8")
        # 1) 去掉短路：直接 d[tid] > 0 —— tid=9 时会崩
        no_short = good.replace("has(lod_table, tid) and lod_table[tid] > 0",
                                "lod_table[tid] > 0")
        # 2) 不用 get：直接 d[tid] —— tid=9 时崩
        no_get = good.replace('lod_table.get(tid, -1)', 'lod_table[tid]')
        # 3) 解析错：substr 起点写成 0（把 "tile:1" 整体当 id）
        bad_parse = good.replace('rec.substr(pos + 1, 8)', 'rec.substr(0, 8)')
        for label, bad in (("无短路", no_short), ("无get", no_get), ("解析错", bad_parse)):
            self.assertNotEqual(bad, good, f"测试夹具失效：{label} 没替换到")
        with tempfile.TemporaryDirectory() as td:
            for label, bad, keyword in (("无短路", no_short, "VM 能跑"),
                                        ("无get", no_get, "VM 能跑"),
                                        ("解析错", bad_parse, "字符串解析")):
                path = Path(td) / f"{label}.agx"
                path.write_text(bad, encoding="utf-8")
                r = grade_exam.grade_game("tile_parser", path)
                self.assertNotEqual(r["grade"], "PASS", f"{label} 还满分 → 解析题无区分度")
                self.assertTrue(any(not c["ok"] and keyword in c["desc"] for c in r["checks"]),
                                f"{label} 没被对应断言抓到: {[c['desc'] for c in r['checks'] if not c['ok']]}")

    def test_skill_state_detects_failure_modes(self):
        """v0.8 题必须有区分度：状态机写死 / 无 assert / 释放不遍历 都要被抓。"""
        import re
        good = (grade_exam.ANSWERS / "skill_state.agx").read_text(encoding="utf-8")
        no_match = re.sub(r"    match phase:\n(?:        .*\n|            .*\n)*?        _:\n            phase = 0\n", "    phase = 0\n", good)
        no_assert = good.replace("    assert(energy <= MAX_ENERGY)\n", "")
        no_foreach = re.sub(r"            for i in targets:\n                enemy\[i\]\.position\.y = .*\n", "", good)
        for label, bad in (("无match", no_match), ("无assert", no_assert), ("无遍历", no_foreach)):
            self.assertNotEqual(bad, good, f"测试夹具失效：{label} 没替换到")
        with tempfile.TemporaryDirectory() as td:
            for label, bad, keyword in (("无match", no_match, "VM 能跑"),
                                        ("无assert", no_assert, "assert"),
                                        ("无遍历", no_foreach, "释放")):
                path = Path(td) / f"{label}.agx"
                path.write_text(bad, encoding="utf-8")
                r = grade_exam.grade_game("skill_state", path)
                self.assertNotEqual(r["grade"], "PASS", f"{label} 还满分 → 状态机题无区分度")
                self.assertTrue(any(not c["ok"] and keyword in c["desc"] for c in r["checks"]),
                                f"{label} 没被对应断言抓到: {[c['desc'] for c in r['checks'] if not c['ok']]}")

    def test_event_ability_detects_failure_modes(self):
        """v0.9 题必须有区分度：无 signal / 幂写错 / 无 when / 无 timer 都要被抓。"""
        good = (grade_exam.ANSWERS / "event_ability.agx").read_text(encoding="utf-8")
        # 1) 去掉 signal 声明 → emit 未声明 → VM 报错
        no_signal = good.replace("signal cast\n", "")
        # 2) 幂写成乘法 → dmg = 3*2+2 = 8 ≠ 11
        no_power = good.replace("return base ** 2 + bonus", "return base * 2 + bonus")
        # 3) 去掉 when 守卫 → 静态检查挂
        no_when = good.replace("3 when energy >= 5:", "3:")
        # 4) 去掉 timer → cooling 断言挂
        no_timer = good.replace('timer("cooldown", 0.5)', 'inc("dummy")')
        for label, bad in (("无signal", no_signal), ("无幂", no_power),
                          ("无when", no_when), ("无timer", no_timer)):
            self.assertNotEqual(bad, good, f"测试夹具失效：{label} 没替换到")
        with tempfile.TemporaryDirectory() as td:
            for label, bad, keyword in (("无signal", no_signal, "VM 能跑"),
                                        ("无幂", no_power, "when 守卫选中"),
                                        ("无when", no_when, "when 守卫"),
                                        ("无timer", no_timer, "冷却定时器")):
                path = Path(td) / f"{label}.agx"
                path.write_text(bad, encoding="utf-8")
                r = grade_exam.grade_game("event_ability", path)
                self.assertNotEqual(r["grade"], "PASS", f"{label} 还满分 → 事件题无区分度")
                self.assertTrue(any(not c["ok"] and keyword in c["desc"] for c in r["checks"]),
                                f"{label} 没被对应断言抓到: {[c['desc'] for c in r['checks'] if not c['ok']]}")

    def test_robust_parser_detects_failure_modes(self):
        """v1.0 题必须有区分度：无类型注解 / 无 try / 无 as / 跳过逻辑错 都要被抓。"""
        good = (grade_exam.ANSWERS / "robust_parser.agx").read_text(encoding="utf-8")
        # 1) 去掉类型注解 → 静态检查挂
        no_type = good.replace('var clean: int = raw', 'var clean = raw')
        # 2) 去掉 try/except（把内容平铺）→ 字符串触发类型... 实际没注解就不报错，
        #    改用：去掉 try 但保留注解 → 未捕获类型错误 → VM 挂
        no_try = good.replace('        try:\n', '').replace('        except as e:\n', '')
        # 3) except 不绑定 as e → 静态检查挂（e 未定义会运行时报错，先挂静态）
        no_as = good.replace('except as e:', 'except:')
        # 4) 跳过逻辑写错：skipped 不累加 → 行为断言挂
        no_skip = good.replace('            skipped += 1', '            recovered = errmsg')
        for label, bad in (("无类型", no_type), ("无try", no_try),
                          ("无as", no_as), ("无跳过", no_skip)):
            self.assertNotEqual(bad, good, f"测试夹具失效：{label} 没替换到")
        with tempfile.TemporaryDirectory() as td:
            for label, bad, keyword in (("无类型", no_type, "VM 能跑"),
                                        ("无try", no_try, "VM 能跑"),
                                        ("无as", no_as, "VM 能跑"),
                                        ("无跳过", no_skip, "坏数据被跳过")):
                path = Path(td) / f"{label}.agx"
                path.write_text(bad, encoding="utf-8")
                r = grade_exam.grade_game("robust_parser", path)
                self.assertNotEqual(r["grade"], "PASS", f"{label} 还满分 → 健壮解析题无区分度")
                self.assertTrue(any(not c["ok"] and keyword in c["desc"] for c in r["checks"]),
                                f"{label} 没被对应断言抓到: {[c['desc'] for c in r['checks'] if not c['ok']]}")

    def test_grader_rejects_missing_answer(self):
        r = grade_exam.grade_game("snake", Path("/nonexistent/snake.agx"))
        self.assertEqual(r["grade"], "MISSING")

    def test_3d_grader_detects_missing_normalization(self):
        """3D 题必须有区分度：把追逐 AI 的向量归一化去掉，评分器要抓到。"""
        with tempfile.TemporaryDirectory() as td:
            good = (grade_exam.ANSWERS / "chase_ai.agx").read_text(encoding="utf-8")
            bad = good.replace("nx = dx / dist", "nx = dx").replace("nz = dz / dist", "nz = dz")
            self.assertNotEqual(bad, good, "测试夹具失效：没替换到归一化行")
            path = Path(td) / "chase_bad.agx"
            path.write_text(bad, encoding="utf-8")
            r = grade_exam.grade_game("chase_ai", path)
            self.assertNotEqual(r["grade"], "PASS", "去掉归一化还满分 → 题目无区分度")
            self.assertTrue(any(not c["ok"] and "归一化" in c["desc"] for c in r["checks"]))

    def test_grader_rejects_bad_visuals(self):
        """视觉题必须有区分度：画面不对（纯色/冷色/无主体/VM 不动）都要扣分。

        这道题评分器真渲染 PNG 看 STATS_JSON——测试确认它不是摆设：
        逻辑对了但画面错的答案拿不到满分。
        """
        good = (grade_exam.ANSWERS / "visual_composition.agx").read_text(encoding="utf-8")
        cases = [
            # (名字, 替换, 期望失败关键词)
            ("冷色主体",
             ('color=Vector3(1.0, 0.32, 0.08)', 'color=Vector3(0.1, 0.32, 1.0)'),
             "暖色"),
            ("无主体取景",
             ('frame_subject("hero")', 'camera.distance = 60\n    camera.height = 2'),
             ""),  # 不钉死检查点：mood 生效后画面分布变了，挂在任一画面检查都算抓到
            ("浓雾纯色",
             ('post.exposure = pulse', 'fog.density = 2.0'),
             ""),
            ("VM 不驱动相机",
             ('camera.yaw = 6 * t', 'camera.yaw = 0'),
             "camera.yaw"),
        ]
        with tempfile.TemporaryDirectory() as td:
            for label, (old, new), keyword in cases:
                with self.subTest(case=label):
                    self.assertIn(old, good, f"测试夹具失效：{label} 没替换到")
                    bad = good.replace(old, new)
                    path = Path(td) / f"bad_{abs(hash(label))}.agx"
                    path.write_text(bad, encoding="utf-8")
                    r = grade_exam.grade_game("visual_composition", path)
                    self.assertNotEqual(r["grade"], "PASS",
                                        f"{label} 还满分 → 画面评分无区分度")
                    self.assertTrue(
                        any(not c["ok"] and keyword in c["desc"] for c in r["checks"]),
                        f"{label} 应该挂在「{keyword}」检查点，实际失败: "
                        f"{[c['desc'] for c in r['checks'] if not c['ok']]}")

    def test_visual_metrics_ignores_auto_exposure(self):
        """自动曝光会抵消手动 exposure——画面评分必须用结构指标而非平均亮度。"""
        stats = {
            "avg_luma": 148.0, "color_bins": 20, "non_dark_ratio": 1.0,
            "grid_luma": [170, 170, 170, 160, 87, 160, 170, 170, 170],
            "dominant": [{"rgb": [160, 96, 96], "ratio": 0.3},
                         {"rgb": [160, 160, 224], "ratio": 0.5}],
        }
        m = grade_exam.visual_metrics(stats)
        self.assertGreaterEqual(m["center_contrast"], 65)
        self.assertEqual(m["color_bins"], 20)
        self.assertAlmostEqual(m["warm_ratio"], 0.3)
        # 平均亮度相近但结构不同 → 仍能区分
        stats2 = dict(stats, grid_luma=[150] * 9,
                      dominant=[{"rgb": [160, 160, 224], "ratio": 1.0}])
        m2 = grade_exam.visual_metrics(stats2)
        self.assertAlmostEqual(m2["avg_luma"], m["avg_luma"])
        self.assertLess(m2["center_contrast"], 1)
        self.assertEqual(m2["warm_ratio"], 0)

    def test_visual_thresholds_generalize_across_compositions(self):
        """阈值不能过拟合参考答案的单一构图——合理变体都要 PASS。

        审计发现：主体填满画面时中心-四角对比天然失效（contrast 只有 14），
        但暖色占比极高（0.998）——补偿判据让这类合理特写也通过。
        """
        good = (grade_exam.ANSWERS / "visual_composition.agx").read_text(encoding="utf-8")
        variants = [
            ("红色日落", [("color=Vector3(1.0, 0.32, 0.08)", "color=Vector3(1.0, 0.1, 0.05)")]),
            ("琥珀夜景", [("mood sunset", "mood night"),
                        ("color=Vector3(1.0, 0.32, 0.08)", "color=Vector3(1.0, 0.6, 0.1)")]),
            ("大特写", [("scale=Vector3(4, 4, 4)", "scale=Vector3(7, 7, 7)")]),
        ]
        with tempfile.TemporaryDirectory() as td:
            for label, subs in variants:
                with self.subTest(variant=label):
                    src = good
                    for old, new in subs:
                        self.assertIn(old, src, f"夹具失效：{label}")
                        src = src.replace(old, new)
                    p = Path(td) / f"var_{abs(hash(label))}.agx"
                    p.write_text(src, encoding="utf-8")
                    r = grade_exam.grade_game("visual_composition", p)
                    self.assertEqual(r["grade"], "PASS",
                                     f"合理变体「{label}」被误判: {r['grade']} "
                                     f"失败={[c['desc'] for c in r['checks'] if not c['ok']]}")

    def test_grader_rejects_static_motion_answer(self):
        """动态题必须有区分度：写死位置/只调曝光/运动幅度太小，都要扣分。"""
        good = (grade_exam.ANSWERS / "motion_capture.agx").read_text(encoding="utf-8")
        cases = [
            ("写死位置", ("mover.position.x = 6 * sin(t)", "mover.position.x = 3"), "position.x"),
            ("只调曝光假装动",
             ("mover.position.x = 6 * sin(t)", "post.exposure = 1.1 + sin(t)"), "position.x"),
            ("运动幅度太小",
             ("mover.position.x = 6 * sin(t)", "mover.position.x = 0.1 * sin(t)"), "幅度够大"),
            # 最阴险的一种：源码含 t 能过正则，但实体只在评分器公开的采样帧才动。
            # 只有隐藏帧交叉验证（画面层）能抓——这是防作弊的核心测试。
            ("只在采样帧动",
             ("mover.position.x = 6 * sin(t)",
              "if frame == 8:\n        mover.position.x = 6 * sin(t)\n    elif frame == 15:\n        mover.position.x = -6 * sin(t)\n    elif frame == 22:\n        mover.position.x = 3 * sin(t)\n    else:\n        mover.position.x = 0 * t"),
             "非采样帧"),
        ]
        with tempfile.TemporaryDirectory() as td:
            for label, (old, new), keyword in cases:
                with self.subTest(case=label):
                    self.assertIn(old, good, f"测试夹具失效：{label} 没替换到")
                    path = Path(td) / f"motion_{abs(hash(label))}.agx"
                    path.write_text(good.replace(old, new), encoding="utf-8")
                    r = grade_exam.grade_game("motion_capture", path)
                    self.assertNotEqual(r["grade"], "PASS",
                                        f"{label} 还满分 → 动态画面评分无区分度")
                    self.assertTrue(
                        any(not c["ok"] and keyword in c["desc"] for c in r["checks"]),
                        f"{label} 应挂在「{keyword}」，实际失败: "
                        f"{[c['desc'] for c in r['checks'] if not c['ok']]}")

    def test_cloth_gate_accepts_brief_naming(self):
        """v3.2 False Negative：评分器原来硬编码 id 前缀 node，但 brief 让考生用 p0~p15。
        评分器不能绑定私有命名约定——按 shape 识别质点，参考答案和裸考生答案都要过。"""
        bare = grade_exam.ROOT / "tests/game_exam/bare_answers/cloth_simulation.agx"
        for label, path in (("参考答案", grade_exam.ANSWERS / "cloth_simulation.agx"),
                            ("裸考生答案", bare)):
            with self.subTest(case=label):
                r = grade_exam.grade_game("cloth_simulation", path)
                self.assertEqual(r["grade"], "PASS",
                                 f"{label} 被误判: {[c['desc'] for c in r['checks'] if not c['ok']]}")

    def test_answers_have_no_dead_subject_metadata(self):
        """v3.4: subject 是写进 scene JSON 但渲染器不读的死元数据——
        题库里曾有 14 份残留 `subject eiffel-tower` 误导读者以为它在取景。
        真正取景靠 height + frame_subject。清掉后不允许再回来。"""
        import re
        bad = []
        for d in (grade_exam.ANSWERS,
                  grade_exam.ROOT / "tests/game_exam/bare_answers"):
            for p in sorted(d.glob("*.agx")):
                src = p.read_text(encoding="utf-8")
                if re.search(r"^\s*subject\s+\w+", src, re.M):
                    bad.append(str(p.name))
        self.assertEqual(bad, [],
                         f"答案里残留死元数据 subject（不驱动取景，只会误导）: {bad}")

    def test_exam_gallery_renders_all_games(self):
        """画面审计工具：全 20 题都能出图 + contact sheet + 清单（REPORT 第 50 节方法论）。"""
        import exam_gallery as gal
        with tempfile.TemporaryDirectory() as td:
            # 只测 2 题，避免测试套件跑满 20 次渲染
            for name in ("cloth_simulation", "sdf_raymarch"):
                agx = grade_exam.ANSWERS / f"{name}.agx"
                r = gal.render_one(agx, Path(td) / f"{name}.png", 10, 0.1)
                self.assertTrue(r.get("ok"), f"{name} 出图失败: {r}")
                self.assertTrue((Path(td) / f"{name}.png").exists())
                self.assertEqual(len(r["sha256"]), 16, "图片哈希应是 16 位短哈希")
            sheet = gal.contact_sheet(Path(td), sorted(Path(td).glob("*.png")))
            self.assertTrue(sheet.exists(), "contact sheet 应生成")

    def test_cloth_gate_rejects_floating_cloth(self):
        """v3.3 假阳性回归：原来只查「没穿球+有质点落下」，布悬在球上方也 PASS。
        出图才发现布根本没碰到球。现在要求至少 2 个质点贴近球面（<1.6）。"""
        good = (grade_exam.ANSWERS / "cloth_simulation.agx").read_text(encoding="utf-8")
        # 把球半径改回默认 0.8 —— 布会垂到球上方、贴不到球面，但依然「没穿球+落下」
        floating = good.replace("radius=1.2, color=", "color=", 1)
        self.assertNotEqual(floating, good, "测试夹具失效：没替换到球半径")
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "floating.agx"
            path.write_text(floating, encoding="utf-8")
            r = grade_exam.grade_game("cloth_simulation", path)
            self.assertNotEqual(r["grade"], "PASS", "悬空的布还满分 → 假阳性没修掉")
            self.assertTrue(any(not c["ok"] and "贴近球面" in c["desc"] for c in r["checks"]),
                            f"应挂在贴近球面检查: {[c['desc'] for c in r['checks'] if not c['ok']]}")

    def test_finale_detects_shortcuts(self):
        """压轴题必须有区分度：布料去约束/去碰撞，SDF 写死法线/固定步长都要挂。"""
        cases = [
            ("cloth_simulation", "cloth_simulation.agx",
             "无约束松弛", "for k in range(2):", "for k in range(0):", "约束"),
            ("cloth_simulation", "cloth_simulation.agx",
             "钉住点被松开", "if row > 0:\n                        pos[i] = pos[i] + dd2 * df2", "pos[i] = pos[i] + dd2 * df2", "钉住点"),
            ("sdf_raymarch", "sdf_raymarch.agx",
             "写死法线", "var n = normalize(Vector3(dx, dy, dz))", "var n = Vector3(1, 0, 0)", "法线"),
            ("sdf_raymarch", "sdf_raymarch.agx",
             "SDF 返回常数", "var d = min(min(length(p - ca) - 1.0, length(p - cb) - 0.8), p.y)", "var d = 0.5", "步长自适应"),
        ]
        with tempfile.TemporaryDirectory() as td:
            for game, fname, label, old, new, keyword in cases:
                with self.subTest(case=label):
                    good = (grade_exam.ANSWERS / fname).read_text(encoding="utf-8")
                    self.assertIn(old, good, f"测试夹具失效：{label} 没替换到")
                    path = Path(td) / f"bad_{abs(hash(label))}.agx"
                    path.write_text(good.replace(old, new, 1), encoding="utf-8")
                    r = grade_exam.grade_game(game, path)
                    self.assertNotEqual(r["grade"], "PASS",
                                        f"{label} 还满分 → 压轴题 {game} 无区分度")
                    self.assertTrue(
                        any(not c["ok"] and keyword in c["desc"] for c in r["checks"]),
                        f"{label} 应挂在「{keyword}」，实际失败: "
                        f"{[c['desc'] for c in r['checks'] if not c['ok']]}")


if __name__ == "__main__":
    unittest.main()
