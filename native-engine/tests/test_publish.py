#!/usr/bin/env python3
"""P2 发布工位单测：一键封印+复核+冒烟+公开/私密索引。"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import capsule as C  # noqa: E402
import publish as P  # noqa: E402


class TestPublishStation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index_path = P.INDEX_PATH
        cls.index_before = cls.index_path.read_text(encoding="utf-8") if cls.index_path.exists() else None
        cls.names = ["pub_test_public", "pub_test_private"]
        cls.public = P.publish(["core.player", "core.collect", "core.hud"],
                               name="pub_test_public", visibility="public",
                               frames=120, smoke_frames=10)
        cls.private = P.publish(["core.player"], name="pub_test_private",
                                visibility="private", frames=120, smoke_frames=10)

    @classmethod
    def tearDownClass(cls):
        for name in cls.names:
            for suffix in (".capsule.json", ".publish.json"):
                p = C.CAPSULE_DIR / f"{name}{suffix}"
                if p.exists():
                    p.unlink()
        if cls.index_before is None:
            if cls.index_path.exists():
                cls.index_path.unlink()
        else:
            cls.index_path.write_text(cls.index_before, encoding="utf-8")

    def test_public_publish_produces_certificate(self):
        self.assertTrue(self.public["ok"], self.public)
        self.assertEqual(self.public["visibility"], "public")
        self.assertEqual(len(self.public["capsule_digest"]), 64)
        m = json.loads(Path(self.public["manifest_path"]).read_text(encoding="utf-8"))
        self.assertEqual(m["schema"], P.PUBLISH_SCHEMA)
        recomputed = C.sha256_obj({k: v for k, v in m.items() if k != "digest"})
        self.assertEqual(m["digest"], recomputed, "发布证书自身也要内容寻址")
        self.assertEqual(m["language"]["dialect"], "compatible")

    def test_published_capsule_still_verifies(self):
        c = C.load(self.public["capsule_path"])
        r = C.verify(c)
        self.assertTrue(r["ok"], r["errors"])
        self.assertEqual(r["language"]["capability_tier"], "core")

    def test_public_index_excludes_private(self):
        idx = json.loads(P.INDEX_PATH.read_text(encoding="utf-8"))
        names = [e["name"] for e in idx["public"]]
        self.assertIn("pub_test_public", names)
        self.assertNotIn("pub_test_private", names, "私密小巧思不进公开索引")
        self.assertGreaterEqual(idx["private_count"], 1)
        self.assertTrue(all("source" not in e for e in idx["public"]),
                        "公开索引不携带游戏源码，只带 digest/证书摘要")

    def test_player_runtime_smoke(self):
        smoke = self.public["runtime_smoke"]
        if smoke.get("skipped"):
            self.skipTest(smoke.get("next", "玩家运行时未编译"))
        self.assertTrue(smoke["ok"], smoke)
        self.assertEqual(smoke["frames"], 10)
        last = smoke["resource_last"]
        self.assertEqual(last["prints_len"], 0)
        self.assertEqual(last["events_len"], 0)
        self.assertEqual(last["errors_len"], 0)

    def test_bad_genes_rejected_before_publish(self):
        r = P.publish(["definitely-not-a-gene"], name="pub_test_bad", frames=120)
        self.assertFalse(r["ok"])
        self.assertEqual(r["stage"], "seal")
        self.assertFalse((C.CAPSULE_DIR / "pub_test_bad.publish.json").exists())


if __name__ == "__main__":
    unittest.main()
