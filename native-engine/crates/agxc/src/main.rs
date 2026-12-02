//! agxc —— AGX 编译器 CLI。
//!   agxc file.agx              编译，结果 JSON 打到 stdout
//!   agxc file.agx -o out.json  编译并把 scene 写到文件
//! 错误也是 JSON（ok=false + line + next），MCP/脚本都能直接消费。

use std::env;
use std::fs;
use std::path::Path;
use std::process::ExitCode;

fn main() -> ExitCode {
    let args: Vec<String> = env::args().collect();
    // --capabilities：输出引擎真实能力清单（AI 自查，单一数据源）
    if args.iter().any(|a| a == "--capabilities") {
        let caps = engine_agx::capabilities();
        println!("{}", serde_json::to_string_pretty(&caps).unwrap_or_default());
        return ExitCode::SUCCESS;
    }
    // --vm：运行时模式，跑 N 帧 _update(dt) 并返回状态轨迹
    if args.iter().any(|a| a == "--vm") {
        // 支持 agxc --vm file.agx 和 agxc file.agx --vm 两种顺序
        let src_path = args.iter().position(|a| a == "--vm")
            .and_then(|i| args.get(i + 1)).filter(|p| !p.starts_with('-'))
            .cloned()
            .or_else(|| args.get(1).filter(|p| !p.starts_with('-')).cloned())
            .unwrap_or_default();
        let src = match fs::read_to_string(&src_path) {
            Ok(s) => s,
            Err(e) => {
                println!("{}", serde_json::json!({"ok": false, "error": format!("读文件失败: {}", e)}));
                return ExitCode::FAILURE;
            }
        };
        let frames = args.iter().position(|a| a == "--frames")
            .and_then(|i| args.get(i + 1)).and_then(|s| s.parse().ok()).unwrap_or(10usize);
        let dt = args.iter().position(|a| a == "--dt")
            .and_then(|i| args.get(i + 1)).and_then(|s| s.parse().ok()).unwrap_or(1.0f64 / 60.0);
        let held: Vec<String> = args.iter().position(|a| a == "--input")
            .and_then(|i| args.get(i + 1))
            .map(|s| s.split(',').map(|x| x.trim().to_ascii_lowercase())
                 .filter(|x| !x.is_empty()).collect()).unwrap_or_default();
        // 带 --input 时逐帧手动注入，否则用便捷 run_frames
        let result = if held.is_empty() {
            engine_agx::vm::run_frames(&src, frames, dt)
        } else {
            use engine_agx::vm::{Runtime, prepare};
            let (scene, body) = match prepare(&src) {
                Ok(v) => v,
                Err(e) => {
                    println!("{}", serde_json::json!({"ok": false, "stage": "vm",
                        "line": e.line, "error": e.msg, "next": e.next}));
                    return ExitCode::FAILURE;
                }
            };
            let mut rt = Runtime::new(scene);
            let mut trace = Vec::new();
            if let Some(body) = body {
                for _ in 0..frames {
                    rt.clear_inputs();
                    for k in &held { rt.set_input(k, true); }
                    if let Err(e) = rt.step(&body, dt) {
                        println!("{}", serde_json::json!({"ok": false, "stage": "vm",
                            "line": e.line, "error": e.msg, "next": e.next}));
                        return ExitCode::FAILURE;
                    }
                    // 与 run_frames 同结构：events/prints/errors 也要导出（音频/信号靠 events 回传）
                    trace.push(serde_json::json!({"frame": rt.frame, "time": rt.time,
                        "vars": rt.vars, "stream": rt.ledger.snapshot(),
                        "prints": rt.prints, "events": rt.events, "errors": rt.errors}));
                }
            }
            Ok(serde_json::json!({"ok": true, "scene": rt.scene, "trace": trace, "frames": rt.frame}))
        };
        match result {
            Ok(r) => { println!("{}", serde_json::to_string(&r).unwrap_or_default()); return ExitCode::SUCCESS; }
            Err(e) => {
                println!("{}", serde_json::json!({
                    "ok": false, "stage": "vm", "line": e.line,
                    "error": e.msg, "next": e.next
                }));
                return ExitCode::FAILURE;
            }
        }
    }
    let src_path = match args.get(1) {
        Some(p) if !p.starts_with('-') => p.clone(),
        _ => {
            println!("{}", serde_json::json!({
                "ok": false, "error": "用法: agxc <file.agx> [-o out.json]",
                "next": "给一个 .agx 源文件"
            }));
            return ExitCode::FAILURE;
        }
    };

    let src = match fs::read_to_string(&src_path) {
        Ok(s) => s,
        Err(e) => {
            println!("{}", serde_json::json!({
                "ok": false, "error": format!("读文件失败: {}", e),
                "next": "检查路径是否存在"
            }));
            return ExitCode::FAILURE;
        }
    };

    let registry = args.iter().position(|a| a == "--registry")
        .and_then(|i| args.get(i + 1))
        .map(|s| s.as_str());
    let result = engine_agx::compile_source_with_registry(&src, registry);

    // -o：成功时把 scene 写到目标文件（顶层保留完整编译结果给 stdout）
    if let Some(idx) = args.iter().position(|a| a == "-o") {
        if let Some(out) = args.get(idx + 1) {
            if result["ok"] == true {
                let pretty = serde_json::to_string_pretty(&result["scene"]).unwrap_or_default();
                if let Some(parent) = Path::new(out).parent() {
                    if !parent.as_os_str().is_empty() { let _ = fs::create_dir_all(parent); }
                }
                if let Err(e) = fs::write(out, pretty + "\n") {
                    println!("{}", serde_json::json!({
                        "ok": false, "error": format!("写文件失败: {}", e)
                    }));
                    return ExitCode::FAILURE;
                }
            }
        }
    }

    println!("{}", serde_json::to_string(&result).unwrap_or_default());
    if result["ok"] == true { ExitCode::SUCCESS } else { ExitCode::FAILURE }
}
