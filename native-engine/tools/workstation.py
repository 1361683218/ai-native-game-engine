#!/usr/bin/env python3
"""P3 工位状态机：按状态发工具，证书是工位间唯一输入。

解决"屋子里工具书太多"——AI 不再一次看到全部 80 个工具，而是：
  requirement → creation → validation → publishing → done
每个工位最多 8 个工具，只有上一工位的证书通过结构校验才推进。

用法：
  python3 tools/workstation.py start --goal "做一个可玩的收集游戏"
  python3 tools/workstation.py tools --state creation
  python3 tools/workstation.py advance --state requirement --cert '{"goal":...,"success_criteria":[...]}'
  from tools.workstation import start, advance, tools_for
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import capsule as C  # noqa: E402

# 每工位工具数上限——超过就退化成"一屋子工具"，违背按需取用原则。
MAX_TOOLS_PER_STATION = 8

STATES: dict[str, dict[str, Any]] = {
    "requirement": {
        "tools": ["search", "list_capabilities", "guide_start", "guide_answer"],
        "certificate": "spec_certificate",
        "required": ["goal", "success_criteria"],
        "next": "creation",
        "instruction": "查能力与约束，输出规格证书：goal + success_criteria",
        "turn_reminder": "先查真实能力再定规格，success_criteria 不凭记忆写",
    },
    "creation": {
        "tools": ["compile_scene", "save_agix", "gene_compose", "composer_presets",
                  "load_template", "patch_scene"],
        "certificate": "source_certificate",
        "required": ["source", "name", "spec_digest"],
        "next": "validation",
        "instruction": "用规格证书生成 AGX 源码，输出源码证书（含上游 spec_digest）",
        "turn_reminder": "源码来自真工具，spec_digest 抄上一张证书的 certificate_digest",
    },
    "validation": {
        "tools": ["validate_agix", "playability_check", "long_run_check",
                  "adversarial_check", "contract_checklist"],
        "certificate": "behavior_certificate",
        "required": ["verified", "fitness", "source_sha12"],
        "next": "publishing",
        "instruction": "体检源码，verified=true 且 fitness/source_sha12 齐全才能进发布工位",
        "turn_reminder": "fitness/source_sha12 取自体检工具真值，不填假数",
    },
    "publishing": {
        "tools": ["publish_game", "capsule_verify", "player_runtime"],
        "certificate": "publish_certificate",
        "required": ["schema", "digest", "capsule_digest", "visibility", "language"],
        "next": "done",
        "instruction": "一键发布并复核，输出 agx-publish/1 发布证书",
        "turn_reminder": "private 不进公开索引；发布证书取自真实 manifest，不自己编 digest",
    },
    "done": {
        "tools": ["gene_list", "capsule_affected", "player_runtime"],
        "certificate": None,
        "required": [],
        "next": None,
        "instruction": "已发布：用血缘反查分账，或再用玩家端加载验证",
        "turn_reminder": "已发布：verify 整链，血缘反查分账",
    },
}

START_STATE = "requirement"


def _station(state: str) -> dict[str, Any]:
    info = STATES.get(state)
    if info is None:
        raise KeyError(f"未知工位 '{state}'，可用: {', '.join(STATES)}")
    return info


def tools_for(state: str) -> dict[str, Any]:
    """AI 查当前工位可用工具——不发全量工具清单。"""
    try:
        info = _station(state)
    except KeyError as e:
        return {"ok": False, "error": str(e), "next": "workstation(action='tools') 查看工位"}
    return {
        "ok": True,
        "state": state,
        "tools": list(info["tools"]),
        "certificate_required": info["certificate"],
        "required_fields": list(info["required"]),
        "instruction": info["instruction"],
        "turn_reminder": info["turn_reminder"],
        "tool_budget": MAX_TOOLS_PER_STATION,
    }


def start(goal: str) -> dict[str, Any]:
    if not isinstance(goal, str) or not goal.strip():
        return {"ok": False, "error": "goal 不能为空",
                "next": "写清要做什么，再进需求工位"}
    view = tools_for(START_STATE)
    view["goal"] = goal.strip()
    view["next"] = "产出规格证书后调用 workstation(action='advance', state='requirement', certificate=...)"
    return view


def _bad(state: str, errors: list[str]) -> dict[str, Any]:
    return {"ok": False, "state": state, "errors": errors,
            "next": f"补齐 {STATES[state]['certificate']} 的必填字段后再推进，不跳工位"}


def validate_certificate(state: str, certificate: Any) -> tuple[dict[str, Any] | None, list[str]]:
    """校验工位证书结构并补内容哈希；不验证证书声称的事实（那是体检工位的事）。"""
    info = _station(state)
    errors: list[str] = []
    if not isinstance(certificate, dict):
        return None, ["证书必须是 JSON 对象"]
    for key in info["required"]:
        v = certificate.get(key)
        if v is None or v == "" or v == [] or v == {}:
            errors.append(f"证书缺必填字段 '{key}'")

    if state == "requirement":
        sc = certificate.get("success_criteria")
        if sc is not None and (not isinstance(sc, list) or not all(isinstance(x, str) and x for x in sc)):
            errors.append("success_criteria 必须是非空字符串数组")
    elif state == "creation":
        src = certificate.get("source")
        if src is not None and (not isinstance(src, str) or not src.strip()):
            errors.append("source 必须是非空 AGX 源码字符串")
        sd = certificate.get("spec_digest")
        if sd is not None and (not isinstance(sd, str) or len(sd) != 64):
            errors.append("spec_digest 必须是上游规格证书的 64 位 digest")
    elif state == "validation":
        if certificate.get("verified") is not True:
            errors.append("verified 必须为 true")
        fit = certificate.get("fitness")
        if fit is not None and (isinstance(fit, bool) or not isinstance(fit, (int, float))):
            errors.append("fitness 必须是数字")
        sh = certificate.get("source_sha12")
        if sh is not None and (not isinstance(sh, str) or len(sh) != 12):
            errors.append("source_sha12 必须是 12 位短哈希")
    elif state == "publishing":
        if certificate.get("schema") != "agx-publish/1":
            errors.append("schema 必须是 agx-publish/1")
        for key in ("digest", "capsule_digest"):
            v = certificate.get(key)
            if v is not None and (not isinstance(v, str) or len(v) != 64):
                errors.append(f"{key} 必须是 64 位 digest")
        lang = certificate.get("language")
        if lang is not None and not isinstance(lang, dict):
            errors.append("language 必须是对象（dialect / capability_tier）")

    if errors:
        return None, errors

    core = {k: v for k, v in certificate.items()
            if k not in ("certificate_digest", "certificate_kind")}
    normalized = dict(core)
    normalized["certificate_kind"] = info["certificate"]
    normalized["certificate_digest"] = C.sha256_obj(core)
    return normalized, []


def advance(state: str, certificate: Any) -> dict[str, Any]:
    """证书通过才推进到下一工位，并返回下一工位的工具集。"""
    try:
        info = _station(state)
    except KeyError as e:
        return {"ok": False, "error": str(e), "next": "workstation(action='tools') 查看工位"}
    if info["next"] is None:
        return {"ok": True, "state": "done", "done": True,
                "next": "已发布，工位链结束"}

    normalized, errors = validate_certificate(state, certificate)
    if errors:
        return _bad(state, errors)

    next_state = info["next"]
    view = tools_for(next_state)
    view["from"] = state
    view["certificate"] = normalized
    if next_state == "done":
        view["done"] = True
        view["next"] = "工位链完成"
    else:
        view["next"] = f"在 {next_state} 工位用这批工具产出 {STATES[next_state]['certificate']}"
    return view


def _cli() -> None:
    ap = argparse.ArgumentParser(description="P3 工位状态机：按状态发工具，证书交接")
    ap.add_argument("action", choices=["start", "tools", "advance"])
    ap.add_argument("--goal", help="start 用：目标描述")
    ap.add_argument("--state", default=START_STATE, help="tools/advance 用：当前工位")
    ap.add_argument("--cert", help="advance 用：证书 JSON 字符串或 @文件路径")
    args = ap.parse_args()

    if args.action == "start":
        r = start(args.goal or "")
    elif args.action == "tools":
        r = tools_for(args.state)
    else:
        cert_text = args.cert or ""
        if cert_text.startswith("@"):
            cert_text = Path(cert_text[1:]).read_text(encoding="utf-8")
        try:
            cert = json.loads(cert_text) if cert_text else None
        except ValueError as e:
            r = {"ok": False, "error": f"证书不是合法 JSON: {e}"}
        else:
            r = advance(args.state, cert)
    print(json.dumps(r, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _cli()
