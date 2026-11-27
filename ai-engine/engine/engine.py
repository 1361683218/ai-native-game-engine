"""固定时间步引擎。

step() 是唯一的时间推进入口，不接受真实时间参数。这意味着：
- 同样种子 + 同样输入序列 => 同样状态哈希（逐帧可复现）
- 没有"帧率影响物理"的问题，回放和实时运行结果一致
"""
from __future__ import annotations

from collections.abc import Callable, Iterator

from . import platformer
from .state import World


class Engine:
    def __init__(self, seed: int = 1):
        self.seed = seed
        self.world = World(seed)
        platformer.build_level(self.world)

    def step(self, inputs: dict | None = None) -> None:
        platformer.step(self.world, inputs or {})

    def run(self, ticks: int, inputs_fn: Callable[[World], dict] | None = None) -> None:
        for _ in range(ticks):
            if self.world.status != "running":
                break
            self.step(inputs_fn(self.world) if inputs_fn else {})

    def run_inputs(self, input_sequence: Iterator[dict]) -> None:
        """按给定的输入序列逐帧运行，序列耗尽即停止。"""
        for inputs in input_sequence:
            if self.world.status != "running":
                break
            self.step(inputs)

    @property
    def state_hash(self) -> str:
        return self.world.state_hash()

    def export(self) -> dict:
        return self.world.export()
