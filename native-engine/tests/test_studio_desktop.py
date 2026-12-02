"""Rust 桌面端 studio（egui）：用户明确要求前端用 Rust 而非浏览器/Electron。

本项目已有 crates/studio（eframe/egui 三栏，12MB 单文件），之前被绕过做了浏览器 HTML——
本轮回归正途。测试钉住本轮修的三个真 bug：
1) root() 用了 CARGO_MANIFEST_DIR（crates/studio），拼 target/release/agxc 找不到 → CLI 编译失败
2) preview 错误分支对空 stdout 做 [..200] 切片 → panic
3) SYSTEM_PROMPT 要教 AI 用新物理函数（overlap/fall_y/landed/dist）

轻量：源码静态检查 + CLI 冒烟（mock 模式，不调 LLM）。
"""
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STUDIO = ROOT / "crates/studio/src/studio_tasks.rs"
BIN = ROOT / "target/release/studio"


class TestStudioSource(unittest.TestCase):
    def test_root_goes_up_two_levels(self):
        s = STUDIO.read_text(encoding="utf-8")
        self.assertIn('parent().and_then(|p| p.parent())', s,
                      "root() 必须从 crates/studio 回到 workspace 根，否则找不到 agxc")

    def test_preview_error_safe_truncate(self):
        s = STUDIO.read_text(encoding="utf-8")
        self.assertIn("chars().take(200)", s)
        self.assertNotIn("&o.stdout)[..200]", s, "空 stdout 切片会 panic")

    def test_prompt_teaches_physics(self):
        s = STUDIO.read_text(encoding="utf-8")
        for fn in ("overlap", "dist", "fall_y", "landed"):
            self.assertIn(fn, s, f"SYSTEM_PROMPT 没教 AI 用 {fn}")


@unittest.skipUnless(BIN.exists(), "studio 未编译")
class TestStudioCLI(unittest.TestCase):
    def test_mock_pipeline(self):
        """mock 模式完整跑：生成→编译→VM→预览，不调 LLM。"""
        r = subprocess.run(
            [str(BIN), "--cli", "--prompt", "测试游戏", "--name", "test_cli",
             "--provider", "mock", "--frames", "5"],
            capture_output=True, text=True, cwd=str(ROOT), timeout=120,
        )
        self.assertEqual(r.returncode, 0, r.stdout[-500:] + r.stderr[-500:])
        self.assertIn("✓ 编译通过", r.stdout)
        self.assertIn("✓ VM 跑通", r.stdout)
        self.assertIn("✓ 预览", r.stdout)
        self.assertNotIn("panicked", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
