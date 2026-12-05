#!/usr/bin/env python3
"""路线图债门禁单测：抓过时待办、放行已划掉与历史叙事。"""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import check_roadmap as R  # noqa: E402


class TestCheckRoadmap(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._caps = R.capabilities()
        self.assertTrue(self._caps, "能力清单应可用")

    def tearDown(self):
        self._tmp.cleanup()

    def _doc(self, text: str) -> Path:
        p = Path(self._tmp.name) / "roadmap.md"
        p.write_text(text, encoding="utf-8")
        return p

    def test_flags_stale_todo(self):
        doc = self._doc("# 路线\n\n## 后续\n\n- 解构赋值还没做，下一步实现\n")
        hits = R.check(doc, self._caps)
        self.assertTrue(hits)
        self.assertEqual(hits[0]["capability"], "destructuring")
        self.assertIn("还没做", hits[0]["text"])

    def test_allows_struck_through_and_history(self):
        doc = self._doc(
            "# 路线\n\n## 后续\n\n"
            "- ~~解构赋值~~ 已补完\n"
            "- ~~lambda 已完成~~\n\n"
            "## 暂缓与后续兑现（历史叙事）\n\n"
            "- **lambda / 真闭包（已兑现）**：原判断是做不到\n"
        )
        self.assertEqual(R.check(doc, self._caps), [])

    def test_todo_heading_variants(self):
        for heading in ("## 后续", "### 仍规划", "## 待办", "## 下一步"):
            with self.subTest(heading=heading):
                doc = self._doc(f"# 路线\n\n{heading}\n\n- 方言协商还没做\n")
                hits = R.check(doc, self._caps)
                self.assertTrue(hits, f"{heading} 下的过时声明应被抓到")

    def test_real_docs_are_clean(self):
        for rel in ("docs/language_positioning.md", "docs/native_syntax_migration.md"):
            with self.subTest(doc=rel):
                self.assertEqual(R.check(ROOT / rel, self._caps), [],
                                 f"{rel} 不该有过时待办声明")


if __name__ == "__main__":
    unittest.main()
