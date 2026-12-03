//! AI Game Studio —— 桌面端游戏制作器。
//! 左侧 agent 侧边栏（输入 AI API + 描述游戏）→ 一步步点击 → 做出可玩的游戏。
//! 应用是原生桌面程序（egui），不是 Web；游戏本身仍可由引擎导出到任意平台。

mod studio_app;
mod studio_tasks;
mod studio_cli;
mod studio_guide;

fn main() -> eframe::Result<()> {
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
    let candidates = [
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/PingFang.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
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
