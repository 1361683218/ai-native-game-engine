//! MCP resources 与 prompts 的静态定义和内容生成。
//!
//! resources 让 AI 读到引擎的"说明书"和运行时状态，不用猜。
//! prompts 给 AI 几个开箱即用的工作流模板。
//! 全部是纯函数，便于测试。

use crate::engine::Engine;
use crate::render::render;
use crate::tools::tool_schemas;
use serde_json::{json, Value};

/// resources/list：暴露的只读资源。
pub fn resources_list() -> Value {
    json!({
        "resources": [
            {
                "uri": "engine://protocol",
                "name": "状态协议说明",
                "description": "确定性状态哈希、定点数物理、跨语言一致性协议的说明",
                "mimeType": "text/plain"
            },
            {
                "uri": "engine://tools",
                "name": "工具清单",
                "description": "AI 可调用的全部工具及其 JSON Schema",
                "mimeType": "application/json"
            },
            {
                "uri": "engine://state",
                "name": "当前世界状态",
                "description": "当前世界的完整规范化状态快照（含状态哈希）",
                "mimeType": "application/json"
            },
            {
                "uri": "engine://view",
                "name": "当前 ASCII 画面",
                "description": "当前世界的 80x24 ASCII 渲染：@ 玩家 / # 平台 / G 终点",
                "mimeType": "text/plain"
            },
            {
                "uri": "engine://verification",
                "name": "验证规则",
                "description": "怎样判定一次改动是否可以被接受：断言、快照、通关",
                "mimeType": "text/plain"
            }
        ]
    })
}

/// resources/read：读取指定 URI 的内容。
pub fn resources_read(uri: &str, engine: &Engine) -> Option<Value> {
    let text = match uri {
        "engine://protocol" => PROTOCOL_DOC.to_string(),
        "engine://tools" => serde_json::to_string_pretty(&tool_schemas()).unwrap_or_default(),
        "engine://state" => serde_json::to_string_pretty(&engine.world.export()).unwrap_or_default(),
        "engine://view" => render(&engine.world),
        "engine://verification" => VERIFICATION_DOC.to_string(),
        _ => return None,
    };
    let mime = if uri == "engine://tools" || uri == "engine://state" {
        "application/json"
    } else {
        "text/plain"
    };
    Some(json!({
        "contents": [{"uri": uri, "mimeType": mime, "text": text}]
    }))
}

/// prompts/list：可用的工作流模板。
pub fn prompts_list() -> Value {
    json!({
        "prompts": [
            {
                "name": "play_level",
                "description": "引导 AI 观察画面并操作角色走到终点",
                "arguments": [
                    {"name": "seed", "description": "关卡种子", "required": false}
                ]
            },
            {
                "name": "verify_change",
                "description": "改动后的标准验收流程：状态、断言、画面、通关",
                "arguments": []
            },
            {
                "name": "read_state",
                "description": "教 AI 如何用工具查询和解释当前世界状态",
                "arguments": []
            },
            {
                "name": "generate_level",
                "description": "引导 AI 用 spawn 工具搭建一个关卡并验证可通关",
                "arguments": [
                    {"name": "theme", "description": "关卡主题，如 阶梯 / 跳台 / 长跑", "required": false},
                    {"name": "difficulty", "description": "难度：easy / medium / hard", "required": false}
                ]
            }
        ]
    })
}

/// prompts/get：生成具体提示词消息。
pub fn prompts_get(name: &str, arguments: Option<&Value>) -> Option<Value> {
    let text = match name {
        "play_level" => {
            let seed = arguments
                .and_then(|v| v.get("seed"))
                .and_then(Value::as_str)
                .unwrap_or("42");
            format!(
                "你正在操作一个 AI 原生游戏引擎。目标：让角色 @ 走到终点 G。\n\
                 步骤：\n\
                 1. 调用 reset(seed={seed}) 重置关卡\n\
                 2. 调用 render 查看 ASCII 画面，确认玩家和终点位置\n\
                 3. 调用 step 推进若干帧，inputs 用 right/left/jump 组合\n\
                 4. 反复 render + step，直到 get_status 返回 won\n\
                 注意：@ 是玩家，# 是平台，G 是终点。渲染不进入状态哈希，可以放心调用。"
            )
        }
        "verify_change" => VERIFY_PROMPT.to_string(),
        "read_state" => READ_STATE_PROMPT.to_string(),
        "generate_level" => {
            let args = arguments.cloned().unwrap_or_default();
            let theme = args.get("theme").and_then(Value::as_str).unwrap_or("阶梯");
            let difficulty = args.get("difficulty").and_then(Value::as_str).unwrap_or("medium");
            let (platform_count, hint) = match difficulty {
                "easy" => (3, "平台间距小、高度差低，保证一路向右能通关"),
                "hard" => (7, "平台间距大、需要精确跳跃，但必须留出可通关路径"),
                _ => (5, "平台间距适中，既有挑战又能通关"),
            };
            format!(
                "你正在为 AI 原生游戏引擎设计一个「{theme}」主题关卡，难度 {difficulty}。\n\
                 优先用优化管线自动闭环，不要手工盲目试错：\n\
                 1. 调用 optimize_level(seed, difficulty=\"{difficulty}\", target_ticks, tolerance, max_iterations)\n\
                    \x20\x20\x20它会反复生成→评估→判定，返回最佳关卡和每轮迭代历史\n\
                 2. 检查返回的 reached 字段：true 表示找到达标关卡，false 表示已尽力\n\
                 3. 查看 history 里每轮的 ticks/score，理解为什么达标或不达标\n\
                 4. 用 load_level(entities=result.level) 把最佳关卡落地到世界\n\
                 5. 用 render 看画面，用 step + right/jump 亲自验证一遍\n\
                 6. 若想调整目标：改 target_ticks 或 tolerance 重跑管线\n\
                 手工兜底（管线不可用时）：reset(seed=1) → spawn 约 {platform_count} 块 platform → spawn goal → render 检查\n\
                 设计提示：{hint}。物理约束：真实跳高 4.77px，平台高差需 ≤3px。\n\
                 实体类型：platform（solid=true）、goal、coin（可选装饰）。\n"
            )
        }
        _ => return None,
    };
    Some(json!({
        "description": format!("工作流提示词: {}", name),
        "messages": [{
            "role": "user",
            "content": {"type": "text", "text": text}
        }]
    }))
}

const PROTOCOL_DOC: &str = "\
AI 原生游戏引擎 · 状态协议\n\
============================\n\
\n\
确定性：同样种子 + 同样输入序列 => 同样状态哈希（逐帧可复现）。\n\
固定时间步：step() 不接受真实时间，只推进整数帧。\n\
定点数：所有物理量是整数，SCALE=256，避开浮点误差。\n\
xorshift32：RNG 状态参与哈希，随机数可复现。\n\
\n\
状态哈希 = SHA256(规范化 JSON)。规范化指：键排序、紧凑分隔符、实体按 id 排序。\n\
\n\
双实现：Python（参考）+ Rust（性能）。两者对同一输入产出相同哈希。\n\
WebAssembly 版本也验证过哈希一致。\n\
\n\
工具层是 AI 唯一操作入口，全部带 JSON Schema。渲染层是可选的，不进入状态哈希。\
";

const VERIFICATION_DOC: &str = "\
验收规则\n\
========\n\
\n\
一次改动只有同时满足以下条件才算通过：\n\
1. 状态断言全绿：玩家存活、不越界、无非法数值、哈希稳定\n\
2. 跨语言一致：8 条状态向量 + 7 组工具向量，Python 与 Rust 结果一致\n\
3. 可通关：bot 能在 1200 帧内到达终点\n\
4. 黄金快照：状态哈希与基线一致（若变化是预期的，需显式更新基线）\n\
\n\
失败原因以结构化 JSON 返回，可直接喂回 AI 形成闭环。\
";

const VERIFY_PROMPT: &str = "\
验证一次改动是否可接受，按这个顺序调用工具：\n\
1. get_state —— 记录当前状态哈希\n\
2. render —— 看图确认画面正常（@ 玩家、# 平台、G 终点都在）\n\
3. query(kind=player) —— 确认玩家坐标在合理范围\n\
4. get_status —— 确认状态是 running 或 won，不是 dead\n\
5. reset(seed=1) 后用 step 反复推进，直到 get_status 返回 won\n\
\n\
任何一步失败，把错误 JSON 作为反馈，修正后重跑全流程。\
";

const READ_STATE_PROMPT: &str = "\
读取并解释当前世界状态：\n\
1. 调用 get_state 拿到完整快照和 state_hash\n\
2. 调用 query(kind=platform) 看平台布局\n\
3. 调用 query(kind=player, fields=[x,y,vx,vy,on_ground]) 看玩家物理状态\n\
4. 调用 render 把状态转成人类可读的画面\n\
5. 用一句话总结：玩家在哪、要去哪、当前状态是什么\
";
