#!/usr/bin/env python3
"""LLM 适配层（v7.2）——让 Game Studio 听懂"做个赛博朋克跑酷游戏"。

设计原则：
1. LLM 输出**结构化执行计划**（JSON），不是自由文本——这样才能驱动 MCP 改场景
2. 可配置：Anthropic Messages API + OpenAI 兼容端点（国产模型/WORKBUDDY 网关都走这条）
3. 无 key 优雅降级到规则版（tools/game_studio.chat_propose），App 照样能跑
4. 只有 stdlib（urllib），不引入新依赖——引擎保持轻量

配置（按优先级）：
  环境变量 LLM_API_KEY + LLM_BASE_URL + LLM_MODEL   （通用/OpenAI 兼容）
  环境变量 ANTHROPIC_AUTH_TOKEN + ANTHROPIC_BASE_URL （WorkBuddy 会话）
  项目根 llm_config.json（用户自己的配置，gitignore）
都没有 → 降级规则版。

LLM 拿到的 system prompt 含真实工具清单（从 mcp_server.TOOLS 动态生成），
并要求只输出指定 JSON 格式——这样 AI 说的每句话都能落到引擎动作上。
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "llm_config.json"

# 给 LLM 的工具白名单——只暴露"搭场景/改场景/出片/写玩法"相关，避免它乱调
ALLOWED = {
    "new_scene", "set_scene", "add_entity", "add_model", "add_light", "add_particles",
    "set_entity", "patch_scene", "load_template", "apply_sky_preset", "apply_fog_preset",
    "apply_particle_preset", "apply_camera_path", "frame_subject", "render", "render_video",
    "compile_agx", "run_agx_vm", "scene_templates", "sky_presets", "fog_presets",
    "particle_presets", "camera_path_presets", "list_capabilities", "search",
}


def config() -> dict[str, str]:
    """解析配置：环境变量优先，其次 llm_config.json。"""
    cfg: dict[str, str] = {}
    if CONFIG.exists():
        try:
            cfg.update(json.loads(CONFIG.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            pass
    # 环境变量覆盖文件
    for ek, ck in (("LLM_API_KEY", "api_key"), ("LLM_BASE_URL", "base_url"),
                   ("LLM_MODEL", "model"), ("LLM_PROTOCOL", "protocol")):
        if os.environ.get(ek):
            cfg[ck] = os.environ[ek]
    # WorkBuddy 会话凭证（Anthropic 格式）
    if not cfg.get("api_key") and os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        cfg["api_key"] = os.environ["ANTHROPIC_AUTH_TOKEN"]
        cfg["base_url"] = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
        cfg["protocol"] = "anthropic"
        cfg.setdefault("model", os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5"))
    cfg.setdefault("protocol", "openai")
    return cfg


def available() -> bool:
    c = config()
    return bool(c.get("api_key") and c.get("base_url"))


def system_prompt() -> str:
    """动态生成工具清单——LLM 只会调真实存在的工具。"""
    sys.path.insert(0, str(ROOT / "tools"))
    import mcp_server as m
    lines = []
    for t in m.TOOLS:
        if t["name"] in ALLOWED:
            props = t.get("parameters", {}).get("properties", {})
            keys = ",".join(props.keys()) if props else ""
            lines.append(f"- {t['name']}({keys}): {t['description'][:90]}")
    tools = "\n".join(lines)
    return f"""你是 Native Engine 的 AI 游戏导演。用户想做游戏，你要把需求翻译成引擎动作。

【引擎工具】（只准用这些，参数必须是合法 JSON）
{tools}

【效率】直接选方案输出 JSON，不要长篇思考、不要反复权衡——用户点确定还能改。
【最重要】你的整个回复必须且只能是一个 JSON 对象。禁止任何解释文字、禁止追问用户、
禁止 markdown。用户的需求再模糊，也选最接近的模板/预设直接给方案——人点了确定还能改。

【输出格式】只输出一个 JSON 对象，不要 markdown 代码块，不要解释：
{{
  "title": "方案标题（中文，8字内）",
  "reason": "为什么这么做（中文，一句话，让用户愿意点确定）",
  "preview": "做了什么（中文，一句话）",
  "plan": [
    {{"tool": "工具名", "args": {{...}}}}
  ]
}}

【规则】
- plan 里的工具必须在上面的清单里；参数字段必须匹配该工具的 properties
- 用户说"赛博朋克/跑酷/恐怖"等风格词：先用 scene_templates / sky_presets 查有哪些，
  选最接近的套用；不要编造不存在的模板名
- 用户说"加粒子/加光/换运镜"：用对应 apply_* 工具
- 用户说"写代码/玩法/逻辑"：用 compile_agx 写 .agx 源码（GDScript 子集：scene/func/add_entity/camera）
- 想要画面好看：用 apply_sky_preset(golden-hour) + patch_scene(set={{post.exposure:1.3}})
- plan 最多 6 步；每步都要有意义，不确定的宁可少做
- 不要问用户"想要什么颜色/哪种粒子"——直接用 best guess 填进 plan，用户会点确定或换个方案
- 全程中文回复用户（title/reason/preview）"""


def _parse_json(text: str) -> dict[str, Any]:
    """从 LLM 输出里抠出 JSON（容忍 ```json 包裹和前后废话）。"""
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{[\s\S]*\}", text)
        if m:
            try:
                return json.loads(m.group(0))
            except json.JSONDecodeError:
                pass
    raise ValueError(f"LLM 输出不是合法 JSON: {text[:200]}")


def _call_anthropic(cfg: dict[str, str], user_text: str,
                    custom_system: str | None = None) -> str:
    url = cfg["base_url"].rstrip("/") + "/v1/messages"
    payload = {
        "model": cfg.get("model", "claude-sonnet-4-5"),
        "max_tokens": 4096,  # 复盘要输出完整源码（60+行），thinking 另算  # reasoning 模型的 thinking 会吃掉大部分预算
        "system": custom_system or system_prompt(),
        "messages": [{"role": "user", "content": user_text}],
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={
        "Content-Type": "application/json",
        "x-api-key": cfg["api_key"],
        "anthropic-version": "2023-06-01",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read())
    return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")


def _call_openai(cfg: dict[str, str], user_text: str, image: str | None = None,
                 custom_system: str | None = None) -> str:
    url = cfg["base_url"].rstrip("/")
    if url.endswith("/chat/completions"):
        pass  # 用户给了完整 URL
    elif url.endswith("/v1") or url.endswith("/v3"):
        url += "/chat/completions"       # tokenplan /plan/v3 这类已带版本前缀的
    else:
        url += "/v1/chat/completions"    # 标准 OpenAI base_url
    # v7.2: 支持图片——hy4-flash 等多模态模型能看到自己渲染的画面再提方案
    if image:
        import base64
        p = Path(image)
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        user_content = [
            {"type": "text", "text": user_text + "\n\n（附上当前场景的渲染图，请先看清画面再决定怎么改）"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}},
        ]
    else:
        user_content = user_text
    payload = {
        "model": cfg.get("model", "gpt-4o-mini"),
        "temperature": 0.3,
        "messages": [{"role": "system", "content": custom_system or system_prompt()},
                     {"role": "user", "content": user_content}],
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={
        "Content-Type": "application/json",
        "Authorization": "Bearer " + cfg["api_key"],
    })
    with urllib.request.urlopen(req, timeout=180) as r:  # 复盘看图+长源码，reasoning 模型更慢
        data = json.loads(r.read())
    return data["choices"][0]["message"]["content"]


def propose(user_text: str, fallback: Any = None, image: str | None = None) -> dict[str, Any]:
    """用户一句话 → 可执行方案。失败自动降级到 fallback（规则版）。"""
    if not available():
        return {"ok": True, "source": "rules",
                **(fallback(user_text) if fallback else
                   {"title": "先按默认来", "reason": "没配 LLM，我按规则处理",
                    "tool": "render", "args": {"name": "studio", "time": 1.5}})}
    cfg = config()
    try:
        raw = (_call_anthropic(cfg, user_text) if cfg.get("protocol") == "anthropic"
               else _call_openai(cfg, user_text, image=image))
        parsed = _parse_json(raw)
        plan = parsed.get("plan") or []
        if not isinstance(plan, list) or not plan:
            raise ValueError("LLM 没给出 plan")
        # 白名单校验——LLM 可能幻觉出不存在的工具
        sys.path.insert(0, str(ROOT / "tools"))
        import mcp_server as m
        specs = {t["name"]: t for t in m.TOOLS}
        for step in plan:
            tname = step.get("tool")
            if tname not in specs:
                raise ValueError(f"LLM 幻觉工具: {tname}")
            if tname not in ALLOWED:
                raise ValueError(f"工具不在白名单: {tname}")
            args = step.get("args") or {}
            if not isinstance(args, dict):
                raise ValueError(f"{tname} 的 args 不是对象")
            # 参数名校验——LLM 可能编出不存在的参数（如 render 写 file=）
            props = specs[tname].get("parameters", {}).get("properties", {})
            if props:
                unknown = set(args) - set(props)
                if unknown:
                    raise ValueError(f"{tname} 幻觉参数 {sorted(unknown)}，合法: {list(props)}")
        return {"ok": True, "source": "llm",
                "title": parsed.get("title", "按你说的来"),
                "reason": parsed.get("reason", ""),
                "preview": parsed.get("preview", ""),
                "plan": plan[:6]}
    except (urllib.error.URLError, urllib.error.HTTPError, ValueError, KeyError, TimeoutError) as e:
        return {"ok": True, "source": "rules", "error": f"LLM 降级: {e}",
                **(fallback(user_text) if fallback else
                   {"title": "先按默认来", "reason": str(e),
                    "tool": "render", "args": {"name": "studio", "time": 1.5}})}


if __name__ == "__main__":
    print(json.dumps({"available": available(), "config_keys": list(config().keys()),
                      "allowed_tools": len(ALLOWED)}, ensure_ascii=False))


def review_prompt(source: str, trajectory: list, fps: float) -> str:
    """复盘专用 system prompt：让 LLM 当游戏测试员，看画面+轨迹后改代码。"""
    # 轨迹压缩：只给关键采样（每 5 帧一个 + 最后 3 帧），省 token
    samples = trajectory[::5][-12:] + trajectory[-3:]
    traj_text = "\n".join(
        f"t={s['t']}s pos={[round(float(x),1) for x in s['pos']]} keys={s['held']}"
        for s in samples
    ) or "(无移动记录)"
    return f"""你是游戏测试员 + AGX 程序员。玩家刚玩了你的游戏，你要看画面和移动轨迹改进它。

【当前 AGX 源码】
{source}

【玩家移动轨迹】（约 {fps} FPS）
{traj_text}

【怎么看轨迹】
- 如果玩家一直按某键但坐标没变 → 移动逻辑有 bug，必须修
- 如果坐标变化但画面里看不出移动 → 相机/尺度问题
- 如果轨迹很单调（只在一个方向动）→ 游戏没有目标/挑战，加玩法

【输出格式】只输出一个 JSON 对象，不要 markdown、不要解释：
{{
  "title": "改进标题（中文8字内）",
  "reason": "你从画面和轨迹里发现了什么（中文一句话）",
  "preview": "改了什么（中文一句话）",
  "source": "完整的改进版 AGX 源码（不是 diff！整份代码，必须含 scene/func _ready/func _update）"
}}

【AGX 语法铁律】
- 运行时实体按 id 直接引用：`player.position.z = player.position.z - 5 * dt`
- `var` 只能绑 add_model，不能绑 add_entity
- 输入是 `input_w` / `input_a` / `input_s` / `input_d` / `input_space`（按住=1）
- 可用属性：position / scale / rotation / color / emissive / spin；相机 camera.distance/height/yaw/target_y/fov
- 加玩法要有目标：用 persist 变量计分、检测坐标到达目标、加发光实体当收集物
- 不要写看不懂的高级语法；封闭词汇表写错会被 validate_agx 当场拒绝
- 源码必须是完整可编译的整份代码，包含 scene 声明和 _ready/_update 两个函数
- **func _ready(): 和 func _update(dt): 必须顶格无缩进**（缩进在 scene 里会编出空场景）"""


def review_game(source: str, trajectory: list, fps: float, image: str | None = None,
                extra: str = "") -> dict[str, Any]:
    """AI 复盘：看画面+玩家轨迹 → 输出完整改进版 AGX 源码。"""
    if not available():
        return {"ok": False, "error": "没配 LLM", "next": "配 LLM_API_KEY 或 llm_config.json"}
    cfg = config()
    sys_p = review_prompt(source, trajectory, fps)
    prompt = "请复盘并改进这个游戏，输出完整 AGX 源码 JSON。目标是提高客观可玩性评分和 learning gain。"
    if extra:
        # extra 可能装的是客观分数，也可能是编译/运行错误——中性措辞，让 AI 自己判断
        prompt += f"\n\n【上一版的客观反馈与诊断】\n{extra}\n\n请据此重新输出完整 AGX 源码。"
    try:
        if cfg.get("protocol") == "anthropic":
            raw = _call_anthropic(cfg, prompt)
        else:
            raw = _call_openai(cfg, prompt, image=image, custom_system=sys_p)
        parsed = _parse_json(raw)
        src = parsed.get("source", "")
        if not src or "func _update" not in src:
            raise ValueError("LLM 没给出完整 AGX 源码（缺 func _update）")
        return {"ok": True, "title": parsed.get("title", "改进"),
                "reason": parsed.get("reason", ""), "preview": parsed.get("preview", ""),
                "source": src}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
