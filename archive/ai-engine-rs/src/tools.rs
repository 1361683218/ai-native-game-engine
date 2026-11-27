//! AI 可调用的工具层 —— 与 Python tools.py 协议完全一致。
//!
//! 引擎不暴露内部对象给 AI，只暴露 6 个带 JSON Schema 的工具。
//! 错误也以结构化 JSON 返回，不 panic，让 AI 能自行处理。

use serde_json::{json, Map, Value};

use crate::engine::Engine;
use crate::platformer;
use crate::state::World;

/// 工具 schema。AI 读它就知道怎么调用，将来直接映射成 MCP tools/list。
pub fn tool_schemas() -> Vec<Value> {
    vec![
        json!({
            "name": "reset",
            "description": "用指定种子重置世界到初始关卡。种子相同则世界完全相同。",
            "parameters": {
                "type": "object",
                "properties": {"seed": {"type": "integer", "description": "随机种子"}},
                "required": ["seed"]
            }
        }),
        json!({
            "name": "step",
            "description": "推进 N 帧。inputs 是逐帧输入覆盖表：left/right/jump 为布尔值。",
            "parameters": {
                "type": "object",
                "properties": {
                    "ticks": {"type": "integer", "minimum": 1, "maximum": 10000},
                    "inputs": {
                        "type": "object",
                        "properties": {
                            "left": {"type": "boolean"},
                            "right": {"type": "boolean"},
                            "jump": {"type": "boolean"}
                        }
                    }
                },
                "required": ["ticks"]
            }
        }),
        json!({
            "name": "query",
            "description": "查询世界中的实体。可按 kind 过滤，返回实体组件的 JSON 列表。",
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "description": "实体类型，如 player/platform/goal"},
                    "fields": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "只返回指定字段，省略则返回全部"
                    }
                }
            }
        }),
        json!({
            "name": "spawn",
            "description": "在世界里生成一个新实体。组件必须是 JSON 可序列化的键值对。",
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string"},
                    "components": {"type": "object", "description": "实体的组件字典"}
                },
                "required": ["kind", "components"]
            }
        }),
        json!({
            "name": "get_state",
            "description": "返回完整世界的规范化状态快照（含状态哈希）。用于验证与存档。",
            "parameters": {"type": "object", "properties": {}}
        }),
        json!({
            "name": "get_status",
            "description": "返回当前对局状态：running / won / dead，以及 tick 数。",
            "parameters": {"type": "object", "properties": {}}
        }),
        json!({
            "name": "render",
            "description": "把当前世界渲染成 ASCII 画面（80x24）。@ 玩家 / # 平台 / G 终点 / . 空地。渲染不进入状态哈希。",
            "parameters": {"type": "object", "properties": {}}
        }),
        json!({
            "name": "render_ansi",
            "description": "彩色 ANSI 渲染（80x24），按实体类型着色。渲染不进入状态哈希。",
            "parameters": {"type": "object", "properties": {}}
        }),
        json!({
            "name": "generate_level",
            "description": "按种子和难度生成关卡布局（不修改世界）。返回实体列表，可用 load_level 落地。",
            "parameters": {
                "type": "object",
                "properties": {
                    "seed": {"type": "integer", "description": "随机种子"},
                    "difficulty": {
                        "type": "string",
                        "enum": ["easy", "medium", "hard"],
                        "description": "难度"
                    }
                },
                "required": ["seed", "difficulty"]
            }
        }),
        json!({
            "name": "load_level",
            "description": "把 generate_level 返回的实体列表落地到世界（清空现有实体后重建）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "entities": {"type": "array", "items": {"type": "object"}}
                },
                "required": ["entities"]
            }
        }),
        json!({
            "name": "evaluate_levels",
            "description": "批量评估关卡可玩性：通关率、平均步数、死亡率、综合分数。不修改当前世界。",
            "parameters": {
                "type": "object",
                "properties": {
                    "seeds": {"type": "array", "items": {"type": "integer"}},
                    "difficulty": {"type": "string", "enum": ["easy", "medium", "hard"]},
                    "max_ticks": {"type": "integer", "description": "每关最大帧数"}
                },
                "required": ["seeds", "difficulty"]
            }
        }),
        json!({
            "name": "optimize_level",
            "description": "关卡优化管线：生成→评估→判定→换种子重试，直到达标。返回最佳关卡和完整迭代历史。",
            "parameters": {
                "type": "object",
                "properties": {
                    "seed": {"type": "integer", "description": "起始种子"},
                    "difficulty": {"type": "string", "enum": ["easy", "medium", "hard"]},
                    "target_ticks": {"type": "integer", "description": "期望通关步数"},
                    "tolerance": {"type": "number", "description": "允许偏差比例，默认 0.15"},
                    "max_iterations": {"type": "integer", "description": "最多迭代轮数，默认 8"}
                },
                "required": ["seed", "difficulty", "target_ticks"]
            }
        }),
    ]
}

fn arg_i64(args: &Map<String, Value>, key: &str, default: i64) -> i64 {
    args.get(key)
        .and_then(Value::as_i64)
        .unwrap_or(default)
}

fn inputs_from(value: Option<&Value>) -> platformer::Inputs {
    let Some(value) = value else {
        return platformer::Inputs::default();
    };
    let obj = match value.as_object() {
        Some(o) => o,
        None => return platformer::Inputs::default(),
    };
    let get = |k: &str| obj.get(k).and_then(Value::as_bool).unwrap_or(false);
    platformer::Inputs {
        left: get("left"),
        right: get("right"),
        jump: get("jump"),
    }
}

fn do_reset(engine: &mut Engine, args: &Map<String, Value>) -> Value {
    let seed = arg_i64(args, "seed", 1);
    engine.seed = seed;
    let mut world = World::new(seed);
    platformer::build_level(&mut world);
    engine.world = world;
    json!({"ok": true, "seed": seed, "state_hash": engine.state_hash()})
}

fn do_step(engine: &mut Engine, args: &Map<String, Value>) -> Value {
    let ticks = arg_i64(args, "ticks", 1);
    let inputs = inputs_from(args.get("inputs"));
    engine.run(ticks, |_| inputs);
    json!({
        "ok": true,
        "ticks": ticks,
        "status": engine.world.status,
        "tick": engine.world.tick,
        "state_hash": engine.state_hash()
    })
}

fn do_query(engine: &Engine, args: &Map<String, Value>) -> Value {
    let kind = args.get("kind").and_then(Value::as_str);
    let fields: Option<Vec<&str>> = args.get("fields").and_then(Value::as_array).map(|arr| {
        arr.iter()
            .filter_map(Value::as_str)
            .collect()
    });

    let entities: Vec<Value> = engine
        .world
        .all(kind)
        .iter()
        .map(|e| {
            let full = e.to_value();
            match &fields {
                Some(keys) => {
                    let mut filtered = Map::new();
                    if let Some(obj) = full.as_object() {
                        for (k, v) in obj {
                            if keys.contains(&k.as_str()) || k == "id" {
                                filtered.insert(k.clone(), v.clone());
                            }
                        }
                    }
                    Value::Object(filtered)
                }
                None => full,
            }
        })
        .collect();

    json!({"ok": true, "count": entities.len(), "entities": entities})
}

fn do_spawn(engine: &mut Engine, args: &Map<String, Value>) -> Value {
    let kind = args.get("kind").and_then(Value::as_str);
    let components = args.get("components").and_then(Value::as_object);

    match (kind, components) {
        (Some(kind), Some(components)) => {
            let mut comps = components.clone();
            comps.insert("kind".to_string(), json!(kind));
            let id = engine.world.spawn(comps);
            json!({"ok": true, "id": id, "state_hash": engine.state_hash()})
        }
        _ => json!({"ok": false, "error": "kind 必须是字符串，components 必须是对象"}),
    }
}

fn do_get_state(engine: &Engine) -> Value {
    json!({
        "ok": true,
        "state": engine.world.export(),
        "state_hash": engine.state_hash()
    })
}

fn do_get_status(engine: &Engine) -> Value {
    json!({
        "ok": true,
        "status": engine.world.status,
        "tick": engine.world.tick,
        "seed": engine.seed
    })
}

fn do_render(engine: &Engine) -> Value {
    json!({
        "ok": true,
        "ascii": crate::render::render(&engine.world),
        "width": 80,
        "height": 24
    })
}

fn do_render_ansi(engine: &Engine) -> Value {
    json!({
        "ok": true,
        "ansi": crate::render::render_ansi(&engine.world),
        "width": 80,
        "height": 24
    })
}

fn do_generate_level(_engine: &Engine, args: &Map<String, Value>) -> Value {
    let seed = arg_i64(args, "seed", 1);
    let difficulty = args.get("difficulty").and_then(Value::as_str).unwrap_or("medium");
    match crate::levelgen::generate(seed, difficulty) {
        Ok(level) => json!({"ok": true, "level": level}),
        Err(e) => json!({"ok": false, "error": e}),
    }
}

fn do_evaluate_levels(engine: &Engine, args: &Map<String, Value>) -> Value {
    let Some(seeds) = args.get("seeds").and_then(Value::as_array) else {
        return json!({"ok": false, "error": "seeds 必须是整数数组"});
    };
    let seeds: Vec<i64> = seeds.iter().filter_map(Value::as_i64).collect();
    if seeds.len() != args["seeds"].as_array().map_or(0, Vec::len) {
        return json!({"ok": false, "error": "seeds 必须是整数数组"});
    }
    let difficulty = args.get("difficulty").and_then(Value::as_str).unwrap_or("medium");
    let max_ticks = arg_i64(args, "max_ticks", 1200);
    let report = crate::playability::evaluate_batch(&seeds, difficulty, max_ticks);
    // 评估不修改当前世界
    json!({"ok": true, "report": report, "state_hash": engine.state_hash()})
}

fn do_optimize_level(engine: &Engine, args: &Map<String, Value>) -> Value {
    let seed = arg_i64(args, "seed", 1);
    let difficulty = args.get("difficulty").and_then(Value::as_str).unwrap_or("medium");
    let target_ticks = arg_i64(args, "target_ticks", 150);
    let tolerance = args.get("tolerance").and_then(Value::as_f64).unwrap_or(0.15);
    let max_iterations = arg_i64(args, "max_iterations", 8);
    match crate::pipeline::optimize_level(seed, difficulty, target_ticks, tolerance, max_iterations) {
        Ok(result) => json!({"ok": true, "result": result, "state_hash": engine.state_hash()}),
        Err(e) => json!({"ok": false, "error": e}),
    }
}

fn do_load_level(engine: &mut Engine, args: &Map<String, Value>) -> Value {
    let Some(entities) = args.get("entities").and_then(Value::as_array) else {
        return json!({"ok": false, "error": "entities 必须是数组"});
    };

    engine.world.clear();
    for spec in entities {
        let Some(obj) = spec.as_object() else {
            return json!({"ok": false, "error": "每个实体必须是对象"});
        };
        let Some(kind) = obj.get("kind").and_then(Value::as_str) else {
            return json!({"ok": false, "error": "每个实体必须有 kind 字段"});
        };
        let mut comps = obj.clone();
        comps.insert("kind".to_string(), json!(kind));
        engine.world.spawn(comps);
    }
    json!({"ok": true, "count": entities.len(), "state_hash": engine.state_hash()})
}

/// 统一的工具调用入口。任何错误都返回结构化 JSON，不 panic。
pub fn call_tool(engine: &mut Engine, name: &str, arguments: Option<&Value>) -> Value {
    let args = arguments.and_then(Value::as_object).cloned().unwrap_or_default();
    match name {
        "reset" => do_reset(engine, &args),
        "step" => do_step(engine, &args),
        "query" => do_query(engine, &args),
        "spawn" => do_spawn(engine, &args),
        "get_state" => do_get_state(engine),
        "get_status" => do_get_status(engine),
        "render" => do_render(engine),
        "render_ansi" => do_render_ansi(engine),
        "generate_level" => do_generate_level(engine, &args),
        "load_level" => do_load_level(engine, &args),
        "evaluate_levels" => do_evaluate_levels(engine, &args),
        "optimize_level" => do_optimize_level(engine, &args),
        _ => json!({
            "ok": false,
            "error": format!("未知工具: {}", name),
            "available": [
                "reset", "step", "query", "spawn", "get_state", "get_status",
                "render", "render_ansi", "generate_level", "load_level",
                "evaluate_levels", "optimize_level"
            ]
        }),
    }
}
