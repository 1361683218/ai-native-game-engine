"""v7.6 三大子系统（RHI / 音频 / 网络）的 AI 层契约。

Rust crate 各有自己的 #[cfg(test)]；这里测"AI 能不能用"：
- audio_library / audio_mix MCP 工具（AI 查询+自检音效）
- AGX audio_play / net_send 进 events
- RHI 后端解析与 AGX_BACKEND 环境变量（通过 native-engine 输出的 JSON）
- 工具数/schema 一致

轻量：不跑全量、不长时渲染。
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import mcp_server as m  # noqa: E402

AGXC = ROOT / "target/release/agxc"
BIN = ROOT / "target/release/native-engine"

AUDIO_AGX = '''scene "audio-test":
    quality draft
func _ready():
    add_entity("player", "cube", Vector3(0,1,0))
func _update(dt):
    if input_space == 1:
        audio_play("coin")
'''

NET_AGX = '''scene "net-test":
    quality draft
func _ready():
    add_entity("player", "cube", Vector3(0,1,0))
func _update(dt):
    persist seq = 0
    seq = seq + 1
    net_send(seq)
'''


def run_vm(src: str, held: str = "") -> dict:
    # agxc --vm 要文件路径，用临时文件
    import tempfile
    with tempfile.NamedTemporaryFile("w", suffix=".agx", delete=False) as f:
        f.write(src); path = f.name
    cmd = [str(AGXC), "--vm", path, "--frames", "3", "--dt", "0.033"]
    if held:
        cmd += ["--input", held]
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=str(ROOT), timeout=30)
    return json.loads(r.stdout)


class TestAudioTools(unittest.TestCase):
    def test_library_lists_sfx(self):
        r = m.handle_tool("audio_library", {})
        self.assertTrue(r.get("ok"))
        self.assertGreaterEqual(r.get("count", 0), 8)
        self.assertIn("coin", r.get("short_names", []))

    def test_mix_exports_wav(self):
        r = m.handle_tool("audio_mix", {"events": [{"sound": "coin"}], "duration": 0.5})
        self.assertTrue(r.get("ok"), str(r)[:200])
        p = Path(r["wav"])
        self.assertTrue(p.exists())
        self.assertEqual(p.read_bytes()[:4], b"RIFF")


@unittest.skipUnless(AGXC.exists(), "agxc 未编译")
class TestAGXEvents(unittest.TestCase):
    def test_audio_play_emits_event(self):
        d = run_vm(AUDIO_AGX, held="space")
        self.assertTrue(d.get("ok"), str(d)[:200])
        ev = [e for f in d["trace"] for e in f.get("events", []) if e.get("event") == "audio_play"]
        self.assertTrue(ev, "audio_play 应进 events")
        self.assertEqual(ev[0]["sound"], "coin")

    def test_net_send_emits_event(self):
        d = run_vm(NET_AGX)
        self.assertTrue(d.get("ok"), str(d)[:200])
        ev = [e for f in d["trace"] for e in f.get("events", []) if e.get("event") == "net_send"]
        self.assertTrue(ev, "net_send 应进 events")
        self.assertEqual(ev[0]["seq"], 1)


@unittest.skipUnless(BIN.exists(), "engine 未编译")
class TestRHI(unittest.TestCase):
    def test_backend_default_and_explicit(self):
        scene = ROOT / "scenes/demo.json"
        if not scene.exists():
            self.skipTest("无 demo 场景")
        for env in ({}, {"AGX_BACKEND": "metal"}):
            e = dict(os.environ); e.update(env)
            r = subprocess.run([str(BIN), "/tmp/rhi_test.png", str(scene), "1.0"],
                               capture_output=True, text=True, cwd=str(ROOT), env=e, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout[-300:] + r.stderr[-300:])
            self.assertIn("RHI_BACKEND_JSON", r.stdout)


class TestToolRegistry(unittest.TestCase):
    def test_subsystem_tools_registered(self):
        names = {t["name"] for t in m.TOOLS}
        self.assertIn("audio_library", names)
        self.assertIn("audio_mix", names)
        self.assertIn("gpu_capabilities", names)


if __name__ == "__main__":
    unittest.main()
