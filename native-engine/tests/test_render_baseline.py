"""渲染像素回归：保证 pass 剪枝 / 重排后画面逐像素不变。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import render_baseline  # noqa: E402


@unittest.skipUnless(render_baseline.ENGINE.exists(), "未编译 release 引擎")
class TestRenderBaseline(unittest.TestCase):
    def test_all_scenes_match_baseline(self):
        import tempfile
        base = render_baseline.BASELINE
        if not base.exists():
            self.skipTest("无渲染基线")
        expected = __import__("json").loads(base.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as td:
            for name, time in render_baseline.CASES:
                with self.subTest(scene=name):
                    digest, stats = render_baseline.render(name, time, Path(td) / f"{name}.png")
                    self.assertIn(name, expected)
                    self.assertEqual(digest, expected[name]["sha256"],
                                     f"{name} 像素变化！基线 {expected[name]['sha256'][:16]} → {digest[:16]}")
                    self.assertEqual(stats.get("avg_luma"), expected[name]["stats"].get("avg_luma"))


if __name__ == "__main__":
    unittest.main()
