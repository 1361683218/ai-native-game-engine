//! 关卡优化管线 —— 与 Python pipeline.py 逐轮一致。
//!
//! 生成 → 评估 → 判定 → 派生新种子重试，直到达标或耗尽迭代次数。

use serde_json::{json, Value};

use crate::levelgen;
use crate::playability::evaluate_level;
use crate::rng;

pub fn optimize_level(
    seed: i64,
    difficulty: &str,
    target_ticks: i64,
    tolerance: f64,
    max_iterations: i64,
) -> Result<Value, String> {
    if max_iterations < 1 {
        return Err("max_iterations 必须 >= 1".to_string());
    }
    if target_ticks < 1 {
        return Err("target_ticks 必须 >= 1".to_string());
    }

    let mut state = (seed as u64 & rng::MASK as u64) as u32;
    let mut history = Vec::new();
    let mut best: Option<Value> = None;
    let mut reached = false;

    for iteration in 1..=max_iterations {
        if iteration > 1 {
            let (_, next) = rng::next_int(state, 1, 1 << 30);
            state = next;
        }
        let current_seed = (state as u64 & rng::MASK as u64) as i64;

        let level = levelgen::generate(current_seed, difficulty)?;
        let outcome = evaluate_level(&level, 1200);

        let playable = outcome["playable"] == json!(true);
        let ticks = if playable { outcome["ticks"].as_i64() } else { None };
        let score = if playable { 100.0 } else { 0.0 };
        let within = ticks.map_or(false, |t| {
            ((t - target_ticks) as f64).abs() <= target_ticks as f64 * tolerance
        });
        let accepted = playable && within;

        let record = json!({
            "iteration": iteration,
            "seed": current_seed,
            "playable": playable,
            "ticks": ticks,
            "score": score,
            "within_target": within,
            "accepted": accepted
        });

        if accepted {
            reached = true;
            best = Some(record.clone());
            history.push(record);
            break;
        }

        if playable {
            if let Some(t) = ticks {
                let best_dist = best.as_ref()
                    .and_then(|b| b["ticks"].as_i64())
                    .map(|bt| (bt - target_ticks).abs())
                    .unwrap_or(i64::MAX);
                if (t - target_ticks).abs() < best_dist {
                    best = Some(record.clone());
                }
            }
        }
        history.push(record);
    }

    let level_entities = match (&best, reached) {
        (Some(b), true) => {
            let s = b["seed"].as_i64().unwrap_or(seed);
            Some(levelgen::generate(s, difficulty)?["entities"].clone())
        }
        _ => None,
    };

    Ok(json!({
        "seed": seed,
        "difficulty": difficulty,
        "target_ticks": target_ticks,
        "tolerance": tolerance,
        "max_iterations": max_iterations,
        "reached": reached,
        "iterations": history.len(),
        "best": best,
        "history": history,
        "level": level_entities
    }))
}
