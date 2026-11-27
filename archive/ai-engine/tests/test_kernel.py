"""L0 内核回归测试。

运行: python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

# 让测试能 import engine 包
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.engine import Engine  # noqa: E402
from engine.tools import TOOL_SCHEMAS, call_tool  # noqa: E402
from engine.verify import (  # noqa: E402
    run_assertions,
    scripted_bot,
    verify_golden,
)


INPUTS = [
    {"right": True},
    {"right": True},
    {"right": True, "jump": True},
    {"right": True},
    {"jump": True},
    {"left": True},
] * 40


class TestDeterminism(unittest.TestCase):
    def test_same_seed_same_inputs_same_hash(self):
        a, b = Engine(seed=42), Engine(seed=42)
        a.run_inputs(iter(INPUTS))
        b.run_inputs(iter(INPUTS))
        self.assertEqual(a.state_hash, b.state_hash)
        self.assertEqual(a.export(), b.export())

    def test_different_seeds_different_hash(self):
        a, b = Engine(seed=1), Engine(seed=2)
        self.assertNotEqual(a.state_hash, b.state_hash)

    def test_hash_stable_across_calls(self):
        engine = Engine(seed=7)
        first = engine.state_hash
        engine.export()
        engine.export()
        self.assertEqual(first, engine.state_hash)

    def test_export_is_json_serializable(self):
        import json

        engine = Engine(seed=3)
        engine.run(30, lambda _: {"right": True})
        json.dumps(engine.export())


class TestTools(unittest.TestCase):
    def test_all_tools_have_schema(self):
        names = {s["name"] for s in TOOL_SCHEMAS}
        self.assertEqual(
            names,
            {
                "reset", "step", "query", "spawn", "get_state", "get_status",
                "render", "render_ansi", "generate_level", "load_level", "evaluate_levels", "optimize_level",
            },
        )

    def test_reset_is_deterministic(self):
        e = Engine(seed=1)
        r1 = call_tool(e, "reset", {"seed": 99})
        h1 = r1["state_hash"]
        call_tool(e, "step", {"ticks": 10, "inputs": {"right": True}})
        r2 = call_tool(e, "reset", {"seed": 99})
        self.assertEqual(h1, r2["state_hash"])

    def test_query_platforms(self):
        e = Engine(seed=5)
        result = call_tool(e, "query", {"kind": "platform"})
        self.assertTrue(result["ok"])
        self.assertGreater(result["count"], 0)

    def test_query_fields_filter(self):
        e = Engine(seed=5)
        result = call_tool(e, "query", {"kind": "player", "fields": ["kind", "x"]})
        self.assertIn("x", result["entities"][0])
        self.assertNotIn("vx", result["entities"][0])

    def test_spawn_changes_hash(self):
        e = Engine(seed=5)
        before = e.state_hash
        result = call_tool(e, "spawn", {"kind": "coin", "components": {"x": 100, "y": 100}})
        self.assertTrue(result["ok"])
        self.assertNotEqual(before, e.state_hash)

    def test_unknown_tool_returns_error(self):
        e = Engine(seed=5)
        result = call_tool(e, "no_such_tool", {})
        self.assertFalse(result["ok"])
        self.assertIn("available", result)

    def test_bad_arguments_do_not_crash(self):
        e = Engine(seed=5)
        result = call_tool(e, "spawn", {"kind": 123, "components": "bad"})
        self.assertFalse(result["ok"])


class TestVerification(unittest.TestCase):
    def test_assertions_pass_on_fresh_world(self):
        e = Engine(seed=1)
        results = run_assertions(e)
        self.assertTrue(all(r["passed"] for r in results), results)

    def test_golden_creates_then_matches(self):
        e = Engine(seed=1)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "golden.json"
            first = verify_golden(e, path)
            second = verify_golden(e, path)
            self.assertTrue(first["created"])
            self.assertFalse(second["created"])
            self.assertTrue(second["ok"])

    def test_golden_detects_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "golden.json"
            verify_golden(Engine(seed=1), path)
            other = Engine(seed=1)
            other.run(50, lambda _: {"right": True})
            result = verify_golden(other, path)
            self.assertFalse(result["ok"])
            self.assertIn("expected", result)

    def test_render_is_pure_and_well_formed(self):
        from engine.render import render

        e = Engine(seed=1)
        before = e.state_hash
        frame = render(e.world)
        self.assertEqual(e.state_hash, before, "渲染不应修改状态")
        lines = frame.split("\n")
        self.assertEqual(len(lines), 24)
        self.assertTrue(all(len(line) == 80 for line in lines))
        self.assertIn("@", frame)
        self.assertIn("G", frame)
        self.assertIn("#", frame)

    def test_render_tool_returns_ascii(self):
        e = Engine(seed=1)
        result = call_tool(e, "render", {})
        self.assertTrue(result["ok"])
        self.assertIn("@", result["ascii"])

    def test_bot_can_complete_level(self):
        e = Engine(seed=1)
        result = scripted_bot(e)
        self.assertTrue(result["ok"], f"bot 未通关: {result}")


if __name__ == "__main__":
    unittest.main()
