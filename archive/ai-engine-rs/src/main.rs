use std::path::PathBuf;
use std::time::Instant;

use ai_engine_rs::engine::Engine;
use ai_engine_rs::platformer::Inputs;
use ai_engine_rs::verify::{check_parity, check_tool_parity, run_assertions, scripted_bot};

fn vectors_path() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .join("ai-engine")
        .join("tests")
        .join("parity_vectors.json")
}

fn main() {
    let mut failed = false;

    println!("=== AI 原生引擎 Rust 内核 ===\n");

    println!("[1] 跨语言一致性验证");
    match check_parity(&vectors_path()) {
        Ok(results) => {
            for r in &results {
                let hash_ok = r.hash_matches();
                let state_ok = r.state_matches();
                let ok = hash_ok && state_ok;
                failed |= !ok;
                println!(
                    "  {} {:16} hash={} state={} {}",
                    if ok { "PASS" } else { "FAIL" },
                    r.name,
                    if hash_ok { "OK" } else { "MISMATCH" },
                    if state_ok { "OK" } else { "MISMATCH" },
                    r.status
                );
                if !hash_ok {
                    println!("       expected: {}", r.expected_hash);
                    println!("       actual:   {}", r.actual_hash);
                }
                if !state_ok && hash_ok {
                    println!("       警告: 哈希一致但状态对象不同（序列化协议有差异）");
                }
            }
        }
        Err(e) => {
            eprintln!("  无法验证: {}", e);
            failed = true;
        }
    }

    println!("\n[2] 工具层跨语言一致性");
    let tool_vectors_path = vectors_path()
        .parent()
        .unwrap()
        .join("tool_vectors.json");
    match check_tool_parity(&tool_vectors_path) {
        Ok(results) => {
            for (name, ok, detail) in &results {
                println!("  {} {}", if *ok { "PASS" } else { "FAIL" }, name);
                if !detail.is_empty() {
                    println!("{}", detail);
                }
                failed |= !ok;
            }
        }
        Err(e) => {
            eprintln!("  无法验证: {}", e);
            failed = true;
        }
    }

    println!("\n[3] bot 通关能力");
    let mut bot_engine = Engine::new(1);
    let bot = scripted_bot(&mut bot_engine, 1200);
    println!("  status={} ticks={} hash={}", bot["status"], bot["ticks"], bot["state_hash"]);
    failed |= bot["ok"] != true;

    println!("\n[4] 不变量断言");
    for (name, ok, detail) in run_assertions(&bot_engine.world) {
        println!("  {} {}: {}", if ok { "PASS" } else { "FAIL" }, name, detail);
        failed |= !ok;
    }

    println!("\n[5] 性能基准 (纯逻辑，无渲染)");
    let iterations = 2_000_000u64;
    let inputs = Inputs {
        right: true,
        jump: false,
        ..Default::default()
    };
    // 引擎通关后 step() 会早退。每 700 帧重置一次，保证每次调用都在真跑物理。
    let mut bench = Engine::new(42);
    let start = Instant::now();
    for i in 0..iterations {
        if i % 700 == 0 {
            bench = Engine::new(42);
        }
        bench.step(inputs);
    }
    let elapsed = start.elapsed();
    println!(
        "  {} 次有效 step() 耗时 {:?} ({:.1}M steps/s)",
        iterations,
        elapsed,
        iterations as f64 / elapsed.as_secs_f64() / 1_000_000.0
    );

    // Python 对照基准：同样的循环
    println!("\n[6] Python 对照基准");
    let py_script = r#"
import time, sys
sys.path.insert(0, "AI_ENGINE_PATH")
from engine.engine import Engine
n = 200000
e = Engine(seed=42)
inp = {"right": True}
t = time.perf_counter()
for i in range(n):
    if i % 700 == 0:
        e = Engine(seed=42)
    e.step(inp)
d = time.perf_counter() - t
print(f"  {n} 次有效 step() 耗时 {d:.4f}s ({n/d/1_000_000:.3f}M steps/s)")
"#;
    let py_path = vectors_path()
        .parent()
        .unwrap()
        .parent()
        .unwrap()
        .to_string_lossy()
        .replace('\'', "'\\''");
    let full_script = py_script.replace("AI_ENGINE_PATH", &py_path);
    let _ = std::process::Command::new("python3")
        .arg("-c")
        .arg(full_script)
        .status();

    println!(
        "\n结果: {}",
        if failed { "存在失败项" } else { "全部通过" }
    );
    std::process::exit(if failed { 1 } else { 0 });
}
