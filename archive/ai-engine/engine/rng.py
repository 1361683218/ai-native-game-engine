"""确定性伪随机数生成器 (xorshift32)。

为什么要自己实现而不用 Python 内置 random：
- 状态必须可导出、可恢复 —— 这样一次运行的完整起点能被序列化成一个数字。
- 多台机器、多个版本必须算出同样的结果 —— 内置实现的算法不保证跨版本稳定。

RNG 状态是引擎状态的一部分，参与哈希。任何消耗随机数的行为都会改变哈希，
因此"用了随机数"和"不可复现"是两回事。
"""

MASK = 0xFFFFFFFF


def next_state(state: int) -> int:
    """推进一步，返回新的 32 位状态。"""
    x = state & MASK
    # xorshift 在 x=0 时会锁死，给它一个非零默认种子
    if x == 0:
        x = 0x9E3779B9
    x ^= (x << 13) & MASK
    x ^= x >> 17
    x ^= (x << 5) & MASK
    return x & MASK


def next_int(state: int, low: int, high: int) -> tuple[int, int]:
    """返回 [low, high) 区间内的一个整数，以及新的 RNG 状态。"""
    if high <= low:
        raise ValueError("high must be greater than low")
    new_state = next_state(state)
    return low + (new_state % (high - low)), new_state
