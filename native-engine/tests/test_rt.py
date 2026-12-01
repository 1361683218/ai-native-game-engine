"""v4.0/v4.1 硬件光追（ray query）运行时门禁。

现有测试只静态检查 shader 源码——若有人改坏 RT limits（max_blas_* 默认 0）
或 buffer 缺 BLAS_INPUT usage，8/8 门禁照样全绿，但 RT 实际运行时 panic。
本测试跑真实引擎，钉住：
  1. 支持 RT 的 GPU：建树成功（RT_BLAS_JSON）+ 出图无 panic
  2. AGX_NO_RT=1：优雅回退（ray_query=false，无建树，出图成功）
  3. RT 阴影开启时画面哈希稳定（钉住 v4.1 的 BRDF 集成效果）
"""
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "target" / "release" / "native-engine"
RT_SCENE = ROOT / "scenes" / "rt_shadow_demo.json"


def run_render(scene: Path, out: Path, no_rt: bool = False) -> tuple[subprocess.CompletedProcess, dict]:
    env = os.environ.copy()
    if no_rt:
        env["AGX_NO_RT"] = "1"
    else:
        env.pop("AGX_NO_RT", None)
    r = subprocess.run([str(ENGINE), str(out), str(scene), "1.0"],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    logs = {}
    for line in r.stdout.splitlines():
        for key in ("GPU_CAPS_JSON:", "RT_ENABLED_JSON:", "RT_BLAS_JSON:"):
            if line.startswith(key):
                try:
                    logs[key[:-1]] = json.loads(line.split(key, 1)[1])
                except json.JSONDecodeError:
                    pass
    return r, logs


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


@unittest.skipUnless(ENGINE.exists(), "未编译 release 引擎")
class TestRayTracingRuntime(unittest.TestCase):
    def _rt_available(self) -> bool:
        if not RT_SCENE.exists():
            self.skipTest("无 RT 演示场景")
        with tempfile.TemporaryDirectory() as td:
            _, logs = run_render(RT_SCENE, Path(td) / "probe.png")
        return logs.get("RT_ENABLED_JSON", {}).get("ray_query", False)

    def test_rt_builds_acceleration_structure_when_supported(self):
        """支持 RT 时必须建树成功——钉住 limits / BLAS_INPUT usage / 新版 WGSL API。"""
        if not self._rt_available():
            self.skipTest("当前 GPU 不支持 ray query")
        with tempfile.TemporaryDirectory() as td:
            r, logs = run_render(RT_SCENE, Path(td) / "rt.png")
            self.assertEqual(r.returncode, 0,
                             f"RT 渲染失败（RT limits/usage 回归？）: {r.stderr[-600:]}")
            blas = logs.get("RT_BLAS_JSON")
            self.assertIsNotNone(blas, "支持 RT 却没建加速结构")
            self.assertGreater(blas["instances"], 0, "BLAS geometry 为空")
            self.assertGreater(blas["triangles"], 0, "BLAS 没有三角形")
            self.assertTrue((Path(td) / "rt.png").exists(), "RT 场景没出图")

    def test_no_rt_env_falls_back_cleanly(self):
        """AGX_NO_RT=1 必须优雅回退：ray_query=false、不建树、仍能出图。"""
        with tempfile.TemporaryDirectory() as td:
            r, logs = run_render(RT_SCENE, Path(td) / "fallback.png", no_rt=True)
            self.assertEqual(r.returncode, 0, f"RT 关闭时渲染失败: {r.stderr[-600:]}")
            self.assertFalse(logs.get("RT_ENABLED_JSON", {}).get("ray_query", True),
                             "AGX_NO_RT=1 应报 ray_query=false")
            self.assertNotIn("RT_BLAS_JSON", logs, "RT 关闭时不应建加速结构")
            self.assertTrue((Path(td) / "fallback.png").exists())

    def test_rt_shadow_output_is_stable(self):
        """RT 阴影开启时画面哈希稳定——钉住 v4.1 的 'min 合成' 语义。"""
        if not self._rt_available():
            self.skipTest("当前 GPU 不支持 ray query")
        with tempfile.TemporaryDirectory() as td:
            r, _ = run_render(RT_SCENE, Path(td) / "stable.png")
            self.assertEqual(r.returncode, 0, f"RT 渲染失败: {r.stderr[-600:]}")
            digest = sha(Path(td) / "stable.png")
            self.assertEqual(len(digest), 16)
            # 与固定基线对比（若基线存在）——防止 RT 阴影合成方式被改回"替换"（丢投影）
            baseline = ROOT / "tests" / "rt_shadow_baseline.json"
            if baseline.exists():
                expected = json.loads(baseline.read_text())["sha256"]
                self.assertEqual(digest, expected,
                                 f"RT 阴影画面变化！基线 {expected} → {digest}")


if __name__ == "__main__":
    unittest.main()
