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


class TestBundlePaths(unittest.TestCase):
    """打包后的路径适配：bundle 里 CARGO_MANIFEST_DIR 指向不存在的编译机路径。"""

    def test_script_exists(self):
        p = ROOT / "tools/package_studio_mac.sh"
        self.assertTrue(p.exists(), "要有 Studio.app 打包脚本")
        s = p.read_text()
        self.assertIn("package_studio_mac", s) or self.assertIn("Contents/Resources", s)
        self.assertIn("hdiutil create", s)
        self.assertIn("codesign", s)

    def test_studio_has_bundle_detection(self):
        s = STUDIO.read_text(encoding="utf-8")
        self.assertIn("Info.plist", s, "要检测 .app bundle")
        self.assertIn("Contents/Resources", s)
        self.assertIn("Library/Application Support", s, "bundle 下工作目录要可写")
        self.assertIn("Resources/bin", s)

    @unittest.skipUnless((ROOT / "dist/AIGameStudio.dmg").exists(), "dmg 未打包")
    def test_bundle_structure(self):
        app = ROOT / "dist/AIGameStudio.app/Contents"
        self.assertTrue((app / "MacOS/studio").exists())
        self.assertTrue((app / "Resources/bin/native-engine").exists())
        self.assertTrue((app / "Resources/bin/agxc").exists())
        self.assertTrue((app / "Resources/assets/sfx/gm_coin.wav").exists())
        self.assertTrue((app / "Info.plist").exists())

    @unittest.skipUnless((ROOT / "dist/AIGameStudio.app/Contents/MacOS/studio").exists(), "app 未打包")
    def test_bundle_cli_runs(self):
        import subprocess
        r = subprocess.run(
            [str(ROOT / "dist/AIGameStudio.app/Contents/MacOS/studio"),
             "--cli", "--prompt", "打包冒烟", "--name", "bundle_smoke",
             "--provider", "mock", "--frames", "2"],
            capture_output=True, text=True, cwd="/tmp", timeout=120,
        )
        self.assertEqual(r.returncode, 0, r.stdout[-400:] + r.stderr[-400:])
        self.assertIn("✓ 编译通过", r.stdout)
        self.assertIn("✓ VM 跑通", r.stdout)
        self.assertIn("✓ 预览", r.stdout)
