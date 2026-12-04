//! Native Engine —— 从零用 Rust + wgpu 写的多 pass 3D 引擎。
//! 两种运行模式：
//!   - 离屏：输出 PNG（截图自测、回归测试）
//!   - 窗口：macOS 原生窗口 + 实时交互（--window）
//!   - daemon：长驻渲染服务（--daemon），stdin JSON 逐帧驱动 VM + 出图，供浏览器游戏用
//! 所有渲染代码自主可控，pass 顺序提炼自 UE5.6 / Filament 源码。

// v4.7：引擎核心已提到 lib.rs，bin 只保留 CLI 入口。
// 模块可独立编译检查、被测试和工具直接 import —— 模块可单独迭代的基础设施。
use native_engine::renderer::Renderer;
use native_engine::scene::Scene;
use std::path::Path;
use std::io::{self, BufRead, Write};

const DEFAULT_WIDTH: u32 = 1280;
const DEFAULT_HEIGHT: u32 = 720;

async fn offscreen(output_path: &str, scene_path: &str, time: f32,
                   vm_frames: Option<usize>, inputs: &str, dt_override: Option<f64>) {
    // .agx + --frames：跑 VM 逐帧逻辑，把最终状态同步到 scene 再渲染（端到端验证 VM→renderer）
    let scene = if scene_path.ends_with(".agx") {
        let src = std::fs::read_to_string(scene_path).unwrap_or_else(|e| panic!("读 .agx 失败: {}", e));
        let (json, body) = match native_engine::agx::vm::prepare(&src) {
            Ok(v) => v,
            Err(e) => panic!(".agx 准备失败 (行 {}): {} → {}", e.line, e.msg, e.next),
        };
        if let (Some(frames), Some(body)) = (vm_frames, body) {
            let mut rt = native_engine::agx::vm::Runtime::new(json);
            // v1.1：--dt 显式指定时与评分器同源（默认 time/frames 保持旧行为零回归）
            let dt = dt_override.unwrap_or((time as f64) / frames.max(1) as f64);
            // --input w,a,d：模拟按键（自动化验证可玩游戏用）
            let held: Vec<&str> = inputs.split(',').map(str::trim)
                .filter(|s| !s.is_empty()).collect();
            for _ in 0..frames {
                rt.clear_inputs();
                for k in &held { rt.set_input(k, true); }
                rt.step(&body, dt).unwrap_or_else(|e| panic!("VM 第 {} 行: {}", e.line, e.msg));
            }
            // v1.1：用 VM 最终 JSON 重建整个 Scene——画面与评分 trace 100% 同源。
            // 旧 apply_runtime 只同步少数字段（漏 camera.fov/post.exposure/lights[] 等），
            // 会渲染出"跟评分不一致"的画面（压幻觉漏洞）。from_value 从完整 JSON 重建，
            // 所有字段天然一致，且 _ready 生成的 lights/entities 都在 rt.scene 里。
            let final_s = Scene::from_value(&rt.scene)
                .unwrap_or_else(|e| panic!("重建 VM 最终场景失败: {}", e));
            println!("VM: {} 帧 × dt={:.4}s 完成（scene 从最终 JSON 完整重建）", frames, dt);
            final_s
        } else {
            Scene::from_value(&json).unwrap_or_else(|e| panic!("解析 .agx 场景失败: {}", e))
        }
    } else {
        Scene::load(Path::new(scene_path)).unwrap_or_else(|e| panic!("{}", e))
    };
    println!("场景: {} ({} 个实体)", scene.name, scene.entities.len());
    // v7.6 RHI：AGX_BACKEND=vulkan|metal|dx12|gl 限定后端；默认 all 零回归
    let (backend, warn) = engine_rhi::Backend::from_env();
    if let Some(w) = warn { eprintln!("RHI_WARN:{}", w); }
    println!("RHI_BACKEND_JSON:{{\"requested\":\"{}\",\"shaders\":[\"wgsl\",\"spirv\",\"msl\",\"dxil\"]}}", backend.as_str());
    // v9.1 启动分段计时：验证"热启动 ≤300ms / 冷 ≤1.2s"的硬数据来源。
    // 只在 AGX_STARTUP_PROFILE 设置时输出，默认零开销（Instant::now 仅 4 次）。
    let startup_t0 = std::time::Instant::now();
    let instance = wgpu::Instance::new(wgpu::InstanceDescriptor {
        backends: backend.wgpu_backends(),
        ..wgpu::InstanceDescriptor::new_without_display_handle()
    });
    let adapter = instance
        .request_adapter(&wgpu::RequestAdapterOptions {
            power_preference: wgpu::PowerPreference::HighPerformance,
            compatible_surface: None,
            force_fallback_adapter: false,
            apply_limit_buckets: false,
        })
        .await
        .expect("找不到 GPU adapter");
    let adapter_ms = startup_t0.elapsed().as_secs_f64() * 1000.0;
    // 平台能力探测 → 决定 features / 档位 / 特性开关
    let caps = native_engine::capabilities::GpuCapabilities::detect(&adapter);
    println!("GPU_CAPS_JSON:{}", caps.to_json());
    let want_profile = std::env::var_os("AGX_PROFILE").is_none() && caps.supports_timestamp;
    let mut features = if want_profile { caps.device_features() } else { wgpu::Features::empty() };
    // 硬件光追（ray query）：adapter 支持时请求实验特性。必须用 ExperimentalFeatures token
    // 显式接受实验 API 风险，否则 wgpu 报 ExperimentalFeaturesNotEnabled 拒绝创建 device。
    let rt_enabled = caps.supports_ray_query && std::env::var_os("AGX_NO_RT").is_none();
    if rt_enabled { features |= wgpu::Features::EXPERIMENTAL_RAY_QUERY; }
    let experimental = if rt_enabled {
        // SAFETY: 我们仅用 ray query 做只读阴影/反射查询，不依赖未完成的行为；
        // 出问题可通过 AGX_NO_RT=1 关闭回退到传统 shadow map。
        unsafe { wgpu::ExperimentalFeatures::enabled() }
    } else {
        wgpu::ExperimentalFeatures::disabled()
    };
    println!("RT_ENABLED_JSON:{{\"ray_query\":{}}}", rt_enabled);
    // v4.0 RT：默认 limits 的 max_blas_geometry_count=0，建 BLAS 会 Validation Error。
    // 只在 RT 开启时把 adapter 的三个加速结构上限透传（其余保持默认）。
    let mut limits = wgpu::Limits::default();
    if rt_enabled {
        let a = adapter.limits();
        limits.max_blas_primitive_count = a.max_blas_primitive_count;
        limits.max_blas_geometry_count = a.max_blas_geometry_count;
        limits.max_tlas_instance_count = a.max_tlas_instance_count;
        limits.max_acceleration_structures_per_shader_stage = a.max_acceleration_structures_per_shader_stage;
    }
    let (device, queue) = adapter
        .request_device(&wgpu::DeviceDescriptor {
            required_features: features,
            required_limits: limits,
            experimental_features: experimental,
            ..Default::default()
        })
        .await
        .expect("创建 device 失败");
    let device_ms = startup_t0.elapsed().as_secs_f64() * 1000.0 - adapter_ms;
    // 离屏渲染分辨率：默认 1280×720；环境变量 AGX_WIDTH/AGX_HEIGHT 可覆盖（真 4K 出片）。
    // 上限用 adapter 的 max_texture_dimension_2d 裁剪，避免超硬件限制崩 device。
    let width: u32 = std::env::var("AGX_WIDTH").ok().and_then(|s| s.parse().ok())
        .unwrap_or(DEFAULT_WIDTH).min(caps.max_texture_dimension);
    let height: u32 = std::env::var("AGX_HEIGHT").ok().and_then(|s| s.parse().ok())
        .unwrap_or(DEFAULT_HEIGHT).min(caps.max_texture_dimension);
    println!("RENDER_SIZE_JSON:{{\"width\":{},\"height\":{}}}", width, height);
    let mut renderer = Renderer::new(device, queue, scene, width, height, wgpu::TextureFormat::Rgba8Unorm, &caps).await;
    let render_ready_ms = startup_t0.elapsed().as_secs_f64() * 1000.0;
    renderer.render_to_png(output_path, time).await;
    let total_ms = startup_t0.elapsed().as_secs_f64() * 1000.0;
    if std::env::var_os("AGX_STARTUP_PROFILE").is_some() {
        let r = (render_ready_ms - (adapter_ms + device_ms)).max(0.0);
        println!("STARTUP_PROFILE_JSON:{{\"adapter_ms\":{:.2},\"device_ms\":{:.2},\"renderer_ms\":{:.2},\"renderer_self_ms\":{:.2},\"first_frame_ms\":{:.2},\"total_ms\":{:.2},\"warm\":false}}",
                 adapter_ms, device_ms, r, renderer.creation_ms(), total_ms - render_ready_ms, total_ms);
    }
    renderer.report_gpu_stats();
}

/// v7.3 daemon 模式：GPU/Renderer 初始化一次，stdin 逐帧收 {"held":["w"],"dt":0.016}
/// → 跑 _update(dt) → 渲染 PNG → stdout 返回路径+状态。浏览器游戏的服务端。
/// 复用 window.rs 的输入链（clear_inputs/set_input/step），但输出 PNG 而非窗口。
async fn daemon(scene_path: &str, out_dir: &str) {
    use native_engine::agx::vm::{self, Runtime};
    let src = std::fs::read_to_string(scene_path).unwrap_or_else(|e| panic!("读 .agx 失败: {}", e));
    let (json, body) = vm::prepare(&src).unwrap_or_else(|e| panic!(".agx 准备失败: {}", e.next));
    let mut rt = Runtime::new(json.clone());
    let scene = Scene::from_value(&json).unwrap_or_else(|e| panic!("解析场景失败: {}", e));

    let startup_t0 = std::time::Instant::now();  // v9.1: daemon 启动分段计时
    let instance = wgpu::Instance::new(wgpu::InstanceDescriptor::new_without_display_handle());
    let adapter = instance.request_adapter(&wgpu::RequestAdapterOptions {
        power_preference: wgpu::PowerPreference::HighPerformance,
        compatible_surface: None, force_fallback_adapter: false, apply_limit_buckets: false,
    }).await.expect("找不到 GPU adapter");
    let adapter_ms = startup_t0.elapsed().as_secs_f64() * 1000.0;
    let caps = native_engine::capabilities::GpuCapabilities::detect(&adapter);
    let features = if std::env::var_os("AGX_PROFILE").is_none() && caps.supports_timestamp {
        caps.device_features()
    } else { wgpu::Features::empty() };
    let (device, queue) = adapter.request_device(&wgpu::DeviceDescriptor {
        required_features: features, required_limits: wgpu::Limits::default(),
        ..Default::default()
    }).await.expect("创建 device 失败");
    let device_ms = startup_t0.elapsed().as_secs_f64() * 1000.0 - adapter_ms;
    // 游戏预览可用 AGX_WIDTH/HEIGHT 降分辨率提速（PNG 编码是瓶颈）
    let w: u32 = std::env::var("AGX_WIDTH").ok().and_then(|s| s.parse().ok()).unwrap_or(1280);
    let h: u32 = std::env::var("AGX_HEIGHT").ok().and_then(|s| s.parse().ok()).unwrap_or(720);
    let mut renderer = Renderer::new(device, queue, scene, w, h, wgpu::TextureFormat::Rgba8Unorm, &caps).await;
    let ready_ms = startup_t0.elapsed().as_secs_f64() * 1000.0;
    if std::env::var_os("AGX_STARTUP_PROFILE").is_some() {
        let r = ready_ms - adapter_ms - device_ms;
        println!("DAEMON_STARTUP_JSON:{{\"adapter_ms\":{:.2},\"device_ms\":{:.2},\"renderer_ms\":{:.2},\"renderer_self_ms\":{:.2},\"ready_ms\":{:.2}}}",
                 adapter_ms, device_ms, r, renderer.creation_ms(), ready_ms);
    }
    let _ = std::fs::create_dir_all(out_dir);

    println!("DAEMON_READY:{{\"frames\":0}}");
    io::stdout().flush().ok();
    let stdin = io::stdin();
    let mut frame = 0u64;
    for line in stdin.lock().lines() {
        let line = match line { Ok(l) => l, Err(_) => break };
        let req: serde_json::Value = match serde_json::from_str(&line) {
            Ok(v) => v,
            Err(e) => { println!("{{\"ok\":false,\"error\":\"JSON 无效: {}\"}}", e); io::stdout().flush().ok(); continue; }
        };
        let dt = req.get("dt").and_then(|v| v.as_f64()).unwrap_or(1.0/30.0);
        rt.clear_inputs();
        if let Some(held) = req.get("held").and_then(|v| v.as_array()) {
            for k in held.iter().filter_map(|v| v.as_str()) { rt.set_input(k, true); }
        }
        if let Some(body) = body.as_ref() {
            if let Err(e) = rt.step(body, dt) {
                println!("{{\"ok\":false,\"error\":\"_update 第 {}: {}\"}}", e.line, e.msg);
                io::stdout().flush().ok(); continue;
            }
        }
        // 与 window.rs 同款：apply_runtime 只改值不改结构，GPU 资源复用
        renderer.scene_mut().apply_runtime(&rt.scene);
        // daemon 是长驻进程：本帧日志无人消费，必须回收否则跨帧单调增长
        rt.recycle_frame_logs();
        frame += 1;
        let png = format!("{}/frame_{:06}.png", out_dir, frame);
        renderer.render_to_png(&png, (dt * frame as f64) as f32).await;
        // 玩家位置从实体里读（游戏 HUD 用）
        let player = rt.scene.get("entities").and_then(|v| v.as_array())
            .and_then(|es| es.iter().find(|e| e.get("id").and_then(|v| v.as_str()) == Some("player")))
            .and_then(|e| e.get("position")).cloned().unwrap_or(serde_json::json!([0,0,0]));
        println!("{{\"ok\":true,\"frame\":{},\"png\":\"{}\",\"player\":{}}}", frame, png, player);
        io::stdout().flush().ok();
    }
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

    // v7.3 daemon：长驻渲染，浏览器游戏逐帧驱动
    if args.iter().any(|a| a == "--daemon") {
        let scene = args.get(1).filter(|s| !s.starts_with('-')).map(String::as_str)
            .unwrap_or("scenes/game.agx");
        let out = args.iter().position(|a| a == "--out")
            .and_then(|i| args.get(i + 1)).map(String::as_str)
            .unwrap_or("projects/.studio/frames");
        pollster::block_on(daemon(scene, out));
        return;
    }

    if window_mode {
        if in_bundle {
            println!("app bundle 模式，进入原生窗口");
        }
        let explicit = args.get(1).filter(|s| !s.starts_with('-'));
        let scene_path = resolve_scene(explicit.map(String::as_str));
        native_engine::window::run(&scene_path);
        return;
    }

    let path = args.get(1).map(String::as_str).unwrap_or("render.png");
    let scene_explicit = args.get(2).map(String::as_str);
    let scene_path = resolve_scene(scene_explicit);
    let time: f32 = args.get(3).and_then(|s| s.parse().ok()).unwrap_or(1.5);
    let vm_frames = args.iter().position(|a| a == "--frames")
        .and_then(|i| args.get(i + 1)).and_then(|s| s.parse().ok());
    let inputs = args.iter().position(|a| a == "--input")
        .and_then(|i| args.get(i + 1)).map(String::as_str).unwrap_or("");
    // v1.1 --dt：显式指定 VM 步长（与评分器 dt=0.1 同源）；不给则 time/frames（旧行为）
    let dt_override = args.iter().position(|a| a == "--dt")
        .and_then(|i| args.get(i + 1)).and_then(|s| s.parse::<f64>().ok());
    pollster::block_on(offscreen(path, &scene_path, time, vm_frames, inputs, dt_override));
}
