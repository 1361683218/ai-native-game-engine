"""声明式场景清单 —— AI 用 JSON 描述游戏，引擎负责渲染。

AI 不写 three.js 代码，只产出 scene.json。引擎读它构建场景。
这是"为 AI 而生"的核心：把 Fable 5.2 级质感固化成可调用字段。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

# 可用预设（与 runtime/presets.js 对应）
PRESETS: dict[str, list[str]] = {
    "atmosphere": ["mist-mountain", "rain-harbor", "dawn-valley", "neon-night"],
    "terrain": ["rolling-hills", "island", "canyon"],
    "water": ["reflective", "shallow", "mountain-lake"],
    "foliage": ["wind-grass", "pine-forest", "bamboo"],
    "postfx": ["cinematic", "ink-wash", "vibrant"],
    "feel": ["action", "explore"],
}

DEFAULT_SCENE: dict[str, Any] = {
    "title": "Untitled Game",
    "atmosphere": "mist-mountain",
    "terrain": "rolling-hills",
    "water": "mountain-lake",
    "foliage": ["wind-grass"],
    "postfx": "cinematic",
    "feel": "explore",
    "entities": [],
    "goal": "到达终点",
    "controls": "WASD 移动，鼠标转视角",
}


class Scene:
    """可变的场景构建器。AI 通过方法调用逐层构建，每次可导出快照。"""

    def __init__(self, initial: dict[str, Any] | None = None) -> None:
        self.data = copy.deepcopy(DEFAULT_SCENE)
        if initial:
            self.data.update(copy.deepcopy(initial))
        self.history: list[str] = []

    def set(self, key: str, value: Any) -> "Scene":
        if key == "foliage":
            if not isinstance(value, list):
                raise ValueError("foliage 必须是数组")
            for item in value:
                if item not in PRESETS["foliage"]:
                    raise ValueError(f"未知植被预设 {item}，可选 {PRESETS['foliage']}")
        elif key in PRESETS and value is not None and value not in PRESETS[key]:
            raise ValueError(f"未知预设 {key}={value}，可选 {PRESETS[key]}")
        self.data[key] = value
        self.history.append(f"set {key}={value}")
        return self

    def add_entity(self, id: str, shape: str = "humanoid", color: str = "#d8a878",
                   x: float = 0, y: float = 0, z: float = 0, **extra: Any) -> "Scene":
        entity = {"id": id, "shape": shape, "color": color, "x": x, "y": y, "z": z}
        entity.update(extra)
        self.data["entities"].append(entity)
        self.history.append(f"add_entity {id}")
        return self

    def remove_entity(self, id: str) -> "Scene":
        self.data["entities"] = [e for e in self.data["entities"] if e["id"] != id]
        self.history.append(f"remove_entity {id}")
        return self

    def to_dict(self) -> dict[str, Any]:
        return copy.deepcopy(self.data)

    def save(self, path: str | Path) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: str | Path) -> "Scene":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(data)


def validate_scene(data: dict[str, Any]) -> list[str]:
    """场景自检：返回问题列表，空列表表示通过。"""
    problems = []
    for key, options in PRESETS.items():
        if key not in data:
            continue
        value = data[key]
        if key == "foliage":
            # foliage 是列表
            if not isinstance(value, list):
                problems.append(f"foliage 必须是数组，实际 {value!r}")
            else:
                for item in value:
                    if item not in options:
                        problems.append(f"foliage 含未知预设 {item}，可选 {options}")
        elif value is not None and value not in options:
            problems.append(f"{key}={value} 不在可选预设 {options}")
    ids = [e.get("id") for e in data.get("entities", [])]
    if len(ids) != len(set(ids)):
        problems.append("实体 id 重复")
    if not data.get("goal"):
        problems.append("缺少 goal（玩家目标说明）")
    if not data.get("controls"):
        problems.append("缺少 controls（操作说明）")
    return problems
