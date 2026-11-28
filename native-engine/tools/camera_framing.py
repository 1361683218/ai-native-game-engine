#!/usr/bin/env python3
"""几何级运镜裁切检测：用相机参数 + 模型 bbox 投影，判断主体是否出画。

为什么不用像素统计：塔顶被切掉时中心亮度可能依然很好，grid_luma 检测不到。
几何投影是确定性的——算出 bbox 8 个角点在 NDC 的范围，超出 [-1,1] 就是裁切。

相机约定与 src/renderer.rs::Camera / src/math.rs 完全对齐：
  pitch = atan(camera.height / camera.distance)
  eye   = target + (sin(yaw)cos(pitch)·d, sin(pitch)·d, cos(yaw)cos(pitch)·d)
  right = normalize(up × forward), up = forward × right
  f     = 1/tan(fov_y/2), ndc.x = (dot(p-eye,right)·f/aspect)/(-dot(p-eye,forward))
"""
from __future__ import annotations

import math
from typing import Any


def _sub(a, b): return [a[i] - b[i] for i in range(3)]
def _dot(a, b): return sum(a[i] * b[i] for i in range(3))
def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
def _norm(v):
    n = math.sqrt(_dot(v, v)) or 1.0
    return [x / n for x in v]


def camera_basis(cam: dict[str, Any]) -> tuple[list[float], list[float], list[float], list[float]]:
    """返回 (eye, forward, right, up)，与 Rust Camera::basis 一致。"""
    yaw = math.radians(float(cam.get("yaw", 0.0)))
    dist = max(float(cam.get("distance", 10.0)), 1e-3)
    height = float(cam.get("height", 2.0))
    pitch = math.atan(height / dist)
    pitch = max(0.05, min(1.2, pitch))  # Rust 里的 clamp
    target = [0.0, float(cam.get("target_y", 1.5)), 0.0]
    eye = [
        target[0] + math.sin(yaw) * math.cos(pitch) * dist,
        target[1] + math.sin(pitch) * dist,
        target[2] + math.cos(yaw) * math.cos(pitch) * dist,
    ]
    forward = _norm(_sub(target, eye))
    right = _norm(_cross([0.0, 1.0, 0.0], forward))
    up = _norm(_cross(forward, right))
    return eye, forward, right, up


def project_bbox(bbox_min: list[float], bbox_max: list[float], cam: dict[str, Any],
                 aspect: float = 16.0 / 9.0) -> dict[str, Any]:
    """把世界空间 AABB 的 8 角点投到 NDC，返回包围范围与越界方向。"""
    eye, forward, right, up = camera_basis(cam)
    fov = max(float(cam.get("fov", 45.0)), 1.0)
    f = 1.0 / math.tan(math.radians(fov) / 2.0)
    pts = []
    for i in range(8):
        p = [bbox_min[0] if i & 1 == 0 else bbox_max[0],
             bbox_min[1] if i & 2 == 0 else bbox_max[1],
             bbox_min[2] if i & 4 == 0 else bbox_max[2]]
        v = _sub(p, eye)
        # forward 指向 target；相机前方 dot(v,forward)>0。
        # 透视矩阵 cols[2][3]=-1 使 w_clip = -z_view = dot(v,forward)，即透视除法的 depth。
        depth = _dot(v, forward)
        if depth <= 1e-6:
            return {"visible": False, "reason": "behind_camera", "depth": round(depth, 3),
                    "ndc": {}, "overflow": ["behind"], "fill_y": 0.0, "fill_x": 0.0,
                    "depth_range": [round(depth, 2), round(depth, 2)]}
        pts.append((_dot(v, right) * f / aspect / depth, _dot(v, up) * f / depth, depth))
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    xmin, xmax, ymin, ymax = min(xs), max(xs), min(ys), max(ys)
    issues = []
    if ymax > 1.0: issues.append("top")
    if ymin < -1.0: issues.append("bottom")
    if xmin < -1.0: issues.append("left")
    if xmax > 1.0: issues.append("right")
    return {
        "visible": not issues,
        "ndc": {"xmin": round(xmin, 3), "xmax": round(xmax, 3),
                "ymin": round(ymin, 3), "ymax": round(ymax, 3)},
        "overflow": issues,
        "fill_y": round((ymax - ymin) / 2.0, 3),
        "fill_x": round((xmax - xmin) / 2.0, 3),
        "depth_range": [round(min(p[2] for p in pts), 2), round(max(p[2] for p in pts), 2)],
    }


def suggest_fix(bbox_min: list[float], bbox_max: list[float], cam: dict[str, Any],
                margin: float = 1.08) -> dict[str, float]:
    """给出让主体完整入画的相机参数：按垂直/水平占屏取大者推远，中心对齐 target_y。"""
    w = bbox_max[0] - bbox_min[0]
    h = bbox_max[1] - bbox_min[1]
    d = bbox_max[2] - bbox_min[2]
    cy = (bbox_min[1] + bbox_max[1]) / 2.0
    fov = max(float(cam.get("fov", 45.0)), 1.0)
    f = 1.0 / math.tan(math.radians(fov) / 2.0)
    aspect = 16.0 / 9.0
    # ndc.y = (Δy·f)/depth。depth 是角点到 eye 的前向距离，不是 camera.distance：
    # 朝向相机的角点会更近（约 d - 半径），投影更大。用最近角点深度做保守估计。
    radius = max(w, d) / 2.0
    need_h = h / 2.0 * f * margin + radius
    need_w = radius * f * aspect * margin + radius
    distance = max(need_h, need_w, 1.0)
    pitch = math.atan(float(cam.get("height", 2.0)) / max(float(cam.get("distance", 10.0)), 1e-3))
    pitch = max(0.05, min(1.2, pitch))
    return {
        "camera.distance": round(distance, 3),
        "camera.height": round(distance * math.sin(pitch), 3),
        "camera.target_y": round(cy, 3),
    }
