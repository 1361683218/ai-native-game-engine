"""世界状态：ECS 容器 + 规范化导出 + 状态哈希。

这是整个引擎的可信根。所有系统只操作这里的数据；任何时刻都能把整个世界
导出为一段确定的字节，并对它求哈希。哈希一致 == 状态一致，反之亦然。

关键点：
- 实体用字典存组件，组件只放 JSON 可序列化的数据（int/float/str/bool）。
  禁止放对象引用 —— 否则状态无法导出，也无法跨进程比较。
- 导出时按实体 id 排序、字典键排序，消除迭代顺序带来的差异。
- 浮点数在本内核中一律用整数定点数表示（见 platformer 的 SCALE），
  彻底避开跨平台的浮点误差。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from . import rng


class Entity:
    __slots__ = ("id", "components")

    def __init__(self, entity_id: int, **components: Any):
        self.id = entity_id
        self.components = dict(components)

    def get(self, key: str, default: Any = None) -> Any:
        return self.components.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.components[key] = value

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, **self.components}


class World:
    def __init__(self, seed: int = 1):
        self.seed: int = seed & rng.MASK
        self.rng_state: int = self.seed
        self.tick: int = 0
        self.status: str = "running"  # running | won | dead
        self._entities: dict[int, Entity] = {}
        self._next_id: int = 1

    # ---------- 实体管理 ----------
    def spawn(self, **components: Any) -> Entity:
        entity = Entity(self._next_id, **components)
        self._entities[entity.id] = entity
        self._next_id += 1
        return entity

    def destroy(self, entity_id: int) -> None:
        self._entities.pop(entity_id, None)

    def get(self, entity_id: int) -> Entity | None:
        return self._entities.get(entity_id)

    def all(self, kind: str | None = None) -> list[Entity]:
        entities = self._entities.values()
        if kind is not None:
            entities = [e for e in entities if e.get("kind") == kind]
        # 按 id 排序，保证确定性
        return sorted(entities, key=lambda e: e.id)

    def first(self, kind: str) -> Entity | None:
        found = self.all(kind)
        return found[0] if found else None

    # ---------- 随机数 ----------
    def random_int(self, low: int, high: int) -> int:
        value, self.rng_state = rng.next_int(self.rng_state, low, high)
        return value

    # ---------- 状态导出与哈希 ----------
    def export(self) -> dict[str, Any]:
        """导出完整世界的规范化快照。"""
        return {
            "tick": self.tick,
            "seed": self.seed,
            "rng_state": self.rng_state,
            "status": self.status,
            "next_id": self._next_id,
            "entities": [e.to_dict() for e in self.all()],
        }

    def state_bytes(self) -> bytes:
        data = self.export()
        return json.dumps(
            data, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")

    def state_hash(self) -> str:
        return hashlib.sha256(self.state_bytes()).hexdigest()
