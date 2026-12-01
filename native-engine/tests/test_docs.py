"""文档代码块自检测试 —— 防止 AGX_LANG.md 的示例与编译器实现脱节。

背景：A/B 测试实测发现"文档写 target_height=33 但实现只收位置参数"，
AI 照文档抄必踩。文档中的 gdscript 代码块必须能真实编译。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import check_docs  # noqa: E402


class TestDocCodeBlocks(unittest.TestCase):
    def test_agx_lang_examples_compile(self):
        results = check_docs.check_doc(ROOT / "agx" / "AGX_LANG.md")
        code_blocks = [r for r in results if r["status"] in ("pass", "FAIL")]
        self.assertGreater(len(code_blocks), 0, "文档里应该有 gdscript 代码块")
        failures = [r for r in code_blocks if r["status"] == "FAIL"]
        self.assertEqual(failures, [], f"文档代码块编译失败: {failures}")

    def test_self_check_catches_lying_doc(self):
        """自检工具本身要能抓到撒谎的文档，否则是摆设"""
        import tempfile
        bad = '''```gdscript
scene "x":
    mood night
func _ready():
    camera.distnace = 9.0
```
'''
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False) as f:
            f.write(bad)
            p = Path(f.name)
        try:
            results = check_docs.check_doc(p)
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["status"], "FAIL")
            self.assertIn("distnace", results[0]["error"])
        finally:
            p.unlink()

    def test_snippet_wrapping(self):
        """代码片段（无 scene/func）要能包成完整程序编译"""
        snippet = "camera.distance = 9.0\nfog.density = 0.01\n"
        wrapped = check_docs.wrap_snippet(snippet)
        self.assertIn("func _ready():", wrapped)
        self.assertIn("    camera.distance", wrapped)


if __name__ == "__main__":
    unittest.main()
