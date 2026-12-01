"""架构门禁：引擎核心模块必须在 lib 中，bin 只做 CLI 入口。

背景：此前 12 个渲染模块全在 main.rs（bin）里，lib.rs 只暴露 agx。
结果是渲染核心无法被独立编译检查、无法被测试/工具 import——
"模块可单独迭代"根本无从谈起。v4.7 把模块提到 lib，本测试钉住该边界。
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestModuleBoundaries(unittest.TestCase):
    def test_lib_exposes_engine_modules(self):
        lib = (ROOT / "src" / "lib.rs").read_text(encoding="utf-8")
        for mod in ("math", "scene", "geometry", "gltf", "particles",
                    "clusters", "renderer", "window", "agx"):
            self.assertIn(f"pub use engine_{mod} as {mod};", lib,
                          f"lib.rs 必须 re-export {mod}，否则模块不能从外部 import")

    def test_each_module_is_own_crate(self):
        """每个模块必须有独立 Cargo.toml —— 独立 crate 才能 cargo check -p。"""
        crates = ROOT / "crates"
        for mod in ("math", "scene", "geometry", "gltf", "particles",
                    "clusters", "renderer", "window", "agx", "adaptive",
                    "capabilities", "profiler", "raytracing"):
            d = crates / f"engine-{mod}"
            self.assertTrue((d / "Cargo.toml").exists(), f"缺 crate: engine-{mod}")
            self.assertTrue((d / "src" / "lib.rs").exists(), f"缺 lib.rs: engine-{mod}")

    def test_bin_does_not_declare_modules(self):
        main = (ROOT / "src" / "main.rs").read_text(encoding="utf-8")
        for mod in ("adaptive", "clusters", "geometry", "gltf", "math",
                    "particles", "profiler", "raytracing", "renderer", "scene", "window"):
            self.assertNotIn(f"mod {mod};", main,
                             f"main.rs 不应再声明 mod {mod}（应来自 lib）")

    def test_module_dependency_is_acyclic(self):
        """依赖必须单向：math/scene 零依赖，renderer 在顶层。"""
        def deps_of(path: Path) -> set[str]:
            text = path.read_text(encoding="utf-8")
            import re
            deps = set(re.findall(r"crate::([a-z_]+)::", text))
            deps |= {m.replace("engine_", "") for m in re.findall(r"engine_([a-z_]+)::", text)}
            return deps

        self.assertEqual(deps_of(ROOT / "crates" / "engine-math" / "src" / "lib.rs"), set(),
                         "math 应零依赖（最底层）")
        self.assertEqual(deps_of(ROOT / "crates" / "engine-scene" / "src" / "lib.rs"), set(),
                         "scene 应零依赖（纯数据）")
        renderer_deps = deps_of(ROOT / "crates" / "engine-renderer" / "src" / "lib.rs")
        self.assertIn("math", renderer_deps)
        self.assertIn("scene", renderer_deps)
        self.assertNotIn("window", renderer_deps,
                         "renderer 不应依赖 window（窗口是更上层）")

    def test_shader_copies_in_sync(self):
        """src/shaders（诊断 bin 用）与 renderer crate 内的副本必须一致。"""
        import hashlib
        old = ROOT / "src" / "shaders"
        new = ROOT / "crates" / "engine-renderer" / "src" / "shaders"
        if not old.exists() or not new.exists():
            self.skipTest("shader 目录不完整")
        for f in old.glob("*.wgsl"):
            twin = new / f.name
            if not twin.exists():
                continue
            h1 = hashlib.sha256(f.read_bytes()).hexdigest()
            h2 = hashlib.sha256(twin.read_bytes()).hexdigest()
            self.assertEqual(h1, h2, f"{f.name} 两处副本不同步——请同时更新")


if __name__ == "__main__":
    unittest.main()

    def test_shader_copies_in_sync(self):
        """src/shaders（诊断 bin 用）与 renderer crate 内的副本必须一致。"""
        import hashlib
        old = ROOT / "src" / "shaders"
        new = ROOT / "crates" / "engine-renderer" / "src" / "shaders"
        if not old.exists() or not new.exists():
            self.skipTest("shader 目录不完整")
        for f in old.glob("*.wgsl"):
            twin = new / f.name
            if not twin.exists():
                continue  # 诊断专用 shader 只在 src/shaders
            h1 = hashlib.sha256(f.read_bytes()).hexdigest()
            h2 = hashlib.sha256(twin.read_bytes()).hexdigest()
            self.assertEqual(h1, h2, f"{f.name} 两处副本不同步——请同时更新")
