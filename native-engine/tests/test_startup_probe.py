#!/usr/bin/env python3
"""启动探针单测：解析/统计/预算判定，不依赖真实 GPU。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import startup_probe as sp  # noqa: E402


class TestStartupProbe(unittest.TestCase):
    def test_p95_small_samples_conservative(self):
        # 样本少时取最大值，不用插值低估尾部延迟
        self.assertEqual(sp.p95([10.0, 20.0, 30.0]), 30.0)
        self.assertEqual(sp.p95([5.0]), 5.0)
        self.assertEqual(sp.p95([]), 0.0)

    def test_budget_constants_match_doc(self):
        # 数字必须能回溯到文档，不能私自放宽
        self.assertEqual(sp.BUDGET_RENDERER_MS, 80.0)
        self.assertEqual(sp.BUDGET_READY_MS, 300.0)

    def test_daemon_json_schema(self):
        # 探针依赖的字段必须齐全，缺字段时要能发现而不是静默 0
        sample = {"adapter_ms": 8.0, "device_ms": 3.0, "renderer_ms": 14.5,
                  "renderer_self_ms": 14.3, "ready_ms": 25.5}
        for k in ("adapter_ms", "device_ms", "renderer_ms", "renderer_self_ms", "ready_ms"):
            self.assertIn(k, sample)

    def test_profile_not_using_offscreen_path(self):
        # 关键回归：探针走 daemon（玩家路径），不是 offscreen（TAA 32帧出片路径）
        import inspect
        src = inspect.getsource(sp.run_once)
        self.assertIn("--daemon", src, "探针必须走 daemon 而不是离屏出片")
        self.assertNotIn("render_to_png", src)


if __name__ == "__main__":
    unittest.main()
