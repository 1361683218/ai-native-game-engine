//! 原生窗口模式 —— winit 0.30 ApplicationHandler + wgpu surface。
//! 交互：拖拽旋转 / 滚轮缩放 / WASD 平移 / QE 升降 / 空格重置 / ESC 退出。
//! 显示实时 FPS 与场景信息（窗口标题栏）。

use engine_adaptive::AdaptiveQuality;
use engine_renderer::Renderer;
use engine_scene::Scene;
use engine_agx::vm::{self, Runtime};
use engine_agx::parser::Stmt;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Instant;
use winit::application::ApplicationHandler;
use winit::dpi::PhysicalSize;
use winit::event::{ElementState, KeyEvent, MouseButton, MouseScrollDelta, WindowEvent};
use winit::event_loop::{ActiveEventLoop, ControlFlow, EventLoop};
use winit::keyboard::{KeyCode, PhysicalKey};
use winit::window::{Window, WindowAttributes};

/// 配置 surface：强制用非 sRGB 格式，避免与 shader 里手动 gamma 重复。
/// wgpu 默认给 Bgra8UnormSrgb（GPU 自动 linear→sRGB），但我们的 shader 已手动 pow(1/2.2)。
fn configure_surface(surface: &wgpu::Surface<'static>, adapter: &wgpu::Adapter, device: &wgpu::Device, width: u32, height: u32) -> wgpu::TextureFormat {
    let mut config = surface.get_default_config(adapter, width, height).expect("surface 配置失败");
    config.format = match config.format {
        wgpu::TextureFormat::Bgra8UnormSrgb => wgpu::TextureFormat::Bgra8Unorm,
        wgpu::TextureFormat::Rgba8UnormSrgb => wgpu::TextureFormat::Rgba8Unorm,
        other => other,
    };
    surface.configure(device, &config);
    config.format
}

struct App {
    scene_path: String,
    window: Option<Arc<Window>>,
    surface: Option<wgpu::Surface<'static>>,
    adapter: Option<wgpu::Adapter>,
    device: Option<wgpu::Device>,
    renderer: Option<Renderer>,
    // 输入状态
    dragging: bool,
    last_mouse: (f64, f64),
    keys_pressed: std::collections::HashSet<KeyCode>,
    // 计时
    last_frame: Instant,
    frame_count: u32,
    fps_timer: Instant,
    fps: f32,
    time: f32,
    // 自适应画质：帧率掉了自动降级 pass（只在 tier 变化时改 scene，不覆盖 VM 写入）
    adaptive: AdaptiveQuality,
    // 运行时 VM：.agx 场景的 _update(dt) 逐帧执行，结果同步到 renderer.scene
    vm: Option<(Runtime, Vec<Stmt>)>,
    vm_error: Option<String>,
    // v7.6：AI 写的 audio_play 事件 → 系统播放器（零 cpal 依赖，找不到播放器静默降级）
    audio: Option<engine_audio::player::AudioPlayer>,
}

impl App {
    fn new(scene_path: String) -> Self {
        Self {
            scene_path,
            window: None,
            surface: None,
            adapter: None,
            device: None,
            renderer: None,
            dragging: false,
            last_mouse: (0.0, 0.0),
            keys_pressed: std::collections::HashSet::new(),
            last_frame: Instant::now(),
            frame_count: 0,
            fps_timer: Instant::now(),
            fps: 0.0,
            time: 0.0,
            // 默认开启；ADAPTIVE_QUALITY=0 可关（调试用）
            adaptive: AdaptiveQuality::new(std::env::var_os("ADAPTIVE_QUALITY").is_none()),
            vm: None,
            vm_error: None,
            audio: None,
        }
    }

    /// 每帧：把当前按键注入 VM，跑 _update(dt)，把输出同步到 renderer（只改值不改结构）
    fn step_vm(&mut self, dt: f32) {
        let Some((rt, body)) = self.vm.as_mut() else { return };
        // 清空上一帧输入，再注入当前按键 → VM 用 input_w / input_space 读
        rt.clear_inputs();
        for key in &self.keys_pressed {
            let name = match key {
                KeyCode::KeyW => Some("w"), KeyCode::KeyA => Some("a"),
                KeyCode::KeyS => Some("s"), KeyCode::KeyD => Some("d"),
                KeyCode::KeyQ => Some("q"), KeyCode::KeyE => Some("e"),
                KeyCode::Space => Some("space"),
                KeyCode::ShiftLeft | KeyCode::ShiftRight => Some("shift"),
                KeyCode::ArrowUp => Some("up"), KeyCode::ArrowDown => Some("down"),
                KeyCode::ArrowLeft => Some("left"), KeyCode::ArrowRight => Some("right"),
                _ => None,
            };
            if let Some(n) = name { rt.set_input(n, true); }
        }
        if let Err(e) = rt.step(body, dt as f64) {
            self.vm_error = Some(format!("_update 第 {} 行: {}", e.line, e.msg));
            self.vm = None;
            return;
        }
        // v7.6：本帧 audio_play 事件 → 音效播放器（rt 引用已在手，避免重复借 self.vm）
        let frame = rt.frame;
        let events: Vec<serde_json::Value> = rt.events.iter()
            .filter(|e| e.get("frame").and_then(|v| v.as_u64()) == Some(frame as u64))
            .cloned().collect();
        if let Some(a) = &self.audio {
            let before = a.log().len();
            a.consume(&events);
            if a.log().len() > before {
                // AI 自检入口：MCP audio_status 读这个文件
                let p = Path::new(env!("CARGO_MANIFEST_DIR"))
                    .join("../../projects/.audio/last_play.json");
                let _ = a.dump(p);
            }
        }
        if let Some(r) = self.renderer.as_mut() {
            r.scene_mut().apply_runtime(&rt.scene);
        }
        // 持续运行模式：本帧日志已被消费（音效/场景同步），清空防止单调增长。
        // 离线评分路径（run_frames）不调用，保留累积快照语义。
        rt.recycle_frame_logs();
    }

    fn apply_input(&mut self, dt: f32) {
        let r = match self.renderer.as_mut() {
            Some(r) => r,
            None => return,
        };
        let cam = r.camera_mut();
        // WASD 平移（沿相机朝向的水平投影）
        let forward = (cam.target - cam.eye_for_input()).normalize();
        let flat_forward = engine_math::Vec3::new(forward.x, 0.0, forward.z).normalize();
        let right = engine_math::Vec3::new(0.0, 1.0, 0.0).cross(flat_forward).normalize();
        let speed = 4.0 * dt;
        let keys = &self.keys_pressed;
        let mut delta = engine_math::Vec3::new(0.0, 0.0, 0.0);
        if keys.contains(&KeyCode::KeyW) { delta = delta + flat_forward * speed; }
        if keys.contains(&KeyCode::KeyS) { delta = delta - flat_forward * speed; }
        if keys.contains(&KeyCode::KeyA) { delta = delta - right * speed; }
        if keys.contains(&KeyCode::KeyD) { delta = delta + right * speed; }
        if keys.contains(&KeyCode::KeyQ) { delta.y -= speed; }
        if keys.contains(&KeyCode::KeyE) { delta.y += speed; }
        cam.translate(delta);
    }

    fn render_frame(&mut self) {
        let (surface, renderer, window) = match (&self.surface, &mut self.renderer, &self.window) {
            (Some(s), Some(r), Some(w)) => (s, r, w),
            _ => return,
        };

        match surface.get_current_texture() {
            wgpu::CurrentSurfaceTexture::Success(tex)
            | wgpu::CurrentSurfaceTexture::Suboptimal(tex) => {
                let view = tex.texture.create_view(&wgpu::TextureViewDescriptor::default());
                renderer.render(&view, self.time);
                renderer.present(tex);
            }
            wgpu::CurrentSurfaceTexture::Outdated => {
                let size = window.inner_size();
                renderer.resize(size.width, size.height);
                if let (Some(adapter), Some(device)) = (&self.adapter, &self.device) {
                    configure_surface(surface, adapter, device, size.width, size.height);
                }
            }
            wgpu::CurrentSurfaceTexture::Timeout
            | wgpu::CurrentSurfaceTexture::Occluded
            | wgpu::CurrentSurfaceTexture::Lost => {
                // 跳过本帧
            }
            other => {
                eprintln!("surface 状态异常: {:?}", other);
            }
        }
    }
}

impl ApplicationHandler for App {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        if self.renderer.is_some() {
            return; // 已从 resume 恢复
        }
        // .agx 源码：编译出初始 scene + 准备 _update VM；.json 场景：常规加载
        let is_agx = self.scene_path.ends_with(".agx");
        let (scene, vm_state) = if is_agx {
            let src = std::fs::read_to_string(&self.scene_path)
                .unwrap_or_else(|e| panic!("读 .agx 失败: {}", e));
            match vm::prepare(&src) {
                Ok((scene_json, body)) => {
                    let scene = Scene::from_value(&scene_json)
                        .unwrap_or_else(|e| panic!("解析 .agx 编译场景失败: {}", e));
                    let vm = body.map(|b| (Runtime::new(scene_json), b));
                    (scene, vm)
                }
                Err(e) => panic!(".agx 准备失败 (行 {}): {} → {}", e.line, e.msg, e.next),
            }
        } else {
            (Scene::load(Path::new(&self.scene_path)).unwrap_or_else(|e| panic!("{}", e)), None)
        };
        self.vm = vm_state;
        // v7.6：AI 写 audio_play 时自动启用音效播放器（音效库在 workspace 根 assets/sfx）
        // bundle 下 cwd 已被 main.rs 切到 Contents/Resources；源码运行时退回编译期路径
        let sfx = if Path::new("assets/sfx").exists() {
            PathBuf::from("assets/sfx")
        } else {
            Path::new(env!("CARGO_MANIFEST_DIR")).join("../../assets/sfx")
        };
        self.audio = Some(engine_audio::player::AudioPlayer::new(sfx));
        let name = scene.name.clone();
        let count = scene.entities.len();

        let attrs = WindowAttributes::default()
            .with_title(format!("Native Engine — {} ({} entities) — 拖拽旋转/滚轮缩放/WASD 移动/空格重置/ESC 退出", name, count))
            .with_inner_size(PhysicalSize::new(1280, 720));
        let window = Arc::new(event_loop.create_window(attrs).expect("创建窗口失败"));
        window.focus_window(); // 启动即提到前台
        let size = window.inner_size();

        let instance = wgpu::Instance::new(wgpu::InstanceDescriptor::new_without_display_handle());
        let surface = instance.create_surface(window.clone()).expect("创建 surface 失败");
        let adapter = pollster::block_on(instance.request_adapter(&wgpu::RequestAdapterOptions {
            power_preference: wgpu::PowerPreference::HighPerformance,
            compatible_surface: Some(&surface),
            force_fallback_adapter: false,
            apply_limit_buckets: false,
        }))
        .expect("找不到 GPU adapter");
        let caps = engine_capabilities::GpuCapabilities::detect(&adapter);
        println!("GPU_CAPS_JSON:{}", caps.to_json());
        let (device, queue) = pollster::block_on(adapter.request_device(&wgpu::DeviceDescriptor {
            required_features: caps.device_features(), ..Default::default()
        })).expect("创建 device 失败");

        let surface_format = configure_surface(&surface, &adapter, &device, size.width, size.height);

        let renderer = pollster::block_on(Renderer::new(device.clone(), queue, scene, size.width, size.height, surface_format, &caps));
        self.window = Some(window);
        self.surface = Some(surface);
        self.adapter = Some(adapter);
        self.device = Some(device);
        self.renderer = Some(renderer);
    }

    fn window_event(&mut self, event_loop: &ActiveEventLoop, _window_id: winit::window::WindowId, event: WindowEvent) {
        match event {
            WindowEvent::CloseRequested => event_loop.exit(),
            WindowEvent::KeyboardInput { event: KeyEvent { physical_key: PhysicalKey::Code(code), state, .. }, .. } => {
                match state {
                    ElementState::Pressed => {
                        if code == KeyCode::Escape {
                            event_loop.exit();
                        } else if code == KeyCode::Space {
                            if let Some(scene_path) = Some(self.scene_path.as_str()) {
                                if let Ok(scene) = Scene::load(Path::new(scene_path)) {
                                    if let Some(r) = self.renderer.as_mut() {
                                        r.camera_mut().reset(&scene);
                                    }
                                }
                            }
                        } else {
                            self.keys_pressed.insert(code);
                        }
                    }
                    ElementState::Released => {
                        self.keys_pressed.remove(&code);
                    }
                }
            }
            WindowEvent::MouseInput { state, button: MouseButton::Left, .. } => {
                self.dragging = state == ElementState::Pressed;
            }
            WindowEvent::CursorMoved { position, .. } => {
                if self.dragging {
                    let dx = position.x - self.last_mouse.0;
                    let dy = position.y - self.last_mouse.1;
                    if let Some(r) = self.renderer.as_mut() {
                        r.camera_mut().rotate(dx as f32, dy as f32);
                    }
                }
                self.last_mouse = (position.x, position.y);
            }
            WindowEvent::MouseWheel { delta, .. } => {
                let scroll = match delta {
                    MouseScrollDelta::LineDelta(_, y) => y as f32,
                    MouseScrollDelta::PixelDelta(p) => p.y as f32 * 0.01,
                };
                if let Some(r) = self.renderer.as_mut() {
                    r.camera_mut().zoom(scroll);
                }
            }
            WindowEvent::Resized(size) => {
                if let Some(r) = self.renderer.as_mut() {
                    r.resize(size.width, size.height);
                }
                if let (Some(surface), Some(adapter), Some(device)) = (&self.surface, &self.adapter, &self.device) {
                    configure_surface(surface, adapter, device, size.width, size.height);
                }
            }
            WindowEvent::RedrawRequested => {
                let dt = self.last_frame.elapsed().as_secs_f32();
                self.last_frame = Instant::now();
                self.time += dt;
                // 运行时 VM：先跑 _update(dt)，同步结果到 scene，再渲染
                self.step_vm(dt);
                self.apply_input(dt);
                // 自适应画质：只在 tier 变化时把降级开关写入 scene（不覆盖 VM 的每帧更新逻辑）
                if self.adaptive.tick(dt * 1000.0) {
                    if let Some(r) = &mut self.renderer {
                        self.adaptive.apply(r.scene_mut());
                    }
                    println!("ADAPTIVE_JSON:{}", self.adaptive.to_json());
                }
                self.render_frame();

                // FPS 统计
                self.frame_count += 1;
                if self.fps_timer.elapsed().as_secs_f32() >= 1.0 {
                    self.fps = self.frame_count as f32 / self.fps_timer.elapsed().as_secs_f32();
                    self.frame_count = 0;
                    self.fps_timer = Instant::now();
                    if let (Some(w), Some(r)) = (&self.window, &self.renderer) {
                        let vm_tag = if let Some((rt, _)) = &self.vm {
                            // 游戏 HUD：把 VM 的 score 显示到标题栏（AI 写的游戏常用 persist score）
                            match rt.vars.get("score").and_then(|v| v.as_f64()) {
                                Some(s) => format!(" — SCORE: {}", s as i64),
                                None => " — VM active".to_string(),
                            }
                        } else if let Some(e) = &self.vm_error { format!(" — VM ERROR: {}", e) }
                        else { String::new() };
                        w.set_title(&format!(
                            "Native Engine — {} ({} entities) — {:.0} FPS{} — 拖拽/滚轮/WASD/空格/ESC",
                            r.scene_name(), r.entity_count(), self.fps, vm_tag
                        ));
                    }
                }
                if let Some(w) = &self.window {
                    w.request_redraw();
                }
            }
            _ => {}
        }
    }

    fn about_to_wait(&mut self, _event_loop: &ActiveEventLoop) {
        if let Some(w) = &self.window {
            w.request_redraw();
        }
    }
}

pub fn run(scene_path: &str) {
    let event_loop = EventLoop::new().expect("创建事件循环失败");
    event_loop.set_control_flow(ControlFlow::Poll);
    let mut app = App::new(scene_path.to_string());
    event_loop.run_app(&mut app).expect("事件循环失败");
}
