"""AI 原生游戏引擎 L0 内核。

设计原则：确定性 > 表现力。渲染是可选的，验证是内核。
"""

from .state import World
from .engine import Engine

__all__ = ["World", "Engine"]
