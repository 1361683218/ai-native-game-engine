//! 可玩性度量 —— 与 Python playability.py 指标一致。

use serde_json::{json, Value};

use crate::engine::Engine;
use crate::levelgen;
use crate::tools::call_tool;
use crate::verify::scripted_bot;

pub fn evaluate_level(level: &Value, max_ticks: i64) -> Value {
    // 与 Python evaluate_level 一致：评估引擎固定用 seed=1
    let mut engine = Engine::new(1);

    let entities = match level["entities"].as_array() {
        Some(e) => e,
        None => return json!({"ok": false, "error": "entities 缺失", "playable": false}),
    };
    let load = call_tool(&mut engine, "load_level", Some(&json!({"entities": entities})));
    if load["ok"] != json!(true) {
        return json!({"ok": false, "error": load["error"].clone(), "playable": false});
    }
    let result = scripted_bot(&mut engine, max_ticks);
    let won = result["ok"] == json!(true);
    let death = result["status"] == json!("dead");
    let timeout = result["status"] == json!("running");

    json!({
        "ok": true,
        "playable": won,
        "status": result["status"],
        "ticks": result["ticks"],
        "death": death,
        "timeout": timeout,
        "state_hash": result["state_hash"]
    })
}

pub fn evaluate_batch(seeds: &[i64], difficulty: &str, max_ticks: i64) -> Value {
    let mut results = Vec::new();
    for seed in seeds {
        let level = match levelgen::generate(*seed, difficulty) {
            Ok(l) => l,
            Err(e) => {
                results.push(json!({"seed": seed, "ok": false, "error": e, "playable": false}));
                continue;
            }
        };
        let outcome = evaluate_level(&level, max_ticks);
        let mut entry = serde_json::Map::new();
        entry.insert("seed".to_string(), json!(seed));
        if let Some(obj) = outcome.as_object() {
            for (k, v) in obj {
                entry.insert(k.clone(), v.clone());
            }
        }
        results.push(Value::Object(entry));
    }

    let total = results.len() as f64;
    let wins = results.iter().filter(|r| r["playable"] == json!(true)).count();
    let deaths = results.iter().filter(|r| r["death"] == json!(true)).count();
    let timeouts = results.iter().filter(|r| r["timeout"] == json!(true)).count();
    let win_ticks: Vec<i64> = results
        .iter()
        .filter(|r| r["playable"] == json!(true))
        .filter_map(|r| r["ticks"].as_i64())
        .collect();
    let avg_ticks = if win_ticks.is_empty() {
        None
    } else {
        Some(win_ticks.iter().sum::<i64>() as f64 / win_ticks.len() as f64)
    };
    let win_rate = if total > 0.0 { wins as f64 / total } else { 0.0 };
    let score = (win_rate * 100.0 - deaths as f64 * 2.0 - timeouts as f64 * 2.0)
        .max(0.0)
        .min(100.0);

    json!({
        "difficulty": difficulty,
        "total": results.len(),
        "wins": wins,
        "deaths": deaths,
        "timeouts": timeouts,
        "win_rate": (win_rate * 10000.0).round() / 10000.0,
        "avg_ticks": avg_ticks.map(|v| (v * 100.0).round() / 100.0),
        "score": (score * 100.0).round() / 100.0,
        "results": results
    })
}
