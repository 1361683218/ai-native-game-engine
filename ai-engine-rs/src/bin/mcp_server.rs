//! 最小 MCP server (stdio JSON-RPC 2.0)，让外部 AI 直接驱动引擎。
//!
//! 不引入 MCP SDK —— 协议本身很简单，手写反而零依赖、可审计。
//! 引擎状态在 server 生命周期内保持，AI 可以连续调用 reset/step/query。
//!
//! 传输格式：每行一个 JSON-RPC 消息（换行分隔），stdout 只输出协议消息，
//! 所有诊断信息走 stderr，避免污染协议流。

use std::io::{self, BufRead, Write};
use std::sync::Mutex;

use ai_engine_rs::engine::Engine;
use ai_engine_rs::mcp::{prompts_get, prompts_list, resources_list, resources_read};
use ai_engine_rs::tools::{call_tool, tool_schemas};
use serde_json::{json, Value};

const PROTOCOL_VERSION: &str = "2024-11-05";
const SERVER_NAME: &str = "ai-native-game-engine";
const SERVER_VERSION: &str = "0.1.0";

fn rpc_result(id: &Value, result: Value) -> Value {
    json!({"jsonrpc": "2.0", "id": id, "result": result})
}

fn rpc_error(id: &Value, code: i64, message: &str) -> Value {
    json!({
        "jsonrpc": "2.0",
        "id": id,
        "error": {"code": code, "message": message}
    })
}

/// 把引擎工具 schema 转成 MCP tools/list 格式
fn mcp_tools() -> Value {
    let schemas = tool_schemas();
    let tools: Vec<Value> = schemas
        .into_iter()
        .map(|s| {
            json!({
                "name": s["name"],
                "description": s["description"],
                "inputSchema": s["parameters"]
            })
        })
        .collect();
    json!({"tools": tools})
}

fn handle_request(request: &Value, engine: &Mutex<Engine>) -> Option<Value> {
    let id = request.get("id").cloned();
    let method = request.get("method").and_then(Value::as_str)?;

    // 通知（无 id）不返回响应
    if id.is_none() {
        return None;
    }
    let id = id.unwrap();

    match method {
        "initialize" => Some(rpc_result(
            &id,
            json!({
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {
                    "tools": {},
                    "resources": {},
                    "prompts": {}
                },
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION}
            }),
        )),
        "ping" => Some(rpc_result(&id, json!({}))),
        "tools/list" => Some(rpc_result(&id, mcp_tools())),
        "resources/list" => Some(rpc_result(&id, resources_list())),
        "resources/read" => {
            let uri = request
                .get("params")
                .and_then(|p| p.get("uri"))
                .and_then(Value::as_str)
                .unwrap_or("");
            let guard = engine.lock().unwrap();
            match resources_read(uri, &guard) {
                Some(result) => Some(rpc_result(&id, result)),
                None => Some(rpc_error(&id, -32602, &format!("未知资源: {}", uri))),
            }
        }
        "prompts/list" => Some(rpc_result(&id, prompts_list())),
        "prompts/get" => {
            let params = request.get("params");
            let name = params
                .and_then(|p| p.get("name"))
                .and_then(Value::as_str)
                .unwrap_or("");
            match prompts_get(name, params.and_then(|p| p.get("arguments"))) {
                Some(result) => Some(rpc_result(&id, result)),
                None => Some(rpc_error(&id, -32602, &format!("未知提示词: {}", name))),
            }
        }
        "tools/call" => {
            let params = request.get("params");
            let name = params
                .and_then(|p| p.get("name"))
                .and_then(Value::as_str)
                .unwrap_or("");
            let arguments = params.and_then(|p| p.get("arguments"));

            let mut guard = engine.lock().unwrap();
            let result = call_tool(&mut guard, name, arguments);
            let is_ok = result.get("ok").and_then(Value::as_bool).unwrap_or(false);
            let text = serde_json::to_string(&result).unwrap_or_else(|_| result.to_string());

            Some(rpc_result(
                &id,
                json!({
                    "content": [{"type": "text", "text": text}],
                    "isError": !is_ok
                }),
            ))
        }
        _ => Some(rpc_error(&id, -32601, &format!("未知方法: {}", method))),
    }
}

fn main() {
    let engine = Mutex::new(Engine::new(1));
    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut out = stdout.lock();

    eprintln!("[{}] MCP server ready (stdio)", SERVER_NAME);

    for line in stdin.lock().lines() {
        let line = match line {
            Ok(l) => l,
            Err(e) => {
                eprintln!("读取 stdin 失败: {}", e);
                break;
            }
        };
        if line.trim().is_empty() {
            continue;
        }

        let request: Value = match serde_json::from_str(&line) {
            Ok(v) => v,
            Err(e) => {
                let response = rpc_error(&Value::Null, -32700, &format!("JSON 解析失败: {}", e));
                let _ = writeln!(out, "{}", serde_json::to_string(&response).unwrap());
                let _ = out.flush();
                continue;
            }
        };

        if let Some(response) = handle_request(&request, &engine) {
            let serialized = match serde_json::to_string(&response) {
                Ok(s) => s,
                Err(e) => {
                    eprintln!("序列化响应失败: {}", e);
                    continue;
                }
            };
            if writeln!(out, "{}", serialized).is_err() || out.flush().is_err() {
                eprintln!("写入 stdout 失败，退出");
                break;
            }
        }
    }
}
