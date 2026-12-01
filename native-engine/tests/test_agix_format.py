"""AGIX 格式声明测试 —— .agix 不是 JSON 换后缀，验证格式本身站得住。

覆盖：
  - 格式声明注入（保存/编译时自动补 agix 字段）
  - 严格校验（缺声明 / 版本不认识 / 声明与结构冲突）
  - 按声明路由 v1/v2（不再猜结构）
  - 落盘文件格式自声明 + 读取校验
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import agix_format  # noqa: E402
import agix_store  # noqa: E402
from scene_spec import compile_auto  # noqa: E402
from spec_v2 import compile_v2  # noqa: E402


V1 = {"name": "t", "subject": "eiffel-tower",
      "intent": {"mood": "夜景", "shot": "特写", "height": 33}}
V2 = {"name": "story", "base": {"subject": "eiffel-tower"},
      "variants": {"night": {"extends": "base", "intent": {"mood": "夜景"}}}}


class TestAgixDeclaration(unittest.TestCase):
    def test_version_of_and_infer(self):
        self.assertEqual(agix_format.version_of({"agix": "2"}), "2")
        self.assertIsNone(agix_format.version_of(V1))
        self.assertEqual(agix_format.infer_version(V1), "1")
        self.assertEqual(agix_format.infer_version(V2), "2")

    def test_ensure_injects_declaration_without_mutating(self):
        out = agix_format.ensure(V1)
        self.assertEqual(out["agix"], "1")
        self.assertNotIn("agix", V1, "ensure 不能改入参")
        self.assertEqual(agix_format.ensure(V2)["agix"], "2")

    def test_validate_rejects_missing_declaration_when_required(self):
        r = agix_format.validate(V1, require=True)
        self.assertFalse(r["ok"])
        self.assertIn("缺格式声明", r["error"])
        self.assertIn("next", r)

        r2 = agix_format.validate(V1, require=False)
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["version"], "1")

    def test_validate_rejects_unknown_version(self):
        bad = {"agix": "9", **V1}
        r = agix_format.validate(bad, require=True)
        self.assertFalse(r["ok"])
        self.assertIn("不认识的版本", r["error"])

    def test_validate_rejects_declaration_shape_conflict(self):
        # 声明 1 却是多维结构
        r = agix_format.validate({"agix": "1", **V2}, require=True)
        self.assertFalse(r["ok"])
        self.assertIn("与内容不符", r["error"])
        # 声明 2 却是单意图结构
        r2 = agix_format.validate({"agix": "2", **V1}, require=True)
        self.assertFalse(r2["ok"])
        self.assertIn("与内容不符", r2["error"])

    def test_valid_declarations_pass(self):
        self.assertTrue(agix_format.validate({"agix": "1", **V1})["ok"])
        self.assertTrue(agix_format.validate({"agix": "2", **V2})["ok"])


class TestCompileRouting(unittest.TestCase):
    def test_compile_auto_routes_by_declaration(self):
        r1 = compile_auto({"agix": "1", **V1})
        self.assertIn("resolved", r1, "v1 编译结果应有 resolved")  # v1 不带 version 键
        self.assertNotIn("variants", r1)
        r2 = compile_auto({"agix": "2", **V2})
        self.assertEqual(r2["version"], 2)
        self.assertIn("variants", r2)

    def test_compile_auto_accepts_bare_spec(self):
        # AI 直接传对象、未落盘：按结构补声明，不强制手写
        self.assertIn("resolved", compile_auto(V1))
        self.assertEqual(compile_auto(V2)["version"], 2)

    def test_compile_auto_rejects_conflict(self):
        with self.assertRaises(ValueError) as ctx:
            compile_auto({"agix": "1", **V2})
        self.assertIn("与内容不符", str(ctx.exception))


class TestStoreFormat(unittest.TestCase):
    def test_save_injects_declaration_into_file(self):
        with tempfile.TemporaryDirectory() as td:
            old = agix_store.AGIX_DIR
            agix_store.AGIX_DIR = Path(td)
            try:
                saved = agix_store.save_agix("decl-test", V1)
                self.assertTrue(saved["ok"])
                on_disk = json.loads((Path(td) / "decl-test.agix").read_text(encoding="utf-8"))
                self.assertEqual(on_disk["agix"], "1", "落盘文件必须自声明")
                self.assertEqual(saved["suffix"], ".agix")
            finally:
                agix_store.AGIX_DIR = old

    def test_load_rejects_file_without_declaration(self):
        with tempfile.TemporaryDirectory() as td:
            old = agix_store.AGIX_DIR
            agix_store.AGIX_DIR = Path(td)
            try:
                (Path(td) / "naked.agix").write_text(json.dumps(V1), encoding="utf-8")
                loaded = agix_store.load_agix("naked")
                self.assertFalse(loaded["ok"])
                self.assertIn("不是合法 agix 格式", loaded["error"])
                self.assertIn("next", loaded)
            finally:
                agix_store.AGIX_DIR = old

    def test_load_accepts_declared_file_and_reports_version(self):
        with tempfile.TemporaryDirectory() as td:
            old = agix_store.AGIX_DIR
            agix_store.AGIX_DIR = Path(td)
            try:
                (Path(td) / "ok.agix").write_text(
                    json.dumps({"agix": "1", **V1}), encoding="utf-8")
                loaded = agix_store.load_agix("ok")
                self.assertTrue(loaded["ok"])
                self.assertEqual(loaded["agix_version"], "1")
            finally:
                agix_store.AGIX_DIR = old

    def test_validate_agix_rejects_missing_declaration(self):
        r = agix_store.validate_agix(V1)
        self.assertFalse(r["ok"])
        self.assertIn("缺格式声明", r["error"])
        r2 = agix_store.validate_agix({"agix": "1", **V1})
        self.assertTrue(r2["ok"])

    def test_examples_are_valid_declared_files(self):
        for name, want in (("night-tower", "1"), ("tower-story", "2")):
            r = agix_store.load_agix(name)
            self.assertTrue(r["ok"], r.get("error"))
            self.assertEqual(r["agix_version"], want)


if __name__ == "__main__":
    unittest.main()
