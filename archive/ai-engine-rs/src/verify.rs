//! 验证层：跨语言一致性 + 不变量断言 + bot 通关。

use std::path::Path;

use serde_json::{json, Value};

use crate::engine::Engine;
use crate::platformer::{Inputs, SCALE, WORLD_H, WORLD_W};
use crate::state::World;

/// 依据 pattern 复现 Python 端的输入序列。
fn inputs_for(pattern: &str, tick: i64) -> Inputs {
    match pattern {
        "right" => Inputs {
            right: true,
            ..Default::default()
        },
        "jump_cycle" => Inputs {
            right: true,
            jump: (tick % 48) < 4,
            ..Default::default()
        },
        "mixed" => {
            let cycle = tick % 6;
            Inputs {
                right: matches!(cycle, 0 | 1 | 2),
                left: cycle == 4,
                jump: matches!(cycle, 2 | 5),
            }
        }
        _ => Inputs::default(),
    }
}

/// 脚本 bot：向右跑，周期跳跃。与 Python scripted_bot 一致。
pub fn scripted_bot(engine: &mut Engine, max_ticks: i64) -> Value {
    for _ in 0..max_ticks {
        if engine.world.status != "running" {
            break;
        }
        let tick = engine.world.tick;
        engine.step(Inputs {
            right: true,
            jump: (tick % 48) < 4,
            ..Default::default()
        });
    }
    serde_json::json!({
        "ok": engine.world.status == "won",
        "status": engine.world.status,
        "ticks": engine.world.tick,
        "state_hash": engine.state_hash(),
    })
}

#[derive(Debug)]
pub struct ParityResult {
    pub name: String,
    pub expected_hash: String,
    pub actual_hash: String,
    pub expected_state: Value,
    pub actual_state: Value,
    pub status: String,
}

impl ParityResult {
    pub fn hash_matches(&self) -> bool {
        self.expected_hash == self.actual_hash
    }

    pub fn state_matches(&self) -> bool {
        self.expected_state == self.actual_state
    }
}

/// 读取 Python 导出的向量，逐条重放，对比状态哈希与完整状态。
pub fn check_parity(vectors_path: &Path) -> Result<Vec<ParityResult>, String> {
    let text = std::fs::read_to_string(vectors_path)
        .map_err(|e| format!("无法读取 {}: {}", vectors_path.display(), e))?;
    let vectors: Vec<Value> = serde_json::from_str(&text)
        .map_err(|e| format!("无法解析 {}: {}", vectors_path.display(), e))?;

    let mut results = Vec::new();
    for vector in vectors {
        let name = vector["name"].as_str().unwrap_or("?").to_string();
        let seed = vector["seed"].as_i64().unwrap_or(1);
        let pattern = vector["pattern"].as_str().unwrap_or("idle");
        let frames = vector["frames"].as_i64().unwrap_or(0);

        let mut engine = Engine::new(seed);
        if pattern == "bot" {
            scripted_bot(&mut engine, 1200);
        } else {
            for tick in 0..frames {
                if engine.world.status != "running" {
                    break;
                }
                engine.step(inputs_for(pattern, tick));
            }
        }

        results.push(ParityResult {
            name,
            expected_hash: vector["state_hash"].as_str().unwrap_or("").to_string(),
            actual_hash: engine.state_hash(),
            expected_state: vector["state"].clone(),
            actual_state: engine.world.export(),
            status: engine.world.status.clone(),
        });
    }
    Ok(results)
}

/// 读取 Python 导出的工具向量，逐条重放工具调用，对比返回结果。
/// 这验证"AI 看到的接口"在两种语言里行为一致。
pub fn check_tool_parity(vectors_path: &Path) -> Result<Vec<(String, bool, String)>, String> {
    let text = std::fs::read_to_string(vectors_path)
        .map_err(|e| format!("无法读取 {}: {}", vectors_path.display(), e))?;
    let vectors: Vec<Value> = serde_json::from_str(&text)
        .map_err(|e| format!("无法解析 {}: {}", vectors_path.display(), e))?;

    let mut results = Vec::new();
    for vector in vectors {
        let name = vector["name"].as_str().unwrap_or("?").to_string();
        let seed = vector["seed"].as_i64().unwrap_or(1);
        let mut engine = Engine::new(seed);
        let mut all_match = true;
        let mut detail = String::new();
        let mut last_level: Option<Value> = None;

        if let Some(calls) = vector["calls"].as_array() {
            for entry in calls {
                let tool = entry["tool"].as_str().unwrap_or("");
                let expected = &entry["result"];
                let mut args = entry.get("args").cloned().unwrap_or(json!({}));
                // 解析对上一步生成结果的引用
                if let Some(obj) = args.as_object_mut() {
                    if obj.get("entities").and_then(Value::as_str) == Some("__PREVIOUS_LEVEL__") {
                        if let Some(level) = &last_level {
                            obj.insert("entities".to_string(), level.clone());
                        }
                    }
                }
                let arguments = Some(&args);
                let actual = crate::tools::call_tool(&mut engine, tool, arguments);
                if tool == "generate_level" && actual.get("ok") == Some(&json!(true)) {
                    last_level = Some(actual["level"]["entities"].clone());
                }
                if actual != *expected {
                    all_match = false;
                    detail = format!(
                        "工具 {} 返回不一致\n  expected: {}\n  actual:   {}",
                        tool,
                        serde_json::to_string(expected).unwrap_or_default(),
                        serde_json::to_string(&actual).unwrap_or_default()
                    );
                    break;
                }
            }
        }
        results.push((name, all_match, detail));
    }
    Ok(results)
}

/// 不变量断言，全部通过才允许合并。
pub fn run_assertions(world: &World) -> Vec<(&'static str, bool, String)> {
    let mut out = Vec::new();

    let player = world.first("player");
    match player {
        None => out.push(("player_alive", false, "玩家实体不存在".into())),
        Some(p) if world.status == "dead" => out.push((
            "player_alive",
            false,
            format!("玩家死亡，位置 ({}, {})", p.get_i64("x"), p.get_i64("y")),
        )),
        Some(_) => out.push(("player_alive", true, "玩家存活".into())),
    }

    if let Some(p) = player {
        let (x, y) = (p.get_i64("x"), p.get_i64("y"));
        let ok = x >= -SCALE && x <= WORLD_W && y >= -4 * SCALE && y <= WORLD_H + 8 * SCALE;
        out.push((
            "in_bounds",
            ok,
            if ok {
                "玩家在世界范围内".into()
            } else {
                format!("玩家越界: ({}, {})", x, y)
            },
        ));
    }

    let hash_stable = world.state_hash() == world.state_hash();
    out.push((
        "hash_stable",
        hash_stable,
        if hash_stable {
            format!("哈希稳定 {}...", &world.state_hash()[..12])
        } else {
            "哈希不稳定".into()
        },
    ));

    out
}
