//! AI Game Studio 应用逻辑（egui_dock 可拖动停靠布局 + 后台任务）。

use eframe::egui;
use egui_dock::{DockArea, DockState, NodeIndex, Style, TabViewer};
use std::sync::mpsc::{channel, Receiver, Sender};

/// 可拖动面板标签（UE/VSCode 式 docking）
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Tab {
    Explorer,   // 工程树（左）
    Agent,      // AI 对话（右）
    Preview,    // 游戏预览
    Source,     // .agx 源码
    Wizard,     // 步骤向导
}

/// 对话消息
#[derive(Clone)]
pub struct ChatMsg {
    pub role: Role,
    pub text: String,
}
#[derive(Clone, PartialEq)]
pub enum Role { User, Ai, System }

/// 时间线里的一行：一个后台阶段的完整生命周期。
#[derive(Clone)]
pub struct StepLine {
    pub id: String,
    pub label: String,
    pub state: StepState,
    pub detail: String,
    pub ms: u128,
}
#[derive(Clone, PartialEq)]
pub enum StepState { Running, Ok, Err }

/// 服务商预设：选择后自动填好接口地址与模型路由，用户只需填 Key。
pub(crate) struct ProviderPreset {
    pub key: &'static str,
    pub label: &'static str,
    pub base_url: &'static str,
    pub model: &'static str,
    pub models: &'static [&'static str],
}

pub(crate) const PROVIDER_PRESETS: &[ProviderPreset] = &[
    ProviderPreset {
        key: "deepseek", label: "DeepSeek（默认）",
        base_url: "https://api.deepseek.com/v1", model: "deepseek-chat",
        models: &["deepseek-chat", "deepseek-reasoner"],
    },
    ProviderPreset {
        key: "openai", label: "OpenAI",
        base_url: "https://api.openai.com/v1", model: "gpt-4o-mini",
        models: &["gpt-4o-mini", "gpt-4o"],
    },
    ProviderPreset {
        key: "anthropic", label: "Anthropic",
        base_url: "https://api.anthropic.com/v1", model: "claude-3-5-haiku-latest",
        models: &["claude-3-5-haiku-latest", "claude-sonnet-4-5"],
    },
    ProviderPreset {
        key: "mock", label: "演示模式（无需 API）",
        base_url: "", model: "", models: &[],
    },
];

pub(crate) fn preset(key: &str) -> &'static ProviderPreset {
    PROVIDER_PRESETS.iter().find(|p| p.key == key).unwrap_or(&PROVIDER_PRESETS[0])
}

/// 后台任务结果
pub enum TaskResult {
    Log(String),
    /// 过程可见：一个阶段的开始。UI 显示步骤时间线，不再只有"处理中…"。
    StepStart { id: String, label: String },
    /// 过程可见：阶段结束。ms 为耗时，ok 决定打勾还是打叉。
    StepDone { id: String, label: String, ok: bool, detail: String, ms: u128 },
    /// AI 流式输出的一小段原文（SSE delta），实时进对话区。
    AiDelta(String),
    Generated(String),
    Compiled(Result<serde_json::Value, String>),
    VmDone(Result<serde_json::Value, String>),
    Preview(Result<std::path::PathBuf, String>),
    Done,
}

pub struct StudioApp {
    // AI 配置（API key 只存内存）
    provider: String,
    base_url: String,
    model: String,
    api_key: String,
    game_name: String,
    // 状态
    source: String,
    chat: Vec<ChatMsg>,
    chat_input: String,
    // 引导式对话：AI 主动问第一个问题（不让用户面对空白输入框）
    guide: crate::studio_guide::Guide,
    guide_active: bool,
    step: usize,
    step_error: Option<usize>,
    busy: bool,
    auto_chain: bool,
    // 过程可见：步骤时间线（id/标签/状态/耗时/详情）+ AI 流式缓冲区
    timeline: Vec<StepLine>,
    ai_stream: String,
    preview: Option<egui::TextureHandle>,
    // 工程树缓存
    explorer_cache: Vec<(String, std::path::PathBuf)>,
    // docking
    dock: DockState<Tab>,
    // 后台通信
    tx: Sender<TaskResult>,
    rx: Receiver<TaskResult>,
}

impl StudioApp {
    pub fn new() -> Self {
        let (tx, rx) = channel();
        // 默认布局：左 Explorer / 中 Preview+Source+Wizard / 右 Agent
        let mut dock = DockState::new(vec![Tab::Preview, Tab::Source, Tab::Wizard]);
        let root = NodeIndex(0);  // DockState::new 的初始根节点
        // fraction 是新节点占的比例：左 Explorer 22%，右 Agent 28%，中间预览 50%
        let [center, _explorer] = dock.main_surface_mut().split_left(root, 0.22, vec![Tab::Explorer]);
        let [_center, _agent] = dock.main_surface_mut().split_right(center, 0.28, vec![Tab::Agent]);

        let default_route = preset("deepseek");
        Self {
            provider: default_route.key.into(),
            base_url: default_route.base_url.into(),
            model: default_route.model.into(),
            // Key 只从环境变量进内存；桌面启动脚本负责注入，不写盘。
            api_key: std::env::var("DEEPSEEK_API_KEY").unwrap_or_default(),
            game_name: "my-game".into(),
            source: String::new(),
            chat: vec![ChatMsg { role: Role::Ai,
                text: "我先问你几个小问题，比让你凭空描述容易多了——点下面的选项就行。".into() }],
            chat_input: String::new(),
            guide: crate::studio_guide::Guide::new(),
            guide_active: true,
            step: 0,
            step_error: None,
            busy: false,
            auto_chain: false,
            timeline: Vec::new(),
            ai_stream: String::new(),
            preview: None,
            explorer_cache: Vec::new(),
            dock,
            tx,
            rx,
        }
    }

    fn log(&mut self, msg: impl Into<String>) {
        self.chat.push(ChatMsg { role: Role::System, text: msg.into() });
        if self.chat.len() > 200 { self.chat.remove(1); }
    }

    /// 扫描工程里的 .agx 文件
    fn refresh_explorer(&mut self) {
        let mut files = Vec::new();
        for dir in ["games", "studio/work", "tests/game_exam/answers"] {
            let p = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join(dir);
            if let Ok(rd) = std::fs::read_dir(&p) {
                for e in rd.flatten() {
                    let path = e.path();
                    if path.extension().and_then(|s| s.to_str()) == Some("agx") {
                        files.push((format!("{}/{}", dir, e.file_name().to_string_lossy()), path));
                    }
                }
            }
        }
        files.sort();
        self.explorer_cache = files;
    }

    fn poll(&mut self, ctx: &egui::Context) {
        while let Ok(r) = self.rx.try_recv() {
            match r {
                TaskResult::Log(s) => self.log(s),
                TaskResult::StepStart { id, label } => {
                    // 同一阶段重跑：更新原行，不追加重复行。
                    if let Some(line) = self.timeline.iter_mut().find(|l| l.id == id) {
                        line.state = StepState::Running;
                        line.detail.clear();
                        line.ms = 0;
                    } else {
                        self.timeline.push(StepLine { id, label, state: StepState::Running,
                                                     detail: String::new(), ms: 0 });
                    }
                    if self.timeline.len() > 24 { self.timeline.remove(0); }
                }
                TaskResult::StepDone { id, label, ok, detail, ms } => {
                    if let Some(line) = self.timeline.iter_mut().find(|l| l.id == id) {
                        line.state = if ok { StepState::Ok } else { StepState::Err };
                        line.label = label;
                        line.detail = detail;
                        line.ms = ms;
                    }
                }
                TaskResult::AiDelta(text) => {
                    self.ai_stream.push_str(&text);
                    // 限长：极端情况下模型输出失控不能撑爆 UI。
                    if self.ai_stream.len() > 40_000 {
                        self.ai_stream = self.ai_stream.chars().rev().take(20_000).collect::<String>()
                            .chars().rev().collect();
                    }
                }
                TaskResult::Generated(src) => {
                    self.source = src.clone();
                    self.step = 2;
                    self.busy = false;
                    self.ai_stream.clear();  // 流式文本已落地为源码，不留半截缓冲
                    self.chat.push(ChatMsg { role: Role::Ai,
                        text: format!("已生成游戏代码（{} 字符）。「源码」面板可查看，下一步点「编译检查」。", src.len()) });
                }
                TaskResult::Compiled(Ok(v)) => {
                    self.step = 3;
                    self.busy = false;
                    let n = v.pointer("/scene/entities").and_then(|x| x.as_array()).map(|a| a.len()).unwrap_or(0);
                    self.log(format!("[编译] ✓ 通过，{} 个实体", n));
                    if self.auto_chain { self.vm(); }
                }
                TaskResult::Compiled(Err(e)) => {
                    self.step_error = Some(3);
                    self.busy = false;
                    self.auto_chain = false;
                    self.log(format!("[编译] ✗ {}", e));
                }
                TaskResult::VmDone(Ok(v)) => {
                    self.step = 4;
                    self.busy = false;
                    let frames = v.get("frames").and_then(|x| x.as_u64()).unwrap_or(0);
                    self.log(format!("[VM] ✓ 跑通 {} 帧", frames));
                    if self.auto_chain {
                        self.auto_chain = false;
                        self.preview();
                        self.log("[向导] 全部检查通过，点击「启动游戏」开始");
                    }
                }
                TaskResult::VmDone(Err(e)) => {
                    self.step_error = Some(4);
                    self.busy = false;
                    self.auto_chain = false;
                    self.log(format!("[VM] ✗ {}", e));
                }
                TaskResult::Preview(Ok(path)) => {
                    if let Ok(bytes) = std::fs::read(&path) {
                        if let Ok(img) = image::load_from_memory(&bytes) {
                            let rgba = img.to_rgba8();
                            let (w, h) = rgba.dimensions();
                            let pixels = egui::ColorImage::from_rgba_unmultiplied(
                                [w as usize, h as usize], rgba.as_raw());
                            self.preview = Some(ctx.load_texture("game-preview", pixels,
                                egui::TextureOptions::LINEAR));
                            self.log("[预览] ✓ 画面已更新");
                        }
                    }
                    self.busy = false;
                }
                TaskResult::Preview(Err(e)) => {
                    self.busy = false;
                    self.log(format!("[预览] ✗ {}", e));
                }
                TaskResult::Done => { self.busy = false; }
            }
            ctx.request_repaint();
        }
    }

    // ---- 各面板 UI ----
    fn ui_explorer(&mut self, ui: &mut egui::Ui) {
        ui.heading("工程");
        ui.separator();
        if ui.button("刷新").clicked() { self.refresh_explorer(); }
        if self.explorer_cache.is_empty() { self.refresh_explorer(); }
        egui::ScrollArea::vertical().show(ui, |ui| {
            let mut clicked = None;
            for (name, path) in &self.explorer_cache {
                let icon = if name.starts_with("games/") { "◈" } else { "▤" };
                if ui.selectable_label(false, format!("{} {}", icon, name)).clicked() {
                    clicked = Some(path.clone());
                }
            }
            if let Some(p) = clicked {
                if let Ok(s) = std::fs::read_to_string(&p) {
                    self.source = s;
                    self.log(format!("[工程] 加载 {}", p.display()));
                }
            }
        });
    }

    fn ui_agent(&mut self, ui: &mut egui::Ui) {
        // 顶部：连接设置（折叠，不占对话空间）
        ui.collapsing("⚙ AI 连接", |ui| {
            let selected = preset(&self.provider).label.to_string();
            egui::ComboBox::from_label("服务商")
                .selected_text(selected).show_ui(ui, |ui| {
                    for p in PROVIDER_PRESETS {
                        if ui.selectable_label(self.provider == p.key, p.label).clicked() {
                            self.provider = p.key.to_string();
                            self.base_url = p.base_url.to_string();
                            self.model = p.model.to_string();
                        }
                    }
                });
            if self.provider != "mock" {
                ui.label("接口地址"); ui.text_edit_singleline(&mut self.base_url);
                ui.horizontal(|ui| {
                    ui.label("模型路由");
                    for m in preset(&self.provider).models {
                        if ui.button(*m).clicked() { self.model = (*m).to_string(); }
                    }
                });
                ui.label("模型（可手填）"); ui.text_edit_singleline(&mut self.model);
            }
            ui.label("API Key（只存内存）");
            ui.add(egui::TextEdit::singleline(&mut self.api_key).password(true));
            ui.label("游戏名"); ui.text_edit_singleline(&mut self.game_name);
        });
        ui.separator();

        // 对话区
        egui::ScrollArea::vertical().stick_to_bottom(true).show(ui, |ui| {
            for msg in &self.chat {
                let (color, prefix) = match msg.role {
                    Role::User => (egui::Color32::from_rgb(56,189,248), "你"),
                    Role::Ai => (egui::Color32::GREEN, "AI"),
                    Role::System => (egui::Color32::GRAY, "系统"),
                };
                ui.horizontal_wrapped(|ui| {
                    ui.colored_label(color, format!("[{}]", prefix));
                    ui.label(&msg.text);
                });
            }
        });
        ui.separator();

        // 引导卡片：AI 主动问封闭选择题，点一下进下一问
        if self.guide_active {
            egui::Frame::new().fill(egui::Color32::from_rgb(30, 41, 59))
                .corner_radius(8.0).inner_margin(10.0).show(ui, |ui| {
                    ui.horizontal(|ui| {
                        ui.colored_label(egui::Color32::from_rgb(167, 139, 250), "✦ AI 先问你");
                        if ui.small_button("跳过引导").clicked() {
                            self.guide_active = false;
                            self.log("已跳过引导——直接在下面描述你想做的游戏即可");
                        }
                    });
                    if let Some(q) = self.guide.current_question() {
                        ui.label(q["ask"].as_str().unwrap_or(""));
                        if let Some(hint) = q["hint"].as_str() {
                            if !hint.is_empty() {
                                ui.label(egui::RichText::new(hint).small().weak());
                            }
                        }
                        ui.add_space(4.0);
                        ui.horizontal_wrapped(|ui| {
                            if let Some(opts) = q["options"].as_array() {
                                if opts.is_empty() {
                                    // freeform：一句话输入
                                    ui.add(egui::TextEdit::singleline(&mut self.chat_input)
                                        .hint_text("一句话说说你的想法…")
                                        .desired_width(ui.available_width() - 60.0));
                                    if ui.button("好了").clicked() {
                                        let text = self.chat_input.clone();
                                        let (status, brief) = self.guide.answer(&text);
                                        self.chat_input.clear();
                                        self.chat.push(ChatMsg { role: Role::User, text: text.clone() });
                                        if status == "freeform" { self.finish_guide(&brief); }
                                    }
                                } else {
                                    for o in opts {
                                        let label = o["label"].as_str().unwrap_or("");
                                        let desc = o["desc"].as_str().unwrap_or("");
                                        let text = if desc.is_empty() { label.to_string() }
                                                   else { format!("{} · {}", label, desc) };
                                        if ui.button(text).clicked() {
                                            let id = o["id"].as_str().unwrap_or("").to_string();
                                            self.chat.push(ChatMsg { role: Role::User, text: label.to_string() });
                                            let (status, result) = self.guide.answer(&id);
                                            match status.as_str() {
                                                "done" => self.finish_guide(&result),
                                                "need_freeform" => self.log(result),
                                                _ => {}
                                            }
                                        }
                                    }
                                }
                            }
                        });
                        if let Some(p) = q["progress"].as_str() {
                            ui.label(egui::RichText::new(p).small().weak());
                        }
                    } else {
                        // 收敛/跳过后保留卡片，给"改一下/重新问"的出口
                        let brief = self.chat_input.trim();
                        if brief.is_empty() {
                            ui.label(egui::RichText::new("已跳过引导——在下面直接描述游戏即可").small().weak());
                        } else {
                            ui.label(egui::RichText::new(format!("已收敛：{}", brief)).small());
                        }
                        ui.horizontal(|ui| {
                            if ui.small_button("重新引导").clicked() {
                                self.guide = crate::studio_guide::Guide::new();
                                self.guide_active = true;
                                self.chat_input.clear();
                            }
                            if ui.small_button("收起").clicked() { self.guide_active = false; }
                        });
                    }
                });
            ui.add_space(6.0);
        }

        // 输入框（"我已经想好了"的逃生口）
        ui.horizontal(|ui| {
            ui.add(egui::TextEdit::singleline(&mut self.chat_input)
                .hint_text("我已想好：描述游戏，回车发送…").desired_width(ui.available_width() - 70.0));
            if ui.add_enabled(!self.busy, egui::Button::new("发送")).clicked() {
                self.send_chat();
            }
        });
        if ui.add_enabled(self.step >= 2 && !self.busy, egui::Button::new("一键：编译→验证→预览")).clicked() {
            self.auto_chain = true;
            self.compile();
        }

        // 过程可见：AI 正在写的原文 + 步骤时间线（WorkBuddy 式"看得见模型在干嘛"）
        if !self.ai_stream.is_empty() {
            ui.separator();
            ui.horizontal(|ui| {
                ui.colored_label(egui::Color32::from_rgb(167,139,250), "✎ AI 正在写");
                if self.busy { ui.spinner(); }
                ui.label(egui::RichText::new(format!("{} 字符", self.ai_stream.len())).small().weak());
            });
            egui::ScrollArea::vertical().max_height(110.0).stick_to_bottom(true)
                .show(ui, |ui| { ui.monospace(&self.ai_stream); });
        }
        if !self.timeline.is_empty() {
            ui.separator();
            ui.collapsing(format!("执行过程（{} 步）", self.timeline.len()), |ui| {
                for line in &self.timeline {
                    ui.horizontal(|ui| {
                        let (mark, color) = match line.state {
                            StepState::Running => ("◌", egui::Color32::from_rgb(56,189,248)),
                            StepState::Ok => ("✓", egui::Color32::from_rgb(74,222,128)),
                            StepState::Err => ("✗", egui::Color32::from_rgb(248,113,113)),
                        };
                        ui.colored_label(color, mark);
                        ui.label(&line.label);
                        if line.ms > 0 {
                            ui.label(egui::RichText::new(format!("{}ms", line.ms)).small().weak());
                        }
                    });
                    if !line.detail.is_empty() {
                        ui.label(egui::RichText::new(format!("   {}", line.detail)).small().weak());
                    }
                }
            });
        }
        if self.busy { ui.label(egui::RichText::new("● 处理中…").color(egui::Color32::from_rgb(56,189,248))); }
    }

    fn ui_preview(&mut self, ui: &mut egui::Ui) {
        ui.horizontal(|ui| {
            if ui.button("刷新预览").clicked() { self.preview(); }
            if ui.add_enabled(self.step >= 3, egui::Button::new("▶ 试玩")).clicked() { self.play(); }
        });
        ui.separator();
        if let Some(tex) = &self.preview {
            let avail = ui.available_size();
            let scale = (avail.x / tex.size_vec2().x).min(avail.y / tex.size_vec2().y).min(1.0);
            ui.image(egui::load::SizedTexture::new(tex.id(), tex.size_vec2() * scale));
        } else {
            ui.vertical_centered(|ui| {
                ui.add_space(60.0);
                ui.label(egui::RichText::new("▧").size(48.0).weak());
                ui.label("游戏画面会显示在这里");
                ui.label(egui::RichText::new("在右侧 Agent 描述游戏 → 生成 → 验证").small().weak());
            });
        }
        ui.label(egui::RichText::new("试玩：WASD 移动 · 空格 动作 · ESC 退出").small().weak());
    }

    fn ui_source(&mut self, ui: &mut egui::Ui) {
        ui.horizontal(|ui| {
            ui.heading(".agx 源码");
            if !self.source.is_empty() { ui.label(egui::RichText::new(format!("{} 行", self.source.lines().count())).small().weak()); }
        });
        ui.separator();
        egui::ScrollArea::vertical().show(ui, |ui| { ui.monospace(&self.source); });
    }

    fn ui_wizard(&mut self, ui: &mut egui::Ui) {
        ui.heading("制作步骤");
        ui.label(egui::RichText::new("一步步完成，面板可拖动停靠").small().weak());
        ui.separator();
        let steps = ["描述游戏", "AI 生成代码", "编译检查", "试玩验证", "启动游戏"];
        for (i, name) in steps.iter().enumerate() {
            let n = i + 1;
            ui.horizontal(|ui| {
                let (color, mark) = if self.step_error == Some(n) { (egui::Color32::RED, "✗") }
                    else if self.step >= n { (egui::Color32::GREEN, "✓") }
                    else if self.step == n - 1 { (egui::Color32::from_rgb(56,189,248), "●") }
                    else { (egui::Color32::GRAY, "○") };
                ui.colored_label(color, format!("{} {}", mark, name));
            });
            ui.indent(format!("step-{}", n), |ui| {
                match n {
                    3 => { if ui.add_enabled(self.step >= 2 && !self.busy, egui::Button::new("检查")).clicked() { self.compile(); } }
                    4 => { if ui.add_enabled(self.step >= 3 && !self.busy, egui::Button::new("验证")).clicked() { self.vm(); } }
                    5 => { if ui.add_enabled(self.step >= 4 && !self.busy, egui::Button::new("启动")).clicked() { self.play(); } }
                    _ => {}
                }
            });
        }
    }

    /// 引导收敛：把 brief 填进输入框（用户可改），提示一键生成。
    fn finish_guide(&mut self, brief: &str) {
        self.chat_input = brief.to_string();
        // 不隐藏卡片——让它显示"已收敛"和重新引导入口，反馈连续
        let genes = self.guide.suggested_genes();
        let hint = if genes.is_empty() { String::new() }
                   else { format!("\n建议基因：{}（社区库可 gene_compose）", genes.join(" + ")) };
        self.chat.push(ChatMsg { role: Role::Ai,
            text: format!("好，我大致明白了：{}。按「发送」就开始做。{}", brief, hint) });
        self.log("[引导] 需求已收敛，可编辑输入框微调后再生成");
    }

    // ---- 后台任务 ----
    fn send_chat(&mut self) {
        let text = self.chat_input.trim().to_string();
        if text.is_empty() { return; }
        self.chat.push(ChatMsg { role: Role::User, text: text.clone() });
        self.chat_input.clear();
        self.step = 1;
        self.generate(text);
    }

    fn generate(&mut self, prompt: String) {
        self.busy = true;
        let (tx, provider, base, model, key, name) = (
            self.tx.clone(), self.provider.clone(), self.base_url.clone(),
            self.model.clone(), self.api_key.clone(), self.game_name.clone(),
        );
        std::thread::spawn(move || {
            crate::studio_tasks::generate(tx, provider, base, model, key, name, prompt);
        });
    }
    fn compile(&mut self) {
        self.busy = true;
        let (tx, src) = (self.tx.clone(), self.source.clone());
        std::thread::spawn(move || crate::studio_tasks::compile(tx, src));
    }
    fn vm(&mut self) {
        self.busy = true;
        let (tx, src) = (self.tx.clone(), self.source.clone());
        std::thread::spawn(move || crate::studio_tasks::vm(tx, src, 30));
    }
    fn preview(&mut self) {
        self.busy = true;
        let (tx, src) = (self.tx.clone(), self.source.clone());
        std::thread::spawn(move || crate::studio_tasks::preview(tx, src, 10));
    }
    fn play(&mut self) {
        match crate::studio_tasks::play(&self.game_name) {
            Ok(_) => { self.step = 5; self.log("[试玩] ✓ 游戏窗口已启动"); }
            Err(e) => { self.step_error = Some(5); self.log(format!("[试玩] ✗ {}", e)); }
        }
    }
}

/// egui_dock 的 TabViewer：把每个标签映射到 StudioApp 的面板绘制
struct AppTabViewer<'a>(&'a mut StudioApp);

impl<'a> TabViewer for AppTabViewer<'a> {
    type Tab = Tab;
    fn id(&mut self, tab: &mut Tab) -> egui::Id { egui::Id::new(format!("{:?}", tab)) }
    fn title(&mut self, tab: &mut Tab) -> egui::WidgetText {
        match tab {
            Tab::Explorer => "📁 工程".into(),
            Tab::Agent => "✦ AI 对话".into(),
            Tab::Preview => "▧ 游戏预览".into(),
            Tab::Source => "⌘ .agx 源码".into(),
            Tab::Wizard => "✓ 制作步骤".into(),
        }
    }
    fn ui(&mut self, ui: &mut egui::Ui, tab: &mut Tab) {
        match tab {
            Tab::Explorer => self.0.ui_explorer(ui),
            Tab::Agent => self.0.ui_agent(ui),
            Tab::Preview => self.0.ui_preview(ui),
            Tab::Source => self.0.ui_source(ui),
            Tab::Wizard => self.0.ui_wizard(ui),
        }
    }
}

impl eframe::App for StudioApp {
    fn logic(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.poll(ctx);
    }

    fn ui(&mut self, ui: &mut egui::Ui, _frame: &mut eframe::Frame) {
        // 临时移出 dock，避免 self.dock 与 self 同时可变借用
        let mut dock = std::mem::replace(&mut self.dock, DockState::new(vec![]));
        let style = Style::from_egui(ui.style().as_ref());
        DockArea::new(&mut dock)
            .style(style)
            .show_inside(ui, &mut AppTabViewer(self));
        self.dock = dock;
    }
}

#[cfg(test)]
mod route_tests {
    use super::*;

    #[test]
    fn default_route_is_deepseek() {
        let p = preset("deepseek");
        assert_eq!(p.base_url, "https://api.deepseek.com/v1");
        assert_eq!(p.model, "deepseek-chat");
        assert!(p.models.contains(&"deepseek-reasoner"));
        assert_eq!(preset("unknown").key, "deepseek");
    }
}
