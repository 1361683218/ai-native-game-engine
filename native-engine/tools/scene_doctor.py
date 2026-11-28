#!/usr/bin/env python3
"""场景语义体检：AI 建完场景后，在渲染前就知道哪里不对。

和 scene_model.validate() 的分工：
  validate  —— 结构合法性（类型/枚举/上限），保证引擎不崩
  scene_doctor —— 语义合理性（相机穿模/实体埋地/灯光失效/主体出画），保证画面能看

和 diagnose() 的分工：
  diagnose —— 渲染后看像素统计，容易被镂空/夜景误导
  scene_doctor —— 渲染前看几何与配置，确定性判断，不依赖画面

规则刻意保守：只报能确定性推出的结论。启发式判断一律降级为 info，
避免像"开放边误报"那样用噪音淹没真问题。
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from asset_info import describe as describe_asset
from camera_framing import camera_basis, project_bbox

ROOT = Path(__file__).resolve().parent.parent
TRIANGLE_BUDGET = 200_000  # 单场景模型三角形软上限（离屏逐帧渲染，超时风险）


def _scale3(e: dict[str, Any]) -> list[float]:
    s = e.get("scale", [1.0, 1.0, 1.0])
    if isinstance(s, (int, float)):
        return [float(s)] * 3
    if isinstance(s, list) and len(s) == 3:
        return [float(x) for x in s]
    return [1.0, 1.0, 1.0]


def _pos3(e: dict[str, Any]) -> list[float]:
    p = e.get("position", [0.0, 0.0, 0.0])
    if isinstance(p, list) and len(p) == 3:
        return [float(x) for x in p]
    return [0.0, 0.0, 0.0]


def _model_world_bbox(e: dict[str, Any], models: dict[str, str]) -> tuple[list[float], list[float], dict] | None:
    """实体模型 → 世界空间 AABB（引擎是 T*R*S，这里忽略旋转，AABB 会偏保守）。"""
    model = e.get("model")
    if not model:
        return None
    path = ROOT / models.get(model, model)
    if not path.exists():
        return None
    try:
        info = describe_asset(path)
    except Exception:
        return None
    bmin, bmax = info.get("bbox_min"), info.get("bbox_max")
    if not bmin or not bmax:
        return None
    pos, sc = _pos3(e), _scale3(e)
    wmin = [pos[i] + bmin[i] * sc[i] for i in range(3)]
    wmax = [pos[i] + bmax[i] * sc[i] for i in range(3)]
    return wmin, wmax, info


def _point_in_aabb(p: list[float], bmin: list[float], bmax: list[float]) -> bool:
    return all(bmin[i] - 1e-3 <= p[i] <= bmax[i] + 1e-3 for i in range(3))


def examine(scene: dict[str, Any], models: dict[str, str] | None = None) -> dict[str, Any]:
    """体检场景。不修改输入，返回 verdict / findings / suggested_patch。"""
    models = models if models is not None else {}
    findings: list[dict[str, str]] = []

    def add(level: str, code: str, message: str, fix: str) -> None:
        findings.append({"level": level, "code": code, "message": message, "fix": fix})

    patch: dict[str, Any] = {}
    sets: dict[str, Any] = {}

    entities = scene.get("entities", [])
    models_3d = []
    ground_y: float | None = None
    for e in entities:
        if not isinstance(e, dict):
            continue
        if e.get("shape") == "plane":
            gy = _pos3(e)[1]
            ground_y = gy if ground_y is None else min(ground_y, gy)
        bb = _model_world_bbox(e, models)
        if bb:
            models_3d.append((e, bb[0], bb[1], bb[2]))

    # 1) 相机是否在模型内部——确定性穿模，必然是坏画面
    cam = scene.get("camera", {})
    eye, _, _, _ = camera_basis(cam)
    for e, bmin, bmax, _ in models_3d:
        if _point_in_aabb(eye, bmin, bmax):
            add("error", "camera_inside_model",
                f"相机 (眼位 y={eye[1]:.2f}) 在实体 {e.get('id')} 内部，画面会穿模或全是背面",
                f"拉远 camera.distance 或抬高 camera.height；frame_subject(entity_id='{e.get('id')}', apply=true) 可自动取景")
            break

    # 2) 主体埋地——模型底部明显低于地面
    if ground_y is not None:
        for e, bmin, _, _ in models_3d:
            depth = ground_y - bmin[1]
            if depth > max(1.0, ground_y * 0 + 1.0):  # 超过 1 世界单位才算
                add("warning", "entity_buried",
                    f"实体 {e.get('id')} 底部 y={bmin[1]:.2f} 低于地面 {ground_y:.2f}（埋入 {depth:.2f}）",
                    f"把该实体 position.y 提高 {depth:.2f}，或降低地面 position.y")

    # 3) 主体出画 / 过小——复用几何投影，比像素统计可靠
    if models_3d:
        e, bmin, bmax, _ = models_3d[0]
        proj = project_bbox(bmin, bmax, cam)
        if not proj.get("visible"):
            add("warning", "subject_out_of_frame",
                f"主体 {e.get('id')} 的包围盒未完整入画（{proj.get('reason', 'overflow')}）",
                "frame_subject(apply=true) 自动取景；或 verify_video(apply_fix=true) 按轨道修")
        else:
            fill = float(proj.get("fill_y", 0.0))
            if fill < 0.12:
                add("info", "subject_too_small",
                    f"主体 {e.get('id')} 只占画面高度 {fill:.0%}，细节可能看不清",
                    "frame_subject(entity_id, fill=0.8, apply=true) 拉近")
            patch.setdefault("framing_hint", f"{e.get('id')}:fill={fill:.2f}")

    # 4) 点光源够不到任何实体——灯是摆设
    lights = scene.get("lights", [])
    if lights and models_3d:
        centers = [[(bmin[i] + bmax[i]) / 2 for i in range(3)] for _, bmin, bmax, _ in models_3d]
        for light in lights:
            if not isinstance(light, dict):
                continue
            lp = light.get("position")
            if not isinstance(lp, list) or len(lp) != 3:
                continue
            radius = float(light.get("radius", 0.0))
            dmin = min(math.dist(lp, c) for c in centers)
            if radius > 0 and dmin > radius * 2.0:
                add("warning", "light_out_of_reach",
                    f"点光源在 {lp} 距最近主体 {dmin:.1f}，但 radius={radius:.1f}——几乎照不到",
                    f"把 radius 提到 ≥{dmin * 1.2:.1f}，或把灯移近主体")
                break

    # 5) 三角形预算——离屏逐帧渲染，超预算容易超时
    total_tris = sum(int(info.get("triangles", 0)) for _, _, _, info in models_3d)
    if total_tris > TRIANGLE_BUDGET:
        add("warning", "triangle_budget",
            f"模型三角形合计 {total_tris:,}，超过软预算 {TRIANGLE_BUDGET:,}",
            "减面 / 少放几个高模 / 提高 render_video 超时容忍")

    # 6) 雾色与昼夜基调明显冲突——启发式，降级为 info
    fog = scene.get("fog", {})
    sky = scene.get("sky", {})
    fc = fog.get("color") if isinstance(fog, dict) else None
    # 只有程序化天空才有 time_of_day；HDRI 场景 sky=null，按默认 12 判断会误报
    procedural = isinstance(sky, dict) and bool(sky.get("procedural"))
    tod = float(sky.get("time_of_day", 12.0)) if procedural else 12.0
    if procedural and isinstance(fc, list) and len(fc) == 3:
        fluma = 0.2126 * fc[0] + 0.7152 * fc[1] + 0.0722 * fc[2]
        night = tod < 6 or tod > 19
        if night and fluma > 0.45:
            add("info", "fog_daylight_in_night",
                f"夜景（{tod:.1f}时）雾色亮度 {fluma:.2f} 偏亮，地平线可能出现硬边",
                "雾色压暗到接近天空地平色（如 [0.05,0.04,0.06]）")
        elif not night and fluma < 0.08:
            add("info", "fog_night_in_daylight",
                f"白天（{tod:.1f}时）雾色亮度 {fluma:.2f} 偏暗，远景会发灰",
                "雾色调亮到接近天空地平色")

    # 只把确定性修复写进 patch，启发式只给文字建议
    if sets:
        patch["set"] = sets

    errors = [f for f in findings if f["level"] == "error"]
    warnings = [f for f in findings if f["level"] == "warning"]
    verdict = "needs_fixes" if errors else ("review" if warnings else "pass")
    return {
        "verdict": verdict,
        "counts": {"error": len(errors), "warning": len(warnings),
                   "info": len(findings) - len(errors) - len(warnings)},
        "findings": findings,
        "suggested_patch": patch,
        "stats": {"entities": len(entities), "model_entities": len(models_3d),
                  "triangles": total_tris, "camera_eye": [round(x, 2) for x in eye]},
        "next": ("按 error 项修好再渲染；needs_fixes 时画面大概率不可用"
                 if errors else "体检通过，可以 render 看画面"),
    }


if __name__ == "__main__":
    import json
    import sys
    scene = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    print(json.dumps(examine(scene), ensure_ascii=False, indent=2))
