//! Native Engine —— 从零用 Rust + wgpu 写的多 pass 3D 引擎。
//! 两种运行模式：
//!   - 离屏：输出 PNG（截图自测、回归测试）
//!   - 窗口：macOS 原生窗口 + 实时交互（--window）
//! 所有渲染代码自主可控，pass 顺序提炼自 UE5.6 / Filament 源码。

mod geometry;
mod gltf;
mod math;
mod particles;
mod renderer;
mod scene;
mod window;

use renderer::Renderer;
use scene::Scene;
use std::path::Path;

const DEFAULT_WIDTH: u32 = 1280;
const DEFAULT_HEIGHT: u32 = 720;

async fn offscreen(output_path: &str, scene_path: &str, time: f32) {
    let scene = Scene::load(Path::new(scene_path)).unwrap_or_else(|e| panic!("{}", e));
    println!("场景: {} ({} 个实体)", scene.name, scene.entities.len());
    let instance = wgpu::Instance::new(wgpu::InstanceDescriptor::new_without_display_handle());
    let adapter = instance
        .request_adapter(&wgpu::RequestAdapterOptions {
            power_preference: wgpu::PowerPreference::HighPerformance,
            compatible_surface: None,
            force_fallback_adapter: false,
            apply_limit_buckets: false,
        })
        .await
        .expect("找不到 GPU adapter");
    let (device, queue) = adapter
        .request_device(&wgpu::DeviceDescriptor::default())
        .await
        .expect("创建 device 失败");
    let mut renderer = Renderer::new(device, queue, scene, DEFAULT_WIDTH, DEFAULT_HEIGHT, wgpu::TextureFormat::Rgba8Unorm).await;
    renderer.render_to_png(output_path, time).await;
}

/// 解析场景路径：命令行给定 > 可执行文件同级的 scenes/ > 当前目录 scenes/。
/// app bundle 里场景放在 Contents/Resources/scenes/。
fn resolve_scene(explicit: Option<&str>) -> String {
    if let Some(p) = explicit {
        return p.to_string();
    }
    let candidates = [
        "scenes/demo.json".to_string(),
        std::env::current_exe().ok()
            .and_then(|e| e.parent().map(|p| p.join("../Resources/scenes/demo.json")))
            .map(|p| p.to_string_lossy().into_owned())
            .unwrap_or_default(),
    ];
    candidates.into_iter().find(|p| Path::new(p).exists())
        .unwrap_or_else(|| "scenes/demo.json".to_string())
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let explicit_window = args.iter().any(|a| a == "--window" || a == "-w");
    // .app bundle 双击启动（无参数）默认进窗口模式
    // 检测方式：exe 的 ../../Info.plist 存在（Contents/MacOS/exe → Contents/Info.plist）
    let bundle_resources = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().and_then(|macos| macos.parent().map(|contents| (
            contents.join("Info.plist"),
            contents.join("Resources"),
        ))))
        .filter(|(plist, _)| plist.exists());
    let in_bundle = bundle_resources.is_some();
    if let Some((_, resources)) = &bundle_resources {
        // app 双击时 cwd 不是 bundle，切到 Resources 让 scenes/ assets/ 相对路径生效
        let _ = std::env::set_current_dir(resources);
    }
    let window_mode = explicit_window || (in_bundle && args.len() == 1);

    if window_mode {
        if in_bundle {
            println!("app bundle 模式，进入原生窗口");
        }
        let explicit = args.get(1).filter(|s| !s.starts_with('-'));
        let scene_path = resolve_scene(explicit.map(String::as_str));
        window::run(&scene_path);
        return;
    }

    let path = args.get(1).map(String::as_str).unwrap_or("render.png");
    let scene_explicit = args.get(2).map(String::as_str);
    let scene_path = resolve_scene(scene_explicit);
    let time: f32 = args.get(3).and_then(|s| s.parse().ok()).unwrap_or(1.5);
    pollster::block_on(offscreen(path, &scene_path, time));
}
