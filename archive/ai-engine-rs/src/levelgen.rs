//! 随机关卡生成器 —— 与 Python levelgen.py 逐字段一致。
//!
//! 所有随机性走独立 xorshift32 状态，不污染世界 RNG。
//! 平台高差/间距限制在跳跃能力内，保证可达。

use serde_json::{json, Map, Value};

use crate::platformer::SCALE;
use crate::rng;

/// (平台数, 最大高差像素, 最大水平间距像素)
/// 实际最大跳高 4.77px，高差保守取 <=3px，间距 <=5px
fn difficulty_spec(name: &str) -> Option<(i64, i64, i64)> {
    match name {
        "easy" => Some((3, 1, 3)),
        "medium" => Some((5, 2, 4)),
        "hard" => Some((7, 3, 5)),
        _ => None,
    }
}

fn comp(pairs: Vec<(&str, Value)>) -> Map<String, Value> {
    pairs.into_iter().map(|(k, v)| (k.to_string(), v)).collect()
}

pub fn generate(seed: i64, difficulty: &str) -> Result<Value, String> {
    let (count, max_dy, max_dx) = difficulty_spec(difficulty)
        .ok_or_else(|| format!("未知难度: {}，可选 easy/medium/hard", difficulty))?;

    let mut state = (seed as u64 & rng::MASK as u64) as u32;
    let mut entities: Vec<Value> = Vec::new();

    entities.push(Value::Object(comp(vec![
        ("kind", json!("platform")),
        ("x", json!(0)),
        ("y", json!(156 * SCALE)),
        ("w", json!(320 * SCALE)),
        ("h", json!(24 * SCALE)),
        ("solid", json!(true)),
    ])));

    let mut x = 16 * SCALE;
    let mut y = 156 * SCALE;  // 与地面顶面齐平
    for _ in 0..count {
        let (dx, s) = rng::next_int(state, 2 * SCALE, max_dx * SCALE);
        state = s;
        let (dy, s) = rng::next_int(state, 0, max_dy * SCALE);
        state = s;
        x += dx;
        y -= dy;
        let (w, s) = rng::next_int(state, 20 * SCALE, 32 * SCALE);
        state = s;
        entities.push(Value::Object(comp(vec![
            ("kind", json!("platform")),
            ("x", json!(x)),
            ("y", json!(y)),
            ("w", json!(w)),
            ("h", json!(4 * SCALE)),
            ("solid", json!(true)),
        ])));
        x += w / 2;
    }

    let goal_x = x;
    let goal_y = y - 16 * SCALE;
    entities.push(Value::Object(comp(vec![
        ("kind", json!("goal")),
        ("x", json!(goal_x)),
        ("y", json!(goal_y)),
        ("w", json!(16 * SCALE)),
        ("h", json!(18 * SCALE)),
    ])));

    // 玩家出生点：在地面上方，靠左
    entities.push(Value::Object(comp(vec![
        ("kind", json!("player")),
        ("x", json!(12 * SCALE)),
        ("y", json!(156 * SCALE - 14 * SCALE)),
        ("w", json!(10 * SCALE)),
        ("h", json!(14 * SCALE)),
        ("vx", json!(0)),
        ("vy", json!(0)),
        ("on_ground", json!(true)),
        ("coyote", json!(4)),
        ("jump_buffer", json!(0)),
        ("facing", json!(1)),
    ])));

    Ok(json!({
        "seed": seed,
        "difficulty": difficulty,
        "platform_count": count + 1,
        "entities": entities,
        "bounds": {"max_dy": max_dy, "max_dx": max_dx}
    }))
}
