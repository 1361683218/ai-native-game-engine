"""engine_health 源码新鲜度门禁（AI 迭代摩擦消除）。

背景：此前 health 只查二进制"存在"，AI 改完 Rust 忘重编时 health 仍报就绪，
渲染的是旧代码且无报错。现在检测 src/**/*.rs / *.wgsl / Cargo.toml 的 mtime，
发现源码比二进制新就明确提示重编。本测试钉住该行为。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import mcp_server  # noqa: E402


@unittest.skipUnless(mcp_server.RENDER_BIN.exists(), "未编译 release 引擎")
class TestEngineHealthFreshness(unittest.TestCase):
    def test_health_has_stale_field(self):
        r = mcp_server.handle_tool("engine_health", {})
        self.assertIn("stale", r, "health 必须暴露 stale 字段")
        self.assertIsInstance(r["stale"], bool)

    def test_release_fresh_check_present(self):
        r = mcp_server.handle_tool("engine_health", {})
        names = [c["name"] for c in r["checks"]]
        self.assertIn("release_fresh", names, "缺少源码新鲜度检查")

    def test_touch_source_marks_stale(self):
        """touch 一个源码文件后 health 必须报 stale，并给出重编提示。"""
        probe = ROOT / "src" / "health_probe_tmp.rs"
        try:
            probe.write_text("// health freshness probe\n", encoding="utf-8")
            r = mcp_server.handle_tool("engine_health", {})
            self.assertTrue(r["stale"], "源码更新后必须报 stale")
            fresh = next(c for c in r["checks"] if c["name"] == "release_fresh")
            self.assertFalse(fresh["ok"])
            self.assertEqual(fresh["fix"], "cargo build --release")
            self.assertIn("cargo build --release", r["next"])
        finally:
            probe.unlink(missing_ok=True)

    def test_stale_clears_after_probe_removed(self):
        probe = ROOT / "src" / "health_probe_tmp.rs"
        try:
            probe.write_text("// probe\n", encoding="utf-8")
            self.assertTrue(mcp_server.handle_tool("engine_health", {})["stale"])
        finally:
            probe.unlink(missing_ok=True)
        self.assertFalse(mcp_server.handle_tool("engine_health", {})["stale"],
                         "探针删除后应恢复非 stale")


if __name__ == "__main__":
    unittest.main()
