//! CLI 备选入口：无 GUI 环境也能一步步做出游戏（CI / 远程 / AI 调用友好）。
//! studio --cli --prompt "游戏描述" --name 游戏名 [--provider deepseek|openai|anthropic|mock]
//!        [--api-key KEY] [--base-url URL] [--model MODEL] [--frames N]
//! 默认 DeepSeek 路由；--base-url / --model 不传时按服务商预设自动填好。

use crate::studio_app::TaskResult;
use crate::studio_tasks;
use std::sync::mpsc::channel;

fn arg(name: &str) -> Option<String> {
    let args: Vec<String> = std::env::args().collect();
    args.iter().position(|a| a == name).and_then(|i| args.get(i + 1)).cloned()
}

fn drain(rx: &std::sync::mpsc::Receiver<TaskResult>) {
    while let Ok(r) = rx.try_recv() {
        match r {
            TaskResult::Log(s) => println!("  {}", s),
            TaskResult::StepStart { .. } => {}
            TaskResult::StepDone { label, ok, detail, ms, .. } => {
                let mark = if ok { "✓" } else { "✗" };
                println!("  {} {} ({}ms) {}", mark, label, ms, detail);
            }
            // CLI 不逐段刷屏（会淹没日志），只累计长度，结束时汇报。
            TaskResult::AiDelta(_) => {}
            TaskResult::Compiled(Ok(_)) => println!("  ✓ 编译通过"),
            TaskResult::Compiled(Err(e)) => println!("  ✗ 编译失败: {}", e),
            TaskResult::VmDone(Ok(_)) => println!("  ✓ VM 跑通"),
            TaskResult::VmDone(Err(e)) => println!("  ✗ VM 失败: {}", e),
            TaskResult::Preview(Ok(p)) => println!("  ✓ 预览: {}", p.display()),
            TaskResult::Preview(Err(e)) => println!("  ✗ 预览失败: {}", e),
            TaskResult::Generated(_) | TaskResult::Done => {}
        }
    }
}

pub fn run() {
    let prompt = arg("--prompt").unwrap_or_else(|| {
        eprintln!("用法: studio --cli --prompt '游戏描述' --name 游戏名 [--provider deepseek|openai|anthropic|mock]");
        std::process::exit(2);
    });
    let name = arg("--name").unwrap_or_else(|| "my-game".into());
    let provider = arg("--provider").unwrap_or_else(|| "deepseek".into());
    let route = crate::studio_app::preset(&provider);
    let base = arg("--base-url").unwrap_or_else(|| route.base_url.to_string());
    let model = arg("--model").unwrap_or_else(|| route.model.to_string());
    let key = arg("--api-key")
        .unwrap_or_else(|| std::env::var("DEEPSEEK_API_KEY").unwrap_or_default());
    let frames: usize = arg("--frames").and_then(|s| s.parse().ok()).unwrap_or(30);

    let (tx, rx) = channel();
    println!("[1/4] AI 生成游戏…");
    studio_tasks::generate(tx.clone(), provider, base, model, key, name.clone(), prompt.clone());
    drain(&rx);

    let src_path = studio_tasks::work_dir_cli().join(format!("{}.agx", name));
    let source = match std::fs::read_to_string(&src_path) {
        Ok(s) => s,
        Err(_) => { eprintln!("  生成失败，无法继续"); std::process::exit(1); }
    };
    println!("[2/4] 编译检查…");
    studio_tasks::compile(tx.clone(), source.clone());
    drain(&rx);

    println!("[3/4] VM 逻辑验证（{} 帧）…", frames);
    studio_tasks::vm(tx.clone(), source.clone(), frames);
    drain(&rx);

    println!("[4/4] 渲染预览…");
    studio_tasks::preview(tx.clone(), source, 10);
    drain(&rx);

    let game = studio_tasks::work_dir_cli().join(format!("{}.agx", name));
    println!("\n完成。试玩: {} --window {}", studio_tasks::engine().display(), game.display());
    println!("预览: {}", studio_tasks::work_dir_cli().join("preview.png").display());
}
