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
            self.assertIn(f"pub mod {mod};", lib,
                          f"lib.rs 必须暴露 {mod}，否则模块不能独立 import")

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
            return set(re.findall(r"crate::([a-z_]+)", text))

        self.assertEqual(deps_of(ROOT / "src" / "math.rs"), set(),
                         "math 应零依赖（最底层）")
        self.assertEqual(deps_of(ROOT / "src" / "scene.rs"), set(),
                         "scene 应零依赖（纯数据）")
        renderer_deps = deps_of(ROOT / "src" / "renderer.rs")
        self.assertIn("math", renderer_deps)
        self.assertIn("scene", renderer_deps)
        self.assertNotIn("window", renderer_deps,
                         "renderer 不应依赖 window（窗口是更上层）")


if __name__ == "__main__":
    unittest.main()
