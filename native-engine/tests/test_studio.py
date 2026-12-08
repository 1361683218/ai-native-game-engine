"""AI Game Studio 桌面/CLI 入口回归测试。

验证产品愿景的骨架：输入描述 → AI 生成 → 编译 → VM → 预览 全流程能跑通。
"""
import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STUDIO = ROOT / "target" / "release" / "studio"
WORK = ROOT / "studio" / "work"


@unittest.skipUnless(STUDIO.exists(), "未编译 studio 二进制")
class TestStudioCLI(unittest.TestCase):
    def test_cli_full_flow(self):
        r = subprocess.run(
            [str(STUDIO), "--cli", "--prompt", "一个测试游戏", "--name", "test-flow", "--provider", "mock"],
            cwd=ROOT, capture_output=True, text=True, timeout=180,
        )
        self.assertEqual(r.returncode, 0, r.stdout[-500:] + r.stderr[-500:])
        for marker in ("[1/4] AI 生成", "[2/4] 编译检查", "✓ 编译通过",
                       "[3/4] VM 逻辑验证", "✓ VM 跑通", "[4/4] 渲染预览", "✓ 预览"):
            self.assertIn(marker, r.stdout, f"缺少步骤: {marker}\n{r.stdout}")
        # 过程可见：每个阶段都带耗时，用户不再只看到黑盒"处理中"。
        import re
        steps = re.findall(r"✓ (生成|编译|VM 验证|渲染预览|写入源码) \(\d+ms\)", r.stdout)
        self.assertGreaterEqual(len(steps), 3, f"步骤时间线缺失: {r.stdout}")
        self.assertTrue((WORK / "test-flow.agx").exists())
        self.assertTrue((WORK / "preview.png").exists())

    def test_cli_generated_game_is_playable(self):
        # CLI 生成的游戏要有真实玩法：按 D 移动并得分（mock 用 collector 模板）
        src = WORK / "test-flow.agx"
        if not src.exists():
            self.skipTest("先跑 test_cli_full_flow")
        agxc = ROOT / "target" / "release" / "agxc"
        r = subprocess.run([str(agxc), "--vm", str(src), "--frames", "10",
                            "--dt", "0.1", "--input", "d"],
                           cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout[-300:])
        d = json.loads(r.stdout)
        self.assertTrue(d["ok"])
        self.assertGreater(d["trace"][-1]["vars"].get("score", 0), 0,
                           "生成的游戏按 D 应能得分")

    def test_contracts_select_synonyms(self):
        """契约库：换说法也要选中对应 Pattern（漏选会导致评审查不到按键一致性）。"""
        r = subprocess.run([str(STUDIO), "--contracts-check"], cwd=ROOT,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("按空格重开 → restart-key", r.stdout)
        self.assertIn("失败 0", r.stdout)

    def test_cli_requires_prompt(self):
        r = subprocess.run([str(STUDIO), "--cli"], cwd=ROOT, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--prompt", r.stderr + r.stdout)


if __name__ == "__main__":
    unittest.main()
