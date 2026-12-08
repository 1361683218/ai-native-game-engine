//! AI Game Studio —— 桌面端游戏制作器。
//! 左侧 agent 侧边栏（输入 AI API + 描述游戏）→ 一步步点击 → 做出可玩的游戏。
//! 应用是原生桌面程序（egui），不是 Web；游戏本身仍可由引擎导出到任意平台。

mod studio_app;
mod studio_tasks;
mod studio_cli;
mod studio_guide;
mod studio_contracts;

fn main() -> eframe::Result<()> {
    // 契约库自检：打印选择结果与反例覆盖，不启 GUI（验收/调试用）
    if std::env::args().any(|a| a == "--contracts-check") {
        let cases = ["按 R 键重新开始", "按空格重开", "收集金币显示分数", "球撞墙反弹"];
        let mut fail = 0;
        for p in cases {
            let picked = studio_contracts::select(p);
            let ids: Vec<&str> = picked.iter().map(|c| c.id.as_str()).collect();
            println!("{} → {}", p, ids.join(", "));
            if p.contains("重") && !ids.contains(&"restart-key") { fail += 1; }
        }
        println!("契约总数 {}，失败 {}", studio_contracts::all().len(), fail);
        std::process::exit(if fail == 0 { 0 } else { 1 });
    }
    // CLI 模式：无 GUI 环境一步步做游戏（CI / 远程 / AI 调用）
    if std::env::args().any(|a| a == "--cli") {
        studio_cli::run();
        return Ok(());
    }
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_title("AI Game Studio — 用 AI 一步步做出游戏")
            .with_inner_size([1440.0, 900.0]),
        ..Default::default()
    };
    eframe::run_native(
        "AI Game Studio",
        options,
        Box::new(|cc| {
            install_chinese_font(&cc.egui_ctx);
            Ok(Box::new(studio_app::StudioApp::new()))
        }),
    )
}

/// 注入中文字体 —— egui 默认字体不含 CJK，不装会显示成方块
fn install_chinese_font(ctx: &egui::Context) {
    // 优先纯 TTF（ab_glyph 对 TTC collection 支持有限），按平台从精确到通用排列。
    let candidates = [
        // Windows 10/11 自带中文字体（纯 TTF，字形完整）
        "C:/Windows/Fonts/Deng.ttf",            // 等线：现代无衬线，首选
        "C:/Windows/Fonts/simhei.ttf",          // 黑体
        "C:/Windows/Fonts/NotoSansSC-VF.ttf",   // 思源黑体（部分系统装了）
        "C:/Windows/Fonts/msyh.ttc",            // 微软雅黑（TTC，回退）
        // macOS
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        // Linux
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ];
    let Some(path) = candidates.iter().find(|p| std::path::Path::new(p).exists()) else { return };
    let Ok(bytes) = std::fs::read(path) else { return };
    let mut fonts = egui::FontDefinitions::default();
    fonts.font_data.insert("cjk".into(), egui::FontData::from_owned(bytes).into());
    // 主字体和等宽字体都把中文放第一优先（找不到字形时回退默认）
    fonts.families.entry(egui::FontFamily::Proportional).or_default()
        .insert(0, "cjk".into());
    fonts.families.entry(egui::FontFamily::Monospace).or_default()
        .insert(0, "cjk".into());
    ctx.set_fonts(fonts);
}
