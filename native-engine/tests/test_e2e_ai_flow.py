"""端到端 AI 工作流冒烟测试 —— 把"AI 能不能用这套工具出片"变成可重复验证。

背景：工具链的单测各自通过，不代表串起来能用。2026-11-29 手动模拟 AI
走完整链路时抓到两个真卡点（单字中文检索失效、诊断补丁覆盖运镜轨道
反而更糟），都是单测发现不了的。这里把那条链路固化下来：

    能力发现 → 声明式编译 → 执行渲染 → 检索 → 校验 → 语义体检
    → 渲染诊断 → 出片 → 存档

设计要点：
  - 走 JSON-RPC 协议层（不直接调 handle_tool），和真实 MCP 客户端一致
  - 每步断言"可操作性"——不仅 ok，还要有 next / 结构正确的返回
  - 产物用唯一名 + tearDown 清理，测试可反复跑不留垃圾
"""
import json
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "tools" / "mcp_server.py"

# 唯一前缀：避免与存档/视频里的既有文件冲突，也便于 tearDown 精确清理
TAG = f"e2e_smoke_{int(time.time() * 1000) % 100000000}"


def session(calls: list[tuple[str, dict | None]]) -> list[dict]:
    """在**同一个 server 进程**里顺序执行一批工具调用，返回各自的结果。

    关键：MCP 的真实用法是一个会话内连续调用，场景状态（_current）跨工具保留。
    若每个调用各起一个进程，_ensure_scene() 会造一个空白场景——
    render 诊断就看不到 compile_scene 装好的运镜轨道，得出错误结论。
    这个坑是端到端测试本身踩出来的，别再退回单进程多次调用。
    """
    requests = [{
        "jsonrpc": "2.0", "id": i + 1, "method": "tools/call",
        "params": {"name": name, "arguments": args or {}},
    } for i, (name, args) in enumerate(calls)]
    payload = "\n".join(json.dumps(r) for r in requests) + "\n"
    proc = subprocess.run(
        [sys.executable, str(SERVER)], input=payload,
        capture_output=True, text=True, cwd=ROOT, timeout=240,
    )
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    if len(lines) < len(requests):
        raise AssertionError(f"会话只返回 {len(lines)}/{len(requests)} 条; stderr={proc.stderr[-800:]}")
    out = []
    for name, line in zip((c[0] for c in calls), lines):
        resp = json.loads(line)
        if "error" in resp:
            raise AssertionError(f"{name} RPC 错误: {resp['error']}")
        out.append(json.loads(resp["result"]["content"][0]["text"]))
    return out


class TestEndToEndAIFlow(unittest.TestCase):
    def tearDown(self):
        # render 在 projects/<name>/ 下写 scene.json + render.png；
        # save_scene 写 projects/saved/<name>.json；render_video 写 output/<name>.mp4。
        # 三处都要清，否则反复跑测试会累积几百 MB 产物。
        import shutil
        for p in (ROOT / "projects" / "saved").glob(f"{TAG}*"):
            p.unlink(missing_ok=True)
        for p in (ROOT / "output").glob(f"{TAG}*"):
            p.unlink(missing_ok=True)
        for d in (ROOT / "projects").glob(f"{TAG}*"):
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True)

    def test_full_flow_build_to_deliver(self):
        spec = {"agix": "1", "name": TAG, "subject": "塔",
                "intent": {"mood": "夜景", "shot": "特写", "height": 33},
                "constraints": {"quality": "draft"}}
        # 单会话顺序执行——状态必须跨工具保留（见 session() 注释）
        (health, caps, field, plan, built, found, valid, doctor,
         rendered, state, video, saved) = session([
            ("engine_health", {}),
            ("list_capabilities", {"brief": True}),
            ("list_capabilities", {"field": "post.tone_mapper"}),
            ("compile_scene", {"spec": spec}),
            ("compile_scene", {"spec": spec, "execute": True, "include_image": False}),
            ("search", {"query": "塔"}),
            ("validate", {}),
            ("scene_doctor", {}),
            ("render", {"name": TAG, "include_image": False}),
            ("scene_state", {}),
            ("render_video", {"name": TAG}),
            ("save_scene", {"name": TAG}),
        ])

        # 0) 健康自查：顶层 release_binary 必须与 checks[] 一致
        #    （known_pitfalls 教 AI 用这个字段，顶层缺失会误判为失败）
        self.assertTrue(health.get("release_binary"), "release 二进制应就绪")
        release_check = next(c for c in health["checks"] if c["name"] == "release_binary")
        self.assertEqual(health["release_binary"], release_check["ok"])

        # 1) 能力发现：brief 给工作流，字段查询给合法值
        self.assertTrue(caps["ok"])
        self.assertTrue(caps.get("workflow"), "AI 需要工作流才能知道下一步")
        self.assertIn("agx", field.get("allowed", []), "设值前要能查到枚举合法值")

        # 2) 声明式编译
        self.assertTrue(plan["ok"], f"编译计划失败: {plan.get('error')}")
        self.assertTrue(plan.get("plan"), "编译应给出可读计划")

        # 3) 执行渲染：场景带运镜轨道
        self.assertTrue(built["ok"], f"执行失败: {built.get('error')}")

        # 4) 检索：单字中文必须可用（曾因正则 {2,} 返回"查询为空"）
        self.assertTrue(found["ok"], f"单字中文检索失效: {found}")
        self.assertTrue(any("eiffel" in (h.get("id") or "") for h in found.get("hits", [])))

        # 5) 结构校验 + 语义体检
        self.assertTrue(valid["ok"], f"校验失败: {valid.get('error')}")
        self.assertTrue(doctor["ok"])
        self.assertIn(doctor.get("verdict"), ("pass", "warn"), f"体检未过: {doctor}")

        # 6) 渲染诊断：关键回归——已有运镜轨道时 suggested_patch 不得含
        #    覆盖取景的 camera_recipe（曾让主体对比 2%→0% 更糟）
        self.assertTrue(rendered["ok"])
        self.assertTrue(rendered.get("stats"), "诊断需要像素统计")
        patch = rendered.get("suggested_patch") or {}
        self.assertNotIn("camera_recipe", patch,
                         "有运镜轨道时不该建议固定 recipe 覆盖取景")
        self.assertTrue(len(state["scene"]["camera"].get("path", [])) > 0,
                        "整条链路走完，运镜轨道必须保留")

        # 7) 出片 + 存档：交付闭环
        self.assertTrue(video["ok"], f"出片失败: {video.get('error')}")
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["name"], TAG)

    def test_error_path_stays_actionable(self):
        """失败路径也要能自愈：工具报错必须带可操作的 next。"""
        bad, wrong = session([
            ("add_entity", {"shape": "cube"}),  # 缺 id
            ("patch_scene", {"path": "post.exposure", "value": 2.0}),
        ])
        self.assertFalse(bad["ok"])
        self.assertTrue(bad.get("example"), "缺参要给可照抄示例")
        self.assertTrue(bad.get("next"))
        self.assertFalse(wrong["ok"], "错误参数结构不能静默成功")
        self.assertIn("set", wrong.get("next", ""))


if __name__ == "__main__":
    unittest.main(verbosity=2)
