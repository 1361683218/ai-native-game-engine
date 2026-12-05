"""Native Engine MCP 工具层回归测试。

验证 AI 通过结构化工具完成闭环：
  查能力 → 建场景 → 加实体 → 校验 → 渲染（像素诊断）→ 状态回溯
"""
import base64
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "tools" / "mcp_server.py"
sys.path.insert(0, str(ROOT / "tools"))
from mcp_server import diagnose  # noqa: E402
from scene_model import blank_scene, new_entity  # noqa: E402


def run_requests(requests: list[dict]) -> list[dict]:
    """把一批 JSON-RPC 请求喂给 MCP server，返回响应。"""
    payload = "\n".join(json.dumps(r) for r in requests) + "\n"
    proc = subprocess.run(
        [sys.executable, str(SERVER)], input=payload,
        capture_output=True, text=True, cwd=ROOT, timeout=120,
    )
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def tool_result(resp: dict) -> dict:
    return json.loads(resp["result"]["content"][0]["text"])


def req(rid: int, name: str, args: dict | None = None) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "method": "tools/call",
            "params": {"name": name, "arguments": args or {}}}


class TestMCPProtocol(unittest.TestCase):
    def test_tools_list_group_and_brief_save_context(self):
        """stdio 体验：默认响应保持标准 MCP；分组/摘要让 AI 按需加载，不必每次吞全量 schema。"""
        responses = run_requests([
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {"group": "workflow"}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list",
             "params": {"group": "workflow", "brief": True}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {"group": "nope"}},
        ])
        default, grouped, brief, bad = responses
        # 默认路径零元数据——标准客户端行为完全不变。
        self.assertNotIn("group", default["result"])
        self.assertIn("inputSchema", default["result"]["tools"][0])
        # 分组：只返回该组工具，带组清单供 AI 继续探索。
        names = [t["name"] for t in grouped["result"]["tools"]]
        self.assertEqual(names, ["workstation", "pipeline", "longtask"])
        self.assertIn("groups", grouped["result"])
        # 摘要：砍掉 inputSchema，体积必须显著小于分组完整响应。
        self.assertNotIn("inputSchema", brief["result"]["tools"][0])
        self.assertLess(len(json.dumps(brief["result"])), len(json.dumps(grouped["result"])))
        # 未知组：错误里列出可用组，AI 一跳自愈。
        self.assertIn("可用", bad["error"]["message"])

    def test_initialize_and_tools_list(self):
        responses = run_requests([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ])
        self.assertEqual(len(responses), 2)
        info = responses[0]["result"]["serverInfo"]
        self.assertEqual(info["name"], "native-game-engine")
        tools = responses[1]["result"]["tools"]
        names = [t["name"] for t in tools]
        self.assertEqual(len(tools), 84)  # 75 + capsule*3（P0b）+ player_runtime（P1）+ publish_game（P2）+ workstation（P3）+ community（P4）+ pipeline（P5）+ longtask（MEA 长任务）
        for expected in ("compile_agx", "load_agx", "validate_agx", "run_agx_scripts", "agx_capabilities", "run_agx_vm",
                         "new_scene", "add_entity", "add_model", "add_light", "patch_scene",
                         "undo", "scene_templates", "load_template", "fog_presets", "apply_fog_preset",
                         "sky_presets", "apply_sky_preset", "particle_presets",
                         "apply_particle_preset", "add_particles",
                         "render", "validate", "package"):
            self.assertIn(expected, names)


    def test_fog_preset_apply_and_undo(self):
        results = [tool_result(r) for r in run_requests([
            req(1, "fog_presets"),
            req(2, "load_template", {"name": "shrine"}),
            req(3, "apply_fog_preset", {"name": "god_rays"}),
            req(4, "scene_state"),
            req(5, "undo"),
            req(6, "scene_state"),
        ])]
        self.assertEqual([p["name"] for p in results[0]["presets"]],
                         ["none", "morning_mist", "god_rays", "night_fog", "deep_forest"])
        self.assertEqual(results[2]["preset"], "god_rays")
        self.assertEqual(results[3]["scene"]["fog"]["density"], 0.022)
        self.assertEqual(results[3]["scene"]["fog"]["scatter_g"], 0.75)
        self.assertTrue(results[4]["ok"])
        self.assertEqual(results[5]["scene"]["fog"]["density"], 0.018)

    def test_fog_diagnosis_suggests_reduction(self):
        # 雾浓 + 主体对比低 → suggested_patch 应给降密度 + 推远起雾
        d = diagnose({"avg_luma": 160, "color_bins": 12,
                      "grid_luma": [160]*9, "tone": [0.1, 0.7, 0.2], "dominant": []},
                     {"fog": {"density": 0.08, "start": 0.0}})
        sets = d.get("suggested_patch", {}).get("set", {})
        self.assertLess(sets.get("fog.density", 1), 0.08)
        self.assertGreater(sets.get("fog.start", 0), 0)

    def test_prompts_protocol(self):
        responses = run_requests([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "prompts/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "prompts/get", "params": {"name": "iterate_scene"}},
        ])
        self.assertIn("prompts", responses[0]["result"]["capabilities"])
        self.assertEqual(len(responses[1]["result"]["prompts"]), 4)  # +guided_game（AI 主动问的引导协议）
        text = responses[2]["result"]["messages"][0]["content"]["text"]
        self.assertIn("preview", text)
        self.assertIn("undo", text)

    def test_unknown_method(self):
        responses = run_requests([{"jsonrpc": "2.0", "id": 1, "method": "no_such_method"}])
        self.assertIn("error", responses[0])


class TestTools(unittest.TestCase):
    def test_capabilities(self):
        r = tool_result(run_requests([req(1, "list_capabilities")])[0])
        self.assertTrue(r["ok"])
        self.assertEqual(r["shapes"], ["plane", "cube", "sphere", "cylinder", "cone", "torus"])
        self.assertIn("fog.density", r["scene_fields"])
        self.assertIn("shrine", r["templates"])
        self.assertIn("post.ao_intensity", r["scene_fields"])
        self.assertIn("post.dof_enabled", r["scene_fields"])
        self.assertIn("camera.yaw", r["scene_fields"])
        self.assertIn("post.sky_horizon", r["scene_fields"])
        self.assertIn("damaged-helmet", [m["name"] for m in r["models"]])
        self.assertIn("scifi-helmet", [m["name"] for m in r["models"]])
        self.assertIn("eiffel-tower", [m["name"] for m in r["models"]])
        self.assertEqual(r["max_entities"], 96)
        self.assertTrue(r["workflow"], "应给 AI 工作流引导")
        self.assertIn("camera_recipes", r)
        self.assertIn("camera.distance", r["camera_recipes"]["model_closeup"])
        self.assertEqual(len(r["diagnosis_fields"]), 4)

    def test_scene_build_flow(self):
        """从零建场景 → 加实体 → 校验 → 状态回溯。"""
        responses = run_requests([
            req(1, "new_scene", {"name": "flow-test", "preset": "sunset"}),
            req(2, "set_scene", {"key": "camera.distance", "value": 18.0}),
            req(3, "add_entity", {"id": "c1", "shape": "cube", "position": [-2, 1, 0]}),
            req(4, "add_entity", {"id": "orb", "shape": "sphere", "color": [0.3, 0.9, 1.0], "emissive": 5.0}),
            req(5, "validate"),
            req(6, "scene_state"),
        ])
        results = [tool_result(r) for r in responses]
        self.assertTrue(results[0]["ok"])
        self.assertEqual(results[0]["scene"]["name"], "flow-test")
        self.assertEqual(results[1]["scene"]["camera"]["distance"], 18.0)
        self.assertEqual(results[3]["count"], 3)  # ground + c1 + orb
        self.assertTrue(results[4]["passed"], results[4].get("problems"))
        self.assertEqual(len(results[5]["scene"]["entities"]), 3)

    def test_validation_catches_bad_input(self):
        responses = run_requests([
            req(1, "new_scene", {"name": "bad"}),
            req(2, "add_entity", {"id": "x", "shape": "dragon"}),   # 未知形状
            req(3, "set_scene", {"key": "camera.nope", "value": 1}),  # 未知字段
            req(4, "add_entity", {"id": "ground"}),  # 重复 id（默认已含 ground）
        ])
        r2, r3, r4 = (tool_result(r) for r in responses[1:4])
        self.assertFalse(r2["ok"])
        self.assertFalse(r3["ok"])
        self.assertFalse(r4["ok"])

    def test_remove_entity(self):
        results = [tool_result(r) for r in run_requests([
            req(1, "new_scene", {"name": "rm"}),
            req(2, "remove_entity", {"id": "ground"}),
            req(3, "scene_state"),
        ])]
        self.assertTrue(results[1]["ok"])
        self.assertEqual(results[1]["count"], 0)
        self.assertEqual(len(results[2]["scene"]["entities"]), 0)

    def test_add_model(self):
        results = [tool_result(r) for r in run_requests([
            req(1, "new_scene", {"name": "model-flow"}),
            req(2, "add_model", {"id": "helmet", "model": "damaged-helmet", "position": [0, 1, 0]}),
            req(3, "scene_state"),
        ])]
        self.assertTrue(results[1]["ok"])
        ent = results[1]["entity"]
        self.assertTrue(ent["model"].endswith("DamagedHelmet.gltf"))
        self.assertEqual(ent["rotation"], [90.0, 0.0, 0.0], "应自动转正坐标系")
        self.assertEqual(results[2]["scene"]["entities"][1]["id"], "helmet")

    def test_add_landmark_model(self):
        """AI 一句 add_model 加载地标：名字解析 + 1:10 自动缩放 + 路径存在。"""
        results = [tool_result(r) for r in run_requests([
            req(1, "new_scene", {"name": "landmark-flow"}),
            req(2, "add_model", {"id": "tower", "model": "eiffel-tower", "position": [0, 0, 0]}),
            req(3, "scene_state"),
        ])]
        self.assertTrue(results[1]["ok"])
        ent = results[1]["entity"]
        self.assertTrue(ent["model"].endswith("eiffel-light.glb"))
        self.assertEqual(ent["scale"], [0.1, 0.1, 0.1])
        self.assertTrue((ROOT / ent["model"]).exists(), "原始 GLB 必须存在（引擎原生支持）")

    def test_asset_info_drives_scale(self):
        """AI 查陌生资产尺寸 → 自己算缩放 → add_model，不靠人肉常量。"""
        results = [tool_result(r) for r in run_requests([
            req(1, "asset_info", {"path": "assets/models/EiffelTower/eiffel-light.glb",
                                  "target_height": 33.0}),
            req(2, "asset_info", {"path": "eiffel-tower", "target_height": 33.0}),
            req(3, "add_model", {"id": "glb-tower",
                                 "model": "assets/models/EiffelTower/eiffel-light.glb",
                                 "scale": [0.1, 0.1, 0.1]}),
            req(4, "asset_info", {"path": "assets/models/Nope.glb"}),
        ])]
        self.assertTrue(results[0]["ok"])
        self.assertEqual(results[0]["format"], "glb")
        self.assertAlmostEqual(results[0]["height"], 329.5284, places=3)
        self.assertEqual(results[0]["triangles"], 19251)
        self.assertEqual(results[0]["embedded_images"], 2)
        self.assertAlmostEqual(results[0]["suggested_scale"], 0.100143, places=5)
        self.assertTrue(results[1]["ok"])
        self.assertEqual(results[1]["registered_name"], "eiffel-tower")
        self.assertTrue(results[2]["ok"], "add_model 应接受 .glb 路径")
        self.assertFalse(results[3]["ok"], "不存在的资产应被拒绝")

    def test_inspect_model_detects_bad_ai_asset(self):
        """模型体检：坏 Tripo 样例要判 incompatible，好资产 compatible。"""
        results = [tool_result(r) for r in run_requests([
            req(1, "inspect_model", {"path": "assets/models/BadTripoSample/bad-tripo.glb",
                                     "render_check": False}),
            req(2, "inspect_model", {"path": "assets/models/EiffelTower/eiffel-light.glb",
                                     "render_check": False}),
            req(3, "inspect_model", {"path": "assets/models/NoSuch.glb"}),
        ])]
        bad = results[0]
        self.assertEqual(bad["verdict"], "incompatible")
        codes = {f["code"] for f in bad["findings"]}
        self.assertIn("missing_uv", codes, "应检出 UV 缺失")
        self.assertIn("too_large", codes, "应检出超大尺度")
        self.assertIn("degenerate_triangles", codes, "应检出退化面")
        self.assertIn("不要导入", bad["ai_action"])
        self.assertTrue(bad["suggested_fixes"]["scale"][0] < 0.01)
        good = results[1]
        self.assertEqual(good["verdict"], "compatible")
        self.assertFalse(results[2]["ok"])

    def test_match_model_scores_scene_fit(self):
        """适配判断：好资产 good，坏 Tripo partial 且指出阻断点。"""
        results = [tool_result(r) for r in run_requests([
            req(1, "new_scene", {"name": "fit-flow"}),
            req(2, "match_model", {"path": "assets/models/SciFiHelmet/SciFiHelmet.gltf",
                                   "intended_height": 2.0}),
            req(3, "match_model", {"path": "assets/models/BadTripoSample/bad-tripo.glb",
                                   "intended_height": 2.0}),
        ])]
        self.assertEqual(results[1]["fit"], "good")
        self.assertEqual(results[1]["score"], 1.0)
        self.assertAlmostEqual(results[1]["suggested_scale"], 0.685542, places=5)
        bad = results[2]
        self.assertEqual(bad["fit"], "partial")
        names = {c["name"] for c in bad["checks"] if not c["ok"]}
        self.assertIn("scale", names)
        self.assertIn("model_health", names)

    def test_frame_subject_from_bbox(self):
        """AI 按包围盒自动取景：33 单位高的塔应算出约 50 距离的相机。"""
        results = [tool_result(r) for r in run_requests([
            req(1, "new_scene", {"name": "frame-flow"}),
            req(2, "add_model", {"id": "tower", "model": "eiffel-tower"}),
            req(3, "frame_subject", {"entity_id": "tower", "fill": 0.85}),
            req(4, "frame_subject", {"entity_id": "tower", "fill": 0.85, "apply": True}),
            req(5, "scene_state"),
            req(6, "frame_subject", {"entity_id": "ghost"}),
        ])]
        self.assertTrue(results[2]["ok"])
        self.assertAlmostEqual(results[2]["world_size"][1], 33.0, delta=0.1)
        patch = results[2]["patch"]
        self.assertAlmostEqual(patch["camera.target_y"], 16.5, places=1)
        self.assertTrue(45 < patch["camera.distance"] < 60, "33 单位高 subjects 应退到约 50")
        self.assertTrue(results[3]["applied"], "apply=true 应写入场景")
        cam = results[4]["scene"]["camera"]
        self.assertAlmostEqual(cam["distance"], patch["camera.distance"], places=2)
        self.assertFalse(results[5]["ok"], "不存在的实体应被拒绝")

    def test_ai_first_error_guidance(self):
        """AI-first：失败必须给 next 建议，坏模型路径入口就拒绝。"""
        results = [tool_result(r) for r in run_requests([
            req(1, "new_scene", {"name": "err-guide"}),
            req(2, "add_model", {"id": "x", "model": "does-not-exist.glb"}),
            req(3, "patch_scene", {"add_entities": [{"id": "y", "model": "no.glb"}]}),
            req(4, "scene_state"),
            req(5, "engine_health"),
        ])]
        for idx in (1, 2):
            self.assertFalse(results[idx]["ok"])
            self.assertIn("next", results[idx], "错误必须带可执行下一步")
            self.assertIn("asset_info", results[idx]["next"])
        self.assertEqual(len(results[3]["scene"]["entities"]), 1, "失败 patch 不能污染场景")
        self.assertTrue(results[4]["healthy"])
        self.assertGreaterEqual(results[4]["tool_count"], 31)

    def test_spec_v2_dimensions(self):
        """v2 四维：继承 / 分镜 / 场景图约束 / 推理元数据。"""
        import sys
        sys.path.insert(0, str(ROOT / "tools"))
        from spec_v2 import compile_v2, deep_merge, resolve_variant, is_v2

        spec = {
            "version": 2, "name": "v2-test",
            "meta": {"goal": "测试", "source": "unit", "confidence": 0.9},
            "base": {"subject": "eiffel-tower", "intent": {"height": 33, "fill": 0.8}},
            "variants": {
                "night": {"extends": "base", "intent": {"mood": "夜景", "shot": "主角"}},
                "day": {"extends": "night", "intent": {"mood": "白天", "shot": "特写"}},
            },
            "timeline": [
                {"variant": "night", "duration": 3.0},
                {"variant": "day", "duration": 2.0},
            ],
            "graph": {
                "entities": [{"id": "tower", "ref": "subject", "role": "hero"}],
                "constraints": [{"type": "keep_in_frame"}],
            },
        }
        self.assertTrue(is_v2(spec))
        self.assertFalse(is_v2({"name": "v1", "subject": "eiffel-tower"}))
        # 深合并 + 继承链
        merged = deep_merge({"a": {"x": 1, "y": 2}}, {"a": {"y": 3}})
        self.assertEqual(merged, {"a": {"x": 1, "y": 3}})
        resolved = resolve_variant("day", spec["variants"], spec["base"])
        self.assertEqual(resolved["intent"]["mood"], "白天")
        self.assertEqual(resolved["intent"]["height"], 33, "应继承 base 的 height")

        r = compile_v2(spec)
        self.assertEqual(r["version"], 2)
        self.assertEqual(list(r["variants"]), ["night", "day"])
        self.assertEqual(len(r["timeline"]), 2)
        self.assertEqual(r["totals"]["frames"] > 0, True)
        self.assertEqual(r["meta"]["goal"], "测试", "meta 原样透传")
        self.assertEqual(r["meta_warnings"], [])
        for v in r["variants"].values():
            self.assertEqual(v["qa"]["verdict"], "pass")

        # 循环继承 + 悬空分镜引用都要拦下
        bad = json.loads(json.dumps(spec))
        bad["variants"] = {"a": {"extends": "b"}, "b": {"extends": "a"}}
        with self.assertRaises(ValueError) as ctx:
            compile_v2(bad)
        self.assertIn("循环", str(ctx.exception))
        bad2 = json.loads(json.dumps(spec))
        bad2["timeline"][0]["variant"] = "ghost"
        with self.assertRaises(ValueError) as ctx:
            compile_v2(bad2)
        self.assertIn("未定义变体", str(ctx.exception))

    def test_agix_file_roundtrip(self):
        """.agix 后缀格式：存→列→从文件编译；坏 spec 拒绝落盘。"""
        import tempfile
        sys.path.insert(0, str(ROOT / "tools"))
        import agix_store

        spec = {"name": "roundtrip-test", "subject": "eiffel-tower",
                "intent": {"mood": "夜景", "shot": "特写", "height": 33}}
        with tempfile.TemporaryDirectory() as td:
            old = agix_store.AGIX_DIR
            agix_store.AGIX_DIR = Path(td)
            try:
                saved = agix_store.save_agix("roundtrip-test", spec)
                self.assertTrue(saved["ok"])
                self.assertEqual(saved["suffix"], ".agix")
                self.assertTrue((Path(td) / "roundtrip-test.agix").exists())
                listed = agix_store.list_agix()
                self.assertEqual(listed["count"], 1)
                self.assertEqual(listed["agix"][0]["mood"], "夜景")
                loaded = agix_store.load_agix("roundtrip-test.agix")
                self.assertEqual(loaded["spec"]["intent"]["mood"], "夜景")
                # 坏 spec 不落盘
                bad = agix_store.save_agix("bad", {"subject": "eiffel-tower",
                                                   "intent": {"mood": "不存在"}})
                self.assertFalse(bad["ok"])
                self.assertFalse((Path(td) / "bad.agix").exists())
            finally:
                agix_store.AGIX_DIR = old

    def test_compile_scene_intent_to_scene(self):
        """声明式表达：中文意图编译成场景，错误在编译期拦下。"""
        sys.path.insert(0, str(ROOT / "tools"))
        from scene_spec import compile_spec, load_vocab

        vocab = load_vocab()
        spec = {"name": "spec-test", "subject": "eiffel-tower",
                "intent": {"mood": "夜景", "shot": "特写", "height": 33},
                "constraints": {"quality": "draft"}}
        r = compile_spec(spec, vocab)
        self.assertEqual(r["resolved"]["mood"], "night", "中文别名应解析")
        self.assertEqual(r["resolved"]["shot"], "closeup")
        self.assertAlmostEqual(r["resolved"]["scale"], 0.100143, places=4)
        self.assertEqual(r["qa"]["verdict"], "pass", "编译期体检应通过")
        self.assertTrue(r["plan"] and r["estimate"]["frames"] > 0)
        self.assertTrue(r["scene"]["camera"]["path"], "shot 应展开成运镜轨道")
        self.assertIn("subject", [e["id"] for e in r["scene"]["entities"]])
        self.assertTrue(r["scene_json_chars"] < 4000, "编译结果要精简，别塞满上下文")

        for bad, frag in [
            ({**spec, "intent": {"mood": "不存在的心情"}}, "未知 mood"),
            ({**spec, "subject": "完全不存在的xyz"}, "找不到主体"),
        ]:
            with self.assertRaises(ValueError) as ctx:
                compile_spec(bad, vocab)
            self.assertIn(frag, str(ctx.exception))

    def test_search_finds_assets_scenes_and_pitfalls(self):
        """引擎内检索：三类信息都能查到，搜不到明确说没有并给降级路径。"""
        def req(i, n, a):
            return {"jsonrpc": "2.0", "id": i, "method": "tools/call",
                    "params": {"name": n, "arguments": a}}
        out = run_requests([
            req(1, "search", {"query": "夜景 地标"}),
            req(2, "search", {"query": "裁切", "kind": "pitfall"}),
            req(3, "search", {"query": "量子纠缠披萨"}),
        ])
        scenes = json.loads(out[0]["result"]["content"][0]["text"])
        pitfalls = json.loads(out[1]["result"]["content"][0]["text"])
        empty = json.loads(out[2]["result"]["content"][0]["text"])
        self.assertTrue(scenes["found"])
        self.assertTrue(any(h["kind"] == "scene" for h in scenes["hits"]))
        self.assertTrue(any(h["kind"] == "asset" for h in scenes["hits"]))
        self.assertTrue(pitfalls["found"])
        self.assertTrue(all(h["kind"] == "pitfall" for h in pitfalls["hits"]))
        self.assertTrue(any("camera-path" in h["id"] for h in pitfalls["hits"]))
        self.assertFalse(empty["found"])
        self.assertEqual(empty["hit_count"], 0)
        self.assertIn("别编", empty["next"], "搜不到必须明说，不能让 AI 猜")
        # 每条命中都要带 next，否则 AI 拿到结果不知道下一步
        for h in scenes["hits"] + pitfalls["hits"]:
            self.assertTrue(h.get("next"), f"{h['id']} 缺 next")

    def test_scene_doctor_detects_semantic_issues(self):
        """场景语义体检：好场景零误报，坏场景精准定位穿模/埋地/灯失效。"""
        import copy
        sys.path.insert(0, str(ROOT / "tools"))
        from scene_doctor import examine

        good = json.loads((ROOT / "scenes" / "eiffel-asset-night.json").read_text())
        r = examine(good)
        self.assertEqual(r["verdict"], "pass", "健康场景不能误报")
        self.assertEqual(r["counts"]["error"] + r["counts"]["warning"], 0)

        bad_eye = copy.deepcopy(good)
        bad_eye["camera"]["distance"] = 1.0
        bad_eye["camera"]["path"] = None
        r = examine(bad_eye)
        self.assertEqual(r["verdict"], "needs_fixes")
        self.assertIn("camera_inside_model", [f["code"] for f in r["findings"]])

        bad_scene = copy.deepcopy(good)
        bad_scene["entities"][1]["position"][1] = -20.0
        bad_scene["lights"][0]["position"] = [500, 5, 500]
        bad_scene["lights"][0]["radius"] = 5
        codes = [f["code"] for f in examine(bad_scene)["findings"]]
        self.assertIn("entity_buried", codes)
        self.assertIn("light_out_of_reach", codes)

    def test_render_video_gate_and_quality_probe(self):
        """出片工具：无轨道拒绝 → 有轨道自动修裁切 → 抽帧查成品。"""
        def req(i, n, a=None):
            return {"jsonrpc": "2.0", "id": i, "method": "tools/call",
                    "params": {"name": n, "arguments": a or {}}}

        # 没有 camera.path 必须拒绝，不能让 AI 以为出片成功
        no_path = run_requests([
            req(1, "new_scene", {"name": "no-path"}),
            req(2, "render_video", {"name": "no-path"}),
        ])
        np = json.loads(no_path[1]["result"]["content"][0]["text"])
        self.assertFalse(np["ok"])
        self.assertIn("apply_camera_path", np["next"])

        out = run_requests([
            req(1, "new_scene", {"name": "video-gate", "preset": "night"}),
            req(2, "add_model", {"id": "tw", "model": "eiffel-tower"}),
            req(3, "apply_camera_path", {"name": "arc_reveal"}),
            req(4, "render_video", {"name": "video-gate", "frames": 12, "fps": 12}),
        ])
        r = json.loads(out[3]["result"]["content"][0]["text"])
        self.assertTrue(r["ok"])
        self.assertEqual(r["video_check"]["before"], 1.0, "arc_reveal 默认会裁切，应触发门禁")
        self.assertEqual(r["video_check"]["bad_ratio"], 0.0, "自动修后应清零")
        self.assertEqual(len(r["frame_check"]), 3, "首/中/尾三帧都要查")
        self.assertTrue(all("error" not in p for p in r["frame_check"]),
                        "pipe 抽帧不应静默失败")
        self.assertEqual(r["verdict"], "pass")
        self.assertTrue(Path(ROOT / r["mp4"]).exists())

    def test_produce_video_delivery(self):
        """produce(deliver=video)：13 步从意图到 MP4。"""
        def req(i, n, a=None):
            return {"jsonrpc": "2.0", "id": i, "method": "tools/call",
                    "params": {"name": n, "arguments": a or {}}}
        out = run_requests([
            req(1, "produce", {"name": "test-produce-video", "subject": "eiffel-tower",
                               "preset": "night", "target_height": 33,
                               "camera_path": "arc_reveal", "deliver": "video",
                               "frames": 12, "fps": 12, "include_image": False}),
        ])
        r = json.loads(out[0]["result"]["content"][0]["text"])
        self.assertTrue(r["ok"])
        self.assertEqual(r["steps_done"], 13)
        self.assertTrue(any(s["step"] == "出片" and s["ok"] for s in r["trace"]))
        self.assertTrue(any(s["step"] == "场景体检" and s["ok"] for s in r["trace"]))
        self.assertTrue(r["video"]["mp4"].endswith(".mp4"))
        self.assertEqual(r["verdict"], "pass")

    def test_produce_orchestrates_and_locates_failure(self):
        """任务级编排：12 步全通 + 失败时精确定位到哪一步。"""
        def req(i, n, a):
            return {"jsonrpc": "2.0", "id": i, "method": "tools/call",
                    "params": {"name": n, "arguments": a}}

        # 成功路径：建场景→查尺寸→加载→取景→运镜→验收→修复→复验→校验→渲染→存档
        out = run_requests([
            req(1, "produce", {"name": "test-produce", "subject": "eiffel-tower",
                               "preset": "night", "target_height": 33,
                               "camera_path": "arc_reveal", "include_image": False}),
        ])
        r = json.loads(out[0]["result"]["content"][0]["text"])
        self.assertTrue(r["ok"])
        self.assertEqual(r["steps_done"], 12, "应跑完 12 步而不是让 AI 逐个调")
        self.assertEqual(r["verdict"], "pass")
        self.assertAlmostEqual(r["scale"], 0.100143, places=4)
        self.assertEqual(r["video_check"]["before"], 1.0, "初始运镜应检出裁切")
        self.assertEqual(r["video_check"]["bad_ratio"], 0.0, "自动修复后应清零")
        self.assertTrue(all(s["ok"] for s in r["trace"]))
        self.assertEqual(r["saved"], "test-produce")

        # 失败路径：坏模型名应停在第 2 步，且给出下一步动作
        bad = run_requests([
            req(1, "produce", {"name": "test-produce-bad", "subject": "no-such-model.glb"}),
        ])
        br = json.loads(bad[0]["result"]["content"][0]["text"])
        self.assertFalse(br["ok"])
        self.assertEqual(br["failed_at"], "查资产尺寸")
        self.assertTrue(br["next"], "失败必须带可执行 next")

    def test_workflow_declares_new_capabilities(self):
        """能力声明必须跟上工具实现——否则 AI 看不见刚加的能力。"""
        from mcp_server import WORKFLOW, TOOL_GROUPS
        wf = " ".join(WORKFLOW)
        for tool in ("produce", "render_video", "scene_doctor", "verify_video",
                     "save_scene", "load_scene", "engine_health"):
            self.assertIn(tool, wf, f"WORKFLOW 漏了 {tool}，AI 不会主动用")
        grouped = {n for v in TOOL_GROUPS.values() for n in v}
        import mcp_server as m
        self.assertEqual(grouped, {t["name"] for t in m.TOOLS}, "工具分组必须覆盖全部工具")

    def test_verify_video_detects_and_fixes_crop(self):
        """运镜验收：几何投影检出裁切，apply_fix 改关键帧后全清。"""
        from camera_framing import project_bbox, suggest_fix
        bmin, bmax = [-8.0, 0.0, -8.0], [8.0, 33.0, 8.0]
        near = {"yaw": 0, "distance": 25, "height": 4, "target_y": 16.5, "fov": 44}
        far = {"yaw": 0, "distance": 50, "height": 8, "target_y": 16.5, "fov": 44}
        self.assertFalse(project_bbox(bmin, bmax, near)["visible"])
        self.assertTrue(project_bbox(bmin, bmax, far)["visible"])
        fix = suggest_fix(bmin, bmax, near, margin=1.15)
        fixed = {**near, **{k.split(".")[-1]: v for k, v in fix.items()}}
        self.assertTrue(project_bbox(bmin, bmax, fixed)["visible"],
                        "修复 patch 应让主体完整入画")

        # 工具层：坏运镜存档 → verify_video → apply_fix → pass
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            scene = blank_scene("crop-check")
            scene["entities"].append(new_entity("tower", "cube", model="assets/models/EiffelTower/eiffel-light.glb"))
            scene["camera"]["path"] = [
                {"t": 0.0, "yaw": -30, "distance": 24, "height": 4, "target_y": 16.5, "fov": 44, "easing": "linear"},
                {"t": 1.0, "yaw": 30, "distance": 20, "height": 3, "target_y": 16.5, "fov": 44, "easing": "linear"},
            ]
            scene["camera"]["path_duration"] = 6.0
            p = Path(td) / "crop.json"
            p.write_text(json.dumps(scene, ensure_ascii=False), encoding="utf-8")
            results = [tool_result(r) for r in run_requests([
                req(1, "load_scene", {"name": str(p)}),
                req(2, "verify_video", {"samples": 7}),
                req(3, "verify_video", {"samples": 7, "apply_fix": True}),
                req(4, "verify_video", {"samples": 7}),
            ])]
            self.assertEqual(results[1]["verdict"], "cropped")
            self.assertGreater(results[1]["bad_ratio"], 0)
            self.assertIn("camera.path", results[1]["suggested_patch"])
            self.assertEqual(results[3]["verdict"], "pass")
            self.assertEqual(results[3]["bad_ratio"], 0)

    def test_scene_persistence(self):
        """场景存档：save → list → load，相机/实体完整恢复，旧场景可 undo。"""
        results = [tool_result(r) for r in run_requests([
            req(1, "new_scene", {"name": "persist-test", "preset": "night"}),
            req(2, "add_model", {"id": "tower", "model": "eiffel-tower"}),
            req(3, "set_scene", {"key": "camera.distance", "value": 61.5}),
            req(4, "save_scene", {"name": "test-persist", "overwrite": True}),
            req(5, "save_scene", {"name": "test-persist"}),
            req(6, "new_scene", {"name": "other"}),
            req(7, "list_scenes"),
            req(8, "load_scene", {"name": "test-persist"}),
            req(9, "scene_state"),
            req(10, "undo"),
            req(11, "load_scene", {"name": "no-such-save"}),
        ])]
        self.assertTrue(results[3]["ok"])
        self.assertFalse(results[4]["ok"], "同名未 overwrite 应拒绝")
        self.assertIn("overwrite", results[4]["next"])
        self.assertTrue(any(s["name"] == "test-persist" for s in results[6]["scenes"]))
        self.assertEqual(results[7]["name"], "test-persist")
        self.assertEqual(results[7]["entities"], 2)
        self.assertAlmostEqual(results[8]["scene"]["camera"]["distance"], 61.5, places=1)
        self.assertEqual(results[9]["scene"]["name"], "other", "undo 应回到加载前的场景")
        self.assertFalse(results[10]["ok"])

    def test_brief_capabilities_saves_context(self):
        """brief 能力集应显著小于全量，省 AI 上下文。"""
        results = [tool_result(r) for r in run_requests([
            req(1, "list_capabilities", {"brief": True}),
            req(2, "list_capabilities", {}),
        ])]
        import json as _json
        brief = len(_json.dumps(results[0], ensure_ascii=False))
        full = len(_json.dumps(results[1], ensure_ascii=False))
        self.assertLess(brief, full * 0.5, f"brief={brief} 应远小于 full={full}")
        self.assertIn("scene_fields", results[1])
        self.assertNotIn("scene_fields", results[0])

    def test_add_light(self):
        results = [tool_result(r) for r in run_requests([
            req(1, "new_scene", {"name": "light-flow"}),
            req(2, "add_light", {"position": [2, 3, 0], "color": [0.2, 0.8, 1.0], "intensity": 10.0}),
            req(3, "add_light", {"position": [-2, 2, 1], "radius": 5.0}),
            req(4, "scene_state"),
        ])]
        self.assertTrue(results[1]["ok"])
        self.assertEqual(results[1]["light"]["color"], [0.2, 0.8, 1.0])
        self.assertEqual(results[2]["count"], 2)
        self.assertEqual(len(results[3]["scene"]["lights"]), 2)

    def test_light_cap(self):
        requests = [req(1, "new_scene", {"name": "light-cap"})]
        for i in range(5):
            requests.append(req(2 + i, "add_light", {"position": [0, i, 0]}))
        results = [tool_result(r) for r in run_requests(requests)]
        self.assertFalse(results[-1]["ok"], "第 5 个点光源应被拒绝")

    def test_entity_cap(self):
        requests = [req(1, "new_scene", {"name": "cap"})]
        for i in range(96):  # 已有 ground，加 96 个 → 超过上限 96
            requests.append(req(2 + i, "add_entity", {"id": f"e{i}", "shape": "cube"}))
        results = [tool_result(r) for r in run_requests(requests)]
        self.assertTrue(results[-1]["ok"] is False, "第 97 个实体应被拒绝")
        self.assertTrue(all(r["ok"] for r in results[:-1]), "前 96 个实体应成功")


class TestRenderClosedLoop(unittest.TestCase):
    def test_render_returns_composition_diagnostics(self):
        """render 必须返回构图级统计 + 可执行建议，这是 AI 自测的关键。"""
        results = [tool_result(r) for r in run_requests([
            req(1, "new_scene", {"name": "render-test", "preset": "studio"}),
            req(2, "add_entity", {"id": "orb", "shape": "sphere", "position": [0, 1.2, 0],
                                  "color": [0.9, 0.5, 0.2], "metallic": 1.0, "roughness": 0.2}),
            req(3, "render", {"name": "render-test"}),
        ])]
        r = results[2]
        self.assertTrue(r["ok"], r.get("error"))
        stats = r["stats"]
        for key in ("avg_luma", "non_dark_ratio", "color_bins", "width", "height",
                    "grid_luma", "tone", "dominant"):
            self.assertIn(key, stats)
        self.assertEqual(len(stats["grid_luma"]), 9, "应有 3x3 区域亮度")
        self.assertEqual(len(stats["tone"]), 3, "应有 shadow/mid/highlight 占比")
        self.assertLessEqual(len(stats["dominant"]), 4)
        self.assertGreater(stats["non_dark_ratio"], 0.5, "画面不应几乎全黑")
        self.assertGreater(stats["color_bins"], 3, "画面不应是纯色")
        self.assertTrue(Path(r["png"]).exists(), "PNG 未生成")
        self.assertTrue(r["diagnosis"], "应返回画面诊断")
        self.assertIsInstance(r["suggestions"], list, "应返回可执行建议")

    def test_render_returns_image_content(self):
        """支持的 AI 客户端应能直接看到画面，而不只是数字。"""
        resp = run_requests([
            req(1, "new_scene", {"name": "img-test"}),
            req(2, "render", {"name": "img-test"}),
        ])[1]
        content = resp["result"]["content"]
        self.assertEqual(content[0]["type"], "text", "text 必须保持第一项，兼容老客户端")
        self.assertEqual(len(content), 2)
        img = content[1]
        self.assertEqual(img["type"], "image")
        self.assertEqual(img["mimeType"], "image/png")
        # AI-first：图片绝不能污染文本 content（否则每帧吞几十万字符，视觉 token 按文本计费）
        self.assertLess(len(content[0]["text"]), 5000,
                        "render 的 text content 不应塞入 base64 图片")
        self.assertNotIn("base64", content[0]["text"])
        self.assertGreater(len(img["data"]), 10000, "图片数据应在独立 image part 里")
        data = base64.b64decode(img["data"])
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n", "应是合法 PNG")
        self.assertGreater(len(data), 10000, "图片内容不应为空")

    def test_render_can_skip_image(self):
        resp = run_requests([
            req(1, "new_scene", {"name": "noimg-test"}),
            req(2, "render", {"name": "noimg-test", "include_image": False}),
        ])[1]
        self.assertEqual(len(resp["result"]["content"]), 1, "无视觉客户端不应收到图片")

    def test_state_exposes_last_diagnosis(self):
        results = [tool_result(r) for r in run_requests([
            req(1, "new_scene", {"name": "diag-state"}),
            req(2, "render", {"name": "diag-state", "include_image": False}),
            req(3, "scene_state"),
        ])]
        self.assertTrue(results[2]["ok"])
        self.assertEqual(results[2]["last_diagnosis"]["name"], "diag-state")


class TestDiagnosis(unittest.TestCase):
    def test_detects_weak_subject(self):
        """中心亮度与全图接近 → 主体不显著，应给相机建议。"""
        d = diagnose({
            "avg_luma": 166.0, "grid_luma": [171, 171, 171, 170, 163, 171, 171, 163, 171],
            "tone": [0.03, 0.95, 0.02], "dominant": [{"rgb": [160, 160, 160], "ratio": 0.92}],
            "color_bins": 22,
        })
        text = " ".join(d["problems"] + d["suggestions"])
        self.assertIn("主体不显著", text)
        self.assertEqual(d["suggested_patch"].get("camera_recipe"), "model_closeup",
                         "应给可直接执行的 patch")

    def test_detects_black_and_overexposed(self):
        black = diagnose({"avg_luma": 5, "grid_luma": [0] * 9, "tone": [1, 0, 0], "dominant": [], "color_bins": 1})
        self.assertIn("全黑", " ".join(black["problems"]))
        bright = diagnose({"avg_luma": 250, "grid_luma": [250] * 9, "tone": [0, 0, 1], "dominant": [], "color_bins": 30})
        self.assertIn("过曝", " ".join(bright["problems"]))


class TestIterationTools(unittest.TestCase):
    """AI 迭代体验：批量修改 / 撤销 / 预览 / 模板。"""

    def test_templates_load_and_validate(self):
        results = [tool_result(r) for r in run_requests([
            req(1, "scene_templates"),
            req(2, "load_template", {"name": "shrine"}),
            req(3, "validate"),
        ])]
        self.assertEqual(len(results[0]["templates"]), 4)
        self.assertEqual(results[1]["scene"]["name"], "shrine")
        self.assertGreaterEqual(len(results[1]["scene"]["entities"]), 5)
        self.assertTrue(results[2]["passed"], results[2].get("problems"))

    def test_patch_scene_atomic_and_undo(self):
        results = [tool_result(r) for r in run_requests([
            req(1, "load_template", {"name": "shrine"}),
            req(2, "patch_scene", {
                "set": {"camera.distance": 8.0},
                "add_entities": [{"id": "orb", "shape": "sphere", "position": [0, 3, 0]}],
                "remove_ids": ["pillar_l"],
            }),
            req(3, "scene_state"),
            req(4, "undo"),
            req(5, "scene_state"),
        ])]
        self.assertTrue(results[1]["ok"])
        self.assertEqual(results[1]["entity_count"], 6)  # 删1加1
        state = results[2]["scene"]
        self.assertEqual(state["camera"]["distance"], 8.0)
        self.assertIn("orb", [e["id"] for e in state["entities"]])
        self.assertNotIn("pillar_l", [e["id"] for e in state["entities"]])
        self.assertTrue(results[3]["ok"])
        restored = results[4]["scene"]
        self.assertEqual(restored["camera"]["distance"], 13.0)
        self.assertIn("pillar_l", [e["id"] for e in restored["entities"]])

    def test_patch_is_atomic_on_failure(self):
        results = [tool_result(r) for r in run_requests([
            req(1, "load_template", {"name": "shrine"}),
            req(2, "patch_scene", {
                "set": {"camera.distance": 5.0, "camera.nope": 1},  # 一个字段非法
                "add_entities": [{"id": "orb", "shape": "sphere"}],
            }),
            req(3, "scene_state"),
        ])]
        self.assertFalse(results[1]["ok"])
        state = results[2]["scene"]
        self.assertEqual(state["camera"]["distance"], 13.0, "失败 patch 不能部分生效")
        self.assertNotIn("orb", [e["id"] for e in state["entities"]])

    def test_render_preview_does_not_mutate_scene(self):
        results = [tool_result(r) for r in run_requests([
            req(1, "load_template", {"name": "showcase"}),
            req(2, "render", {"name": "preview-test", "include_image": False,
                              "preview": {"set": {"camera.distance": 20.0, "post.exposure": 2.0}}}),
            req(3, "scene_state"),
        ])]
        self.assertTrue(results[1]["ok"])
        self.assertTrue(results[1]["preview"])
        state = results[2]["scene"]
        self.assertEqual(state["camera"]["distance"], 4.5, "preview 不能改当前场景")
        self.assertEqual(state["post"]["exposure"], 1.0)


class TestToolContract(unittest.TestCase):
    """AI-first 工具契约：错误必须可自愈，不能崩溃或静默假成功。

    AI 调工具时最常见的失败：漏必填参数、把参数结构写错、enum 值猜错。
    历史上这些会 KeyError 崩溃或返回 ok:true 却什么都没改——AI 无法察觉。
    这里锁住新的统一契约：所有失败都带 ok:false + error + next。
    """

    def call(self, name: str, args: dict) -> dict:
        return tool_result(run_requests([req(1, name, args)])[0])

    def test_missing_required_is_actionable(self):
        r = self.call("add_entity", {"shape": "cube"})
        self.assertFalse(r["ok"])
        self.assertIn("id", r["error"])
        self.assertTrue(r.get("next"))
        self.assertTrue(r.get("example"), "应给可照抄的示例，AI 才能自救")

    def test_missing_value_is_actionable(self):
        r = self.call("set_scene", {"key": "camera.distance"})
        self.assertFalse(r["ok"])
        self.assertIn("value", r["error"])
        self.assertTrue(r.get("next"))

    def test_wrong_param_structure_not_silent_success(self):
        # AI 曾把 patch_scene(path=..., value=...) 当 set_field 用，
        # 旧行为返回 ok:true 但 set_fields=[] —— 假成功。现在必须拦下。
        r = self.call("patch_scene", {"path": "post.exposure", "value": 2.0})
        self.assertFalse(r["ok"])
        self.assertIn("set", r.get("next", ""), "应引导改用 set:{字段:值}")

    def test_enum_error_lists_allowed(self):
        r = self.call("generate_lut", {"preset": "no_such_preset"})
        self.assertFalse(r["ok"])
        self.assertTrue(r.get("allowed"))
        self.assertTrue(r.get("next"))

    def test_unknown_tool_suggests_alternative(self):
        r = self.call("render_scene", {})
        self.assertFalse(r["ok"])
        self.assertIn("next", r)
        self.assertTrue(r["next"])

    def test_valid_call_still_works(self):
        # 校验层不能误伤正常流程
        r = run_requests([
            req(1, "new_scene", {"name": "contract-check"}),
            req(2, "add_entity", {"id": "box", "shape": "cube", "position": [0, 0, 0]}),
            req(3, "set_scene", {"key": "camera.distance", "value": 9.0}),
        ])
        self.assertTrue(all(tool_result(x)["ok"] for x in r))
        self.assertEqual(tool_result(r[2])["scene"]["camera"]["distance"], 9.0)

    def test_alternative_required_field(self):
        # compile_scene 的 spec / agix_file 是二选一，schema 的 required 表达不了
        r = self.call("compile_scene", {"agix_file": "not_saved", "include_image": False})
        self.assertTrue(r["ok"] or "不存在" in r.get("error", "") or "找不到" in r.get("error", ""),
                        "给了 agix_file 就不该被判缺 spec")

    def test_field_query_gives_legal_values(self):
        # scene_fields 只给当前值 aces，AI 看不到 agx/punchy 这些合法枚举——
        # 字段级查询必须在设值前就给出 allowed，而不是让 AI 先犯错再从报错里学。
        r = self.call("list_capabilities", {"field": "post.tone_mapper"})
        self.assertTrue(r["ok"])
        self.assertEqual(r["type"], "enum")
        self.assertIn("agx", r["allowed"])
        self.assertLess(len(json.dumps(r, ensure_ascii=False)), 800, "单字段查询必须远小于全量")

    def test_field_query_unknown_suggests(self):
        r = self.call("list_capabilities", {"field": "post.tone_mapperr"})
        self.assertFalse(r["ok"])
        self.assertIn("post.tone_mapper", r.get("suggest", []))

    def test_enum_meta_matches_rust_source(self):
        # FIELD_META 与 src/scene.rs 的 match 分支必须同步——
        # 否则 AI 查到的 allowed 是过期的，比没有更糟。
        import re
        src = (ROOT / "crates" / "engine-scene" / "src" / "lib.rs").read_text(encoding="utf-8")
        tone = re.search(r'tone_mapper: match.*?\{(.*?)\n\s*\},', src, re.S).group(1)
        agx = re.search(r'agx_look: match.*?\{(.*?)\n\s*\},', src, re.S).group(1)
        from scene_model import FIELD_META
        for lit in re.findall(r'"([^"]+)"', tone):
            self.assertIn(lit, FIELD_META["post.tone_mapper"]["allowed"], f"Rust 支持 {lit} 但元数据漏了")
        for lit in re.findall(r'"([^"]+)"', agx):
            self.assertIn(lit, FIELD_META["post.agx_look"]["allowed"], f"Rust 支持 {lit} 但元数据漏了")

    def test_search_rejects_partial_bigram_noise(self):
        # 端到端实测卡点：search("水晶塔") 曾命中 demo/pointlights——
        # 只因描述里有 bigram"水晶"。AI 会以为找到了"水晶塔"资产而选错。
        # 现在要求概念单元完整命中，编造的多字资产应明确 found=false。
        # 限定 kind=asset：知识库里可能有一篇讲这个坑的 pitfall（合理命中），
        # 但资产表里绝不该有"水晶塔"。
        r = self.call("search", {"query": "水晶塔", "kind": "asset"})
        self.assertFalse(r.get("found"), f"编造资产不该假命中: {r.get('hits')}")
        self.assertTrue(r.get("next"))

    def test_search_multiword_returns_relevant(self):
        r = self.call("search", {"query": "铁塔"})
        self.assertTrue(r["found"])
        self.assertTrue(any("eiffel" in (h.get("id") or "") for h in r.get("hits", [])))
        # 完整词命中应排在只匹配部分 bigram 的条目之前
        first = r["hits"][0]
        self.assertIn("eiffel", first.get("id", ""))

    def test_single_chinese_char_searchable(self):
        # 端到端实测卡点：AI 搜"塔"返回"查询为空"，但铁塔 tags 明明有"铁塔"。
        # 正则 {2,} 把单字过滤了——中文单字必须可用（英文单字母仍过滤）。
        r = self.call("search", {"query": "塔"})
        self.assertTrue(r["ok"], f"单字中文应可搜: {r}")
        self.assertTrue(any("eiffel" in (h.get("id") or "") for h in r.get("hits", [])))
        self.assertFalse(self.call("search", {"query": "a"})["ok"], "单字母英文仍应过滤")

    def test_diagnosis_does_not_override_camera_path(self):
        # 端到端实测卡点：compile_scene 装好 closeup+dolly_in 轨道后，
        # 诊断无脑建议 model_closeup，应用后主体对比从 2% 降到 0%（更糟）。
        from mcp_server import diagnose
        stats = {"avg_luma": 100.0, "grid_luma": [90, 90, 90, 90, 99, 90, 90, 90, 90],
                 "tone": [0.2, 0.5, 0.3], "dominant": []}
        with_path = {"camera": {"path": [{"t": 0}, {"t": 1}]}}
        patched = diagnose(stats, with_path)
        self.assertNotIn("camera_recipe", patched.get("suggested_patch", {}),
                         "有运镜轨道时不该塞固定 recipe")
        without = diagnose(stats, {"camera": {}})
        self.assertEqual(without["suggested_patch"].get("camera_recipe"), "model_closeup",
                         "无轨道时仍应给 recipe 建议")


if __name__ == "__main__":
    unittest.main(verbosity=2)
