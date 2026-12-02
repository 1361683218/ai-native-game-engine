"""协程 yield_wait 端到端门禁（轻量，单文件可跑）。

钉住：
  1. yield_wait(sec) 真挂起——挂起期间后续语句不执行
  2. 到期后从下一句恢复（不是从函数头重跑）
  3. 一次性脚本跑完不再重复执行
  4. AI 能查到该能力（capabilities 声明）

Rust 层的 3 个单测在 crates/engine-agx/src/lib.rs；这里测 MCP 工具链路。
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import mcp_server  # noqa: E402

SRC = '''scene "yield-demo":
    mood day
func _update(dt):
    print("start")
    yield_wait(0.5)
    print("after-half-second")
'''


class TestYieldCoroutine(unittest.TestCase):
    def test_mcp_reports_capability(self):
        caps = mcp_server.handle_tool("agx_capabilities", {})
        text = str(caps)
        self.assertIn("yield_wait", text)

    def test_yield_timing_via_mcp(self):
        r = mcp_server.handle_tool("run_agx_vm", {"source": SRC, "frames": 8, "dt": 0.1})
        self.assertTrue(r["ok"], str(r)[:300])
        trace = r["trace"]
        # frame 1..5（t=0.1..0.5）：只有 start；yield_wait 在第 1 帧执行，到期 t≈0.6
        for f in trace[:5]:
            self.assertIn("start", f["prints"])
            self.assertNotIn("after-half-second", f["prints"],
                             f"frame {f['frame']} t={f['time']} 不应有恢复后的输出")
        # frame 6 起：恢复，出现 after-half-second
        self.assertIn("after-half-second", trace[5]["prints"], "到期后应恢复")
        # 恢复只发生一次：prints 累积数组长度不再增长（没有重头跑）
        self.assertEqual(len(trace[7]["prints"]), len(trace[5]["prints"]),
                         "协程结束后不应重复打印")


if __name__ == "__main__":
    unittest.main()
