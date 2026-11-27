//! 确定性伪随机数生成器 (xorshift32)，与 Python 版逐位一致。

pub const MASK: u32 = 0xFFFF_FFFF;

/// 推进一步，返回新的 32 位状态。
pub fn next_state(state: u32) -> u32 {
    let mut x = state & MASK;
    if x == 0 {
        x = 0x9E37_79B9;
    }
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    x & MASK
}

/// 返回 [low, high) 区间内的整数，以及新的 RNG 状态。
/// Python 版: low + (new_state % (high - low))，u32 取模后恒为非负，语义一致。
pub fn next_int(state: u32, low: i64, high: i64) -> (i64, u32) {
    if high <= low {
        panic!("high must be greater than low");
    }
    let new_state = next_state(state);
    let value = low + (new_state as i64 % (high - low));
    (value, new_state)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn seed_one_sequence() {
        let mut s = 1u32;
        let expected = [270369, 67634689, 2647435461, 307599695];
        for e in expected {
            s = next_state(s);
            assert_eq!(s, e);
        }
    }

    #[test]
    fn zero_seed_does_not_lock() {
        let s = next_state(0);
        assert_ne!(s, 0);
    }
}
