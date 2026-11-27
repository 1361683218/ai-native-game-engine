//! 原生窗口模式 —— winit 0.30 ApplicationHandler + wgpu surface。
//! 交互：拖拽旋转 / 滚轮缩放 / WASD 平移 / QE 升降 / 空格重置 / ESC 退出。
//! 显示实时 FPS 与场景信息（窗口标题栏）。

use crate::renderer::Renderer;
use crate::scene::Scene;
use std::path::Path;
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
        }
    }

    fn apply_input(&mut self, dt: f32) {
        let r = match self.renderer.as_mut() {
            Some(r) => r,
            None => return,
        };
        let cam = r.camera_mut();
        // WASD 平移（沿相机朝向的水平投影）
        let forward = (cam.target - cam.eye_for_input()).normalize();
        let flat_forward = crate::math::Vec3::new(forward.x, 0.0, forward.z).normalize();
        let right = crate::math::Vec3::new(0.0, 1.0, 0.0).cross(flat_forward).normalize();
        let speed = 4.0 * dt;
        let keys = &self.keys_pressed;
        let mut delta = crate::math::Vec3::new(0.0, 0.0, 0.0);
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
        let scene = Scene::load(Path::new(&self.scene_path)).unwrap_or_else(|e| panic!("{}", e));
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
        let (device, queue) = pollster::block_on(adapter.request_device(&wgpu::DeviceDescriptor::default()))
            .expect("创建 device 失败");

        let surface_format = configure_surface(&surface, &adapter, &device, size.width, size.height);

        let renderer = pollster::block_on(Renderer::new(device.clone(), queue, scene, size.width, size.height, surface_format));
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
                self.apply_input(dt);
                self.render_frame();

                // FPS 统计
                self.frame_count += 1;
                if self.fps_timer.elapsed().as_secs_f32() >= 1.0 {
                    self.fps = self.frame_count as f32 / self.fps_timer.elapsed().as_secs_f32();
                    self.frame_count = 0;
                    self.fps_timer = Instant::now();
                    if let (Some(w), Some(r)) = (&self.window, &self.renderer) {
                        w.set_title(&format!(
                            "Native Engine — {} ({} entities) — {:.0} FPS — 拖拽/滚轮/WASD/空格/ESC",
                            r.scene_name(), r.entity_count(), self.fps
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
