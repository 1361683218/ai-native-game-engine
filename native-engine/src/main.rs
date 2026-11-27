//! Native Engine —— 从零用 Rust + wgpu 写的多 pass 3D 渲染器。
//! 不依赖任何引擎框架。pass 顺序与公式提炼自 UE5.6 / Filament 源码。
//!
//! Pass 链（对齐 DeferredShadingRenderer.cpp + PostProcessing.cpp:440 EPass）：
//!   1. ShadowDepths    —— 光源视角写 shadow map
//!   2. SkyAtmosphere   —— 全屏三角形程序化天空
//!   3. BasePass        —— PBR + PCF 阴影 + 指数高度雾 → 输出线性 HDR
//!   4. Bloom           —— 亮度提取 + 分离式高斯模糊（H/V）
//!   5. Tonemap         —— ACES + gamma，输出最终 LDR
//! 离屏渲染输出 PNG，用于截图自测。下一步接原生窗口。

mod geometry;
mod math;
mod scene;

use geometry::{cube, plane, sphere, Vertex};
use image::RgbaImage;
use math::{Mat4, Vec3};
use std::path::Path;
use wgpu::util::DeviceExt;

const PBR_SHADER: &str = include_str!("shaders/pbr.wgsl");
const SHADOW_SHADER: &str = include_str!("shaders/shadow.wgsl");
const SKY_SHADER: &str = include_str!("shaders/sky.wgsl");
const POST_SHADER: &str = include_str!("shaders/post.wgsl");
// Uniforms = 4 mat4 + 7 vec4 = 368 字节，动态 offset 需 256 对齐 → stride 512
const UNIFORM_STRIDE: usize = 512;
const WIDTH: u32 = 1280;
const HEIGHT: u32 = 720;
const SHADOW_SIZE: u32 = 2048;

#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct Uniforms {
    view_proj: [[f32; 4]; 4],
    model: [[f32; 4]; 4],
    normal_matrix: [[f32; 4]; 4],
    camera_pos: [f32; 4],
    light_dir: [f32; 4],
    light_color: [f32; 4],
    albedo: [f32; 4],
    params: [f32; 4],
    light_view_proj: [[f32; 4]; 4],
    fog_params: [f32; 4],
    sun_params: [f32; 4],
}

#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct SkyUniforms {
    cam_right: [f32; 4],
    cam_up: [f32; 4],
    cam_forward: [f32; 4],
    camera_pos: [f32; 4],
    sun_dir: [f32; 4],
    params: [f32; 4],
}

#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct PostUniforms {
    params: [f32; 4], // threshold, bloom_intensity, exposure, unused
    texel: [f32; 4],  // 1/width, 1/height
}

struct Mesh {
    vertex_buffer: wgpu::Buffer,
    index_buffer: wgpu::Buffer,
    index_count: u32,
}

impl Mesh {
    fn new(device: &wgpu::Device, vertices: &[Vertex], indices: &[u16]) -> Self {
        Self {
            vertex_buffer: device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("Vertex Buffer"),
                contents: bytemuck::cast_slice(vertices),
                usage: wgpu::BufferUsages::VERTEX,
            }),
            index_buffer: device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("Index Buffer"),
                contents: bytemuck::cast_slice(indices),
                usage: wgpu::BufferUsages::INDEX,
            }),
            index_count: indices.len() as u32,
        }
    }
}

/// 创建一个离屏颜色纹理（可渲染 + 可采样）
fn color_target(device: &wgpu::Device, label: &str, w: u32, h: u32, format: wgpu::TextureFormat, copy_src: bool) -> wgpu::Texture {
    let mut usage = wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::TEXTURE_BINDING;
    if copy_src { usage |= wgpu::TextureUsages::COPY_SRC; }
    device.create_texture(&wgpu::TextureDescriptor {
        label: Some(label),
        size: wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
        format, usage, view_formats: &[],
    })
}

async fn render_frame(output_path: &str, scene_path: &str, time: f32) {
    let scene = scene::Scene::load(Path::new(scene_path)).unwrap_or_else(|e| panic!("{}", e));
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

    let hdr_format = wgpu::TextureFormat::Rgba16Float; // 线性 HDR 场景
    let ldr_format = wgpu::TextureFormat::Rgba8Unorm; // 最终 LDR 输出
    let pbr_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("PBR Shader"), source: wgpu::ShaderSource::Wgsl(PBR_SHADER.into()),
    });
    let shadow_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("Shadow Shader"), source: wgpu::ShaderSource::Wgsl(SHADOW_SHADER.into()),
    });
    let sky_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("Sky Shader"), source: wgpu::ShaderSource::Wgsl(SKY_SHADER.into()),
    });
    let post_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("Post Shader"), source: wgpu::ShaderSource::Wgsl(POST_SHADER.into()),
    });

    // ---------- 相机 / 光源 ----------
    let aspect = WIDTH as f32 / HEIGHT as f32;
    let fov = scene.fov.to_radians();
    let proj = Mat4::perspective(fov, aspect, 0.1, 100.0);
    let orbit = time * scene.orbit_speed;
    let eye = Vec3::new(orbit.sin() * scene.camera_distance, scene.camera_height, orbit.cos() * scene.camera_distance);
    let target = Vec3::new(0.0, scene.camera_target_y, 0.0);
    let view_mat = Mat4::look_at(eye, target, Vec3::new(0.0, 1.0, 0.0));
    let view_proj = proj.multiply(&view_mat);
    let forward = (target - eye).normalize();
    let right = Vec3::new(0.0, 1.0, 0.0).cross(forward).normalize();
    let up = forward.cross(right).normalize();

    let light_dir = Vec3::new(scene.light_dir[0], scene.light_dir[1], scene.light_dir[2]).normalize();
    let light_pos = light_dir * 18.0;
    let light_view = Mat4::look_at(light_pos, Vec3::new(0.0, 0.0, 0.0), Vec3::new(0.0, 1.0, 0.0));
    let light_proj = Mat4::orthographic(-12.0, 12.0, -12.0, 12.0, 0.1, 60.0);
    let light_view_proj = light_proj.multiply(&light_view);

    // ---------- Uniform buffers ----------
    let uniform_buffer = device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("Uniform Buffer"),
        size: (UNIFORM_STRIDE * 16) as u64, // 最多 8 个实体 × 2 slot
        usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
        mapped_at_creation: false,
    });

    let pbr_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("PBR BGL"),
        entries: &[
            wgpu::BindGroupLayoutEntry {
                binding: 0,
                visibility: wgpu::ShaderStages::VERTEX | wgpu::ShaderStages::FRAGMENT,
                ty: wgpu::BindingType::Buffer {
                    ty: wgpu::BufferBindingType::Uniform,
                    has_dynamic_offset: true,
                    min_binding_size: Some(std::num::NonZeroU64::new(std::mem::size_of::<Uniforms>() as u64).unwrap()),
                },
                count: None,
            },
            wgpu::BindGroupLayoutEntry {
                binding: 1,
                visibility: wgpu::ShaderStages::FRAGMENT,
                ty: wgpu::BindingType::Texture {
                    sample_type: wgpu::TextureSampleType::Depth,
                    view_dimension: wgpu::TextureViewDimension::D2,
                    multisampled: false,
                },
                count: None,
            },
            wgpu::BindGroupLayoutEntry {
                binding: 2,
                visibility: wgpu::ShaderStages::FRAGMENT,
                ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Comparison),
                count: None,
            },
        ],
    });
    let shadow_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("Shadow BGL"),
        entries: &[wgpu::BindGroupLayoutEntry {
            binding: 0,
            visibility: wgpu::ShaderStages::VERTEX,
            ty: wgpu::BindingType::Buffer {
                ty: wgpu::BufferBindingType::Uniform,
                has_dynamic_offset: true,
                min_binding_size: Some(std::num::NonZeroU64::new(std::mem::size_of::<Uniforms>() as u64).unwrap()),
            },
            count: None,
        }],
    });
    let sky_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("Sky BGL"),
        entries: &[wgpu::BindGroupLayoutEntry {
            binding: 0,
            visibility: wgpu::ShaderStages::FRAGMENT,
            ty: wgpu::BindingType::Buffer {
                ty: wgpu::BufferBindingType::Uniform,
                has_dynamic_offset: false,
                min_binding_size: None,
            },
            count: None,
        }],
    });
    // 后处理 BGL：uniform + sampler + src_tex + bloom_tex
    // bright/blur pass 把 binding3 绑到 src_tex 自己（dummy），composite 绑真正的 bloom
    let post_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("Post BGL"),
        entries: &[
            wgpu::BindGroupLayoutEntry {
                binding: 0,
                visibility: wgpu::ShaderStages::FRAGMENT,
                ty: wgpu::BindingType::Buffer {
                    ty: wgpu::BufferBindingType::Uniform,
                    has_dynamic_offset: false,
                    min_binding_size: None,
                },
                count: None,
            },
            wgpu::BindGroupLayoutEntry {
                binding: 1,
                visibility: wgpu::ShaderStages::FRAGMENT,
                ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering),
                count: None,
            },
            wgpu::BindGroupLayoutEntry {
                binding: 2,
                visibility: wgpu::ShaderStages::FRAGMENT,
                ty: wgpu::BindingType::Texture {
                    sample_type: wgpu::TextureSampleType::Float { filterable: true },
                    view_dimension: wgpu::TextureViewDimension::D2,
                    multisampled: false,
                },
                count: None,
            },
            wgpu::BindGroupLayoutEntry {
                binding: 3,
                visibility: wgpu::ShaderStages::FRAGMENT,
                ty: wgpu::BindingType::Texture {
                    sample_type: wgpu::TextureSampleType::Float { filterable: true },
                    view_dimension: wgpu::TextureViewDimension::D2,
                    multisampled: false,
                },
                count: None,
            },
        ],
    });

    let vertex_layout = wgpu::VertexBufferLayout {
        array_stride: std::mem::size_of::<Vertex>() as u64,
        step_mode: wgpu::VertexStepMode::Vertex,
        attributes: &[
            wgpu::VertexAttribute { offset: 0, shader_location: 0, format: wgpu::VertexFormat::Float32x3 },
            wgpu::VertexAttribute { offset: 12, shader_location: 1, format: wgpu::VertexFormat::Float32x3 },
        ],
    };

    // ---------- Pipelines ----------
    let shadow_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some("Shadow Layout"), bind_group_layouts: &[Some(&shadow_bgl)], immediate_size: 0,
    });
    let shadow_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
        label: Some("Shadow Pipeline"),
        layout: Some(&shadow_pipeline_layout),
        vertex: wgpu::VertexState {
            module: &shadow_module, entry_point: Some("vs_main"),
            buffers: &[Some(vertex_layout.clone())], compilation_options: Default::default(),
        },
        fragment: None,
        primitive: wgpu::PrimitiveState {
            topology: wgpu::PrimitiveTopology::TriangleList,
            cull_mode: Some(wgpu::Face::Back), ..Default::default()
        },
        depth_stencil: Some(wgpu::DepthStencilState {
            format: wgpu::TextureFormat::Depth32Float,
            depth_write_enabled: Some(true),
            depth_compare: Some(wgpu::CompareFunction::Less),
            stencil: Default::default(),
            bias: wgpu::DepthBiasState { constant: 2, slope_scale: 2.0, clamp: 0.0 },
        }),
        multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
        multiview_mask: None, cache: None,
    });

    let sky_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some("Sky Layout"), bind_group_layouts: &[Some(&sky_bgl)], immediate_size: 0,
    });
    let sky_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
        label: Some("Sky Pipeline"),
        layout: Some(&sky_pipeline_layout),
        vertex: wgpu::VertexState {
            module: &sky_module, entry_point: Some("vs_main"),
            buffers: &[], compilation_options: Default::default(),
        },
        fragment: Some(wgpu::FragmentState {
            module: &sky_module, entry_point: Some("fs_main"),
            targets: &[Some(wgpu::ColorTargetState {
                format: hdr_format, blend: None, write_mask: wgpu::ColorWrites::ALL,
            })],
            compilation_options: Default::default(),
        }),
        primitive: wgpu::PrimitiveState {
            topology: wgpu::PrimitiveTopology::TriangleList, cull_mode: None, ..Default::default()
        },
        depth_stencil: Some(wgpu::DepthStencilState {
            format: wgpu::TextureFormat::Depth24Plus,
            depth_write_enabled: Some(false),
            depth_compare: Some(wgpu::CompareFunction::LessEqual),
            stencil: Default::default(), bias: Default::default(),
        }),
        multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
        multiview_mask: None, cache: None,
    });

    let pbr_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some("PBR Layout"), bind_group_layouts: &[Some(&pbr_bgl)], immediate_size: 0,
    });
    let pbr_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
        label: Some("PBR Pipeline"),
        layout: Some(&pbr_pipeline_layout),
        vertex: wgpu::VertexState {
            module: &pbr_module, entry_point: Some("vs_main"),
            buffers: &[Some(vertex_layout)], compilation_options: Default::default(),
        },
        fragment: Some(wgpu::FragmentState {
            module: &pbr_module, entry_point: Some("fs_main"),
            targets: &[Some(wgpu::ColorTargetState {
                format: hdr_format, blend: None, write_mask: wgpu::ColorWrites::ALL,
            })],
            compilation_options: Default::default(),
        }),
        primitive: wgpu::PrimitiveState {
            topology: wgpu::PrimitiveTopology::TriangleList,
            cull_mode: Some(wgpu::Face::Back), ..Default::default()
        },
        depth_stencil: Some(wgpu::DepthStencilState {
            format: wgpu::TextureFormat::Depth24Plus,
            depth_write_enabled: Some(true),
            depth_compare: Some(wgpu::CompareFunction::Less),
            stencil: Default::default(), bias: Default::default(),
        }),
        multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
        multiview_mask: None, cache: None,
    });

    // 后处理 pipelines（共用全屏顶点着色器 + post layout，format 依输出目标而定）
    let post_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some("Post Layout"), bind_group_layouts: &[Some(&post_bgl)], immediate_size: 0,
    });
    let make_post_pipeline = |label: &str, entry: &str, format: wgpu::TextureFormat| {
        device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some(label),
            layout: Some(&post_pipeline_layout),
            vertex: wgpu::VertexState {
                module: &post_module, entry_point: Some("vs_fullscreen"),
                buffers: &[], compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &post_module, entry_point: Some(entry),
                targets: &[Some(wgpu::ColorTargetState {
                    format, blend: None, write_mask: wgpu::ColorWrites::ALL,
                })],
                compilation_options: Default::default(),
            }),
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList, cull_mode: None, ..Default::default()
            },
            depth_stencil: None,
            multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
            multiview_mask: None, cache: None,
        })
    };
    let bright_pipeline = make_post_pipeline("Bright Pass", "fs_bright", hdr_format);
    let blur_h_pipeline = make_post_pipeline("Blur H Pass", "fs_blur_h", hdr_format);
    let blur_v_pipeline = make_post_pipeline("Blur V Pass", "fs_blur_v", hdr_format);
    let composite_pipeline = make_post_pipeline("Composite Pass", "fs_composite", ldr_format);

    // ---------- 几何（数据驱动：按 scene.entities 生成）----------
    // 缓存三种基础形状的顶点数据，避免重复生成
    let cube_data = cube();
    let sphere_data = sphere(1.0, 32, 24);
    let meshes: Vec<Mesh> = scene.entities.iter().map(|e| {
        let (v, idx) = match e.shape.as_str() {
            "plane" => plane(e.size),
            "sphere" => sphere_data.clone(),
            _ => cube_data.clone(), // cube 及未知形状
        };
        Mesh::new(&device, &v, &idx)
    }).collect();

    let mut uniforms: Vec<Uniforms> = Vec::new();
    for e in &scene.entities {
        // model = 平移 × 旋转Y × 缩放（直接构造列主序矩阵）
        let spin = e.spin * time;
        let (c, s) = (spin.cos(), spin.sin());
        let sx = e.scale[0]; let sy = e.scale[1]; let sz = e.scale[2];
        // 对 sphere 用 radius 作为额外缩放
        let radius_scale = if e.shape == "sphere" { e.radius } else { 1.0 };
        let mut model = Mat4::identity();
        model.cols[0] = [c * sx * radius_scale, 0.0, -s * sx * radius_scale, 0.0];
        model.cols[1] = [0.0, sy * radius_scale, 0.0, 0.0];
        model.cols[2] = [s * sz * radius_scale, 0.0, c * sz * radius_scale, 0.0];
        model.cols[3] = [e.position[0], e.position[1], e.position[2], 1.0];
        uniforms.push(Uniforms {
            view_proj: view_proj.cols,
            model: model.cols,
            normal_matrix: model.cols,
            camera_pos: [eye.x, eye.y, eye.z, 1.0],
            light_dir: [light_dir.x, light_dir.y, light_dir.z, 0.0],
            light_color: [scene.light_color[0], scene.light_color[1], scene.light_color[2], scene.light_intensity],
            albedo: [e.color[0], e.color[1], e.color[2], e.metallic],
            params: [e.roughness, 1.0, e.emissive, 0.0],
            light_view_proj: light_view_proj.cols,
            fog_params: [scene.fog_color[0], scene.fog_color[1], scene.fog_color[2], scene.fog_density],
            sun_params: [light_dir.x, light_dir.y, light_dir.z, scene.sun_disc],
        });
    }
    // uniform buffer 容量检查（每实体 2 slot）
    let needed = scene.entities.len() * 2;
    assert!(needed <= 16, "实体数 {} 超过 uniform buffer 容量（最多 8 个）", scene.entities.len());
    for (i, u) in uniforms.iter().enumerate() {
        queue.write_buffer(&uniform_buffer, ((i * 2) * UNIFORM_STRIDE) as u64, bytemuck::bytes_of(u));
        let mut shadow_u = *u;
        shadow_u.view_proj = light_view_proj.cols;
        queue.write_buffer(&uniform_buffer, ((i * 2 + 1) * UNIFORM_STRIDE) as u64, bytemuck::bytes_of(&shadow_u));
    }

    // ---------- 渲染目标 ----------
    let shadow_texture = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("Shadow Map"),
        size: wgpu::Extent3d { width: SHADOW_SIZE, height: SHADOW_SIZE, depth_or_array_layers: 1 },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Depth32Float,
        usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::TEXTURE_BINDING,
        view_formats: &[],
    });
    let shadow_view = shadow_texture.create_view(&wgpu::TextureViewDescriptor::default());
    let shadow_sampler = device.create_sampler(&wgpu::SamplerDescriptor {
        label: Some("Shadow Sampler"),
        address_mode_u: wgpu::AddressMode::ClampToEdge,
        address_mode_v: wgpu::AddressMode::ClampToEdge,
        address_mode_w: wgpu::AddressMode::ClampToEdge,
        compare: Some(wgpu::CompareFunction::LessEqual),
        ..Default::default()
    });
    let depth_texture = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("Depth Target"),
        size: wgpu::Extent3d { width: WIDTH, height: HEIGHT, depth_or_array_layers: 1 },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Depth24Plus, usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
        view_formats: &[],
    });
    let depth_view = depth_texture.create_view(&wgpu::TextureViewDescriptor::default());

    let hdr_texture = color_target(&device, "HDR Scene", WIDTH, HEIGHT, hdr_format, false);
    let hdr_view = hdr_texture.create_view(&wgpu::TextureViewDescriptor::default());
    let bright_texture = color_target(&device, "Bright", WIDTH, HEIGHT, hdr_format, false);
    let bright_view = bright_texture.create_view(&wgpu::TextureViewDescriptor::default());
    let blur_texture = color_target(&device, "Blur Temp", WIDTH, HEIGHT, hdr_format, false);
    let blur_view = blur_texture.create_view(&wgpu::TextureViewDescriptor::default());
    let final_texture = color_target(&device, "Final LDR", WIDTH, HEIGHT, ldr_format, true);
    let final_view = final_texture.create_view(&wgpu::TextureViewDescriptor::default());

    // ---------- Bind groups ----------
    let uniform_binding = |offset: u64| wgpu::BindingResource::Buffer(wgpu::BufferBinding {
        buffer: &uniform_buffer, offset,
        size: Some(std::num::NonZeroU64::new(std::mem::size_of::<Uniforms>() as u64).unwrap()),
    });
    let shadow_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("Shadow BG"), layout: &shadow_bgl,
        entries: &[wgpu::BindGroupEntry { binding: 0, resource: uniform_binding(0) }],
    });
    let pbr_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("PBR BG"), layout: &pbr_bgl,
        entries: &[
            wgpu::BindGroupEntry { binding: 0, resource: uniform_binding(0) },
            wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::TextureView(&shadow_view) },
            wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::Sampler(&shadow_sampler) },
        ],
    });
    let sky_uniforms = SkyUniforms {
        cam_right: [right.x, right.y, right.z, (fov * 0.5).tan()],
        cam_up: [up.x, up.y, up.z, aspect],
        cam_forward: [forward.x, forward.y, forward.z, 0.0],
        camera_pos: [eye.x, eye.y, eye.z, 1.0],
        sun_dir: [light_dir.x, light_dir.y, light_dir.z, scene.sun_disc],
        params: [scene.exposure, 0.0, 0.0, 0.0],
    };
    let sky_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("Sky Uniform"), contents: bytemuck::bytes_of(&sky_uniforms),
        usage: wgpu::BufferUsages::UNIFORM,
    });
    let sky_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("Sky BG"), layout: &sky_bgl,
        entries: &[wgpu::BindGroupEntry { binding: 0, resource: sky_buffer.as_entire_binding() }],
    });

    let post_uniforms = PostUniforms {
        params: [scene.bloom_threshold, scene.bloom_intensity, scene.exposure, 0.0],
        texel: [1.0 / WIDTH as f32, 1.0 / HEIGHT as f32, 0.0, 0.0],
    };
    let post_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("Post Uniform"), contents: bytemuck::bytes_of(&post_uniforms),
        usage: wgpu::BufferUsages::UNIFORM,
    });
    let linear_sampler = device.create_sampler(&wgpu::SamplerDescriptor {
        label: Some("Post Sampler"),
        address_mode_u: wgpu::AddressMode::ClampToEdge,
        address_mode_v: wgpu::AddressMode::ClampToEdge,
        address_mode_w: wgpu::AddressMode::ClampToEdge,
        mag_filter: wgpu::FilterMode::Linear,
        min_filter: wgpu::FilterMode::Linear,
        ..Default::default()
    });
    // 每个 post pass 的 bind group：src + dummy(绑自己) / composite 绑 bloom
    let make_post_bg = |label: &str, src: &wgpu::TextureView, bloom: &wgpu::TextureView| {
        device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some(label), layout: &post_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: post_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::Sampler(&linear_sampler) },
                wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(src) },
                wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::TextureView(bloom) },
            ],
        })
    };
    let bright_bg = make_post_bg("Bright BG", &hdr_view, &hdr_view);
    let blur_h_bg = make_post_bg("BlurH BG", &bright_view, &bright_view);
    let blur_v_bg = make_post_bg("BlurV BG", &blur_view, &blur_view);
    let composite_bg = make_post_bg("Composite BG", &hdr_view, &bright_view);

    // ---------- 编码 pass ----------
    let mut encoder = device.create_command_encoder(&wgpu::CommandEncoderDescriptor { label: Some("Render Encoder") });

    // Pass 1: ShadowDepths
    {
        let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
            label: Some("Shadow Pass"),
            color_attachments: &[],
            depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                view: &shadow_view,
                depth_ops: Some(wgpu::Operations { load: wgpu::LoadOp::Clear(1.0), store: wgpu::StoreOp::Store }),
                stencil_ops: None,
            }),
            timestamp_writes: None, occlusion_query_set: None, multiview_mask: None,
        });
        pass.set_pipeline(&shadow_pipeline);
        for (i, mesh) in meshes.iter().enumerate() {
            let offset = ((i * 2 + 1) * UNIFORM_STRIDE) as u32;
            pass.set_bind_group(0, &shadow_bg, &[offset]);
            pass.set_vertex_buffer(0, mesh.vertex_buffer.slice(..));
            pass.set_index_buffer(mesh.index_buffer.slice(..), wgpu::IndexFormat::Uint16);
            pass.draw_indexed(0..mesh.index_count, 0, 0..1);
        }
    }

    // Pass 2 + 3: Sky + BasePass → HDR texture
    {
        let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
            label: Some("Base Pass"),
            color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                view: &hdr_view, depth_slice: None, resolve_target: None,
                ops: wgpu::Operations {
                    load: wgpu::LoadOp::Clear(wgpu::Color { r: 0.0, g: 0.0, b: 0.0, a: 1.0 }),
                    store: wgpu::StoreOp::Store,
                },
            })],
            depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                view: &depth_view,
                depth_ops: Some(wgpu::Operations { load: wgpu::LoadOp::Clear(1.0), store: wgpu::StoreOp::Store }),
                stencil_ops: None,
            }),
            timestamp_writes: None, occlusion_query_set: None, multiview_mask: None,
        });
        pass.set_pipeline(&sky_pipeline);
        pass.set_bind_group(0, &sky_bg, &[]);
        pass.draw(0..3, 0..1);
        pass.set_pipeline(&pbr_pipeline);
        for i in 0..meshes.len() {
            let offset = ((i * 2) * UNIFORM_STRIDE) as u32;
            pass.set_bind_group(0, &pbr_bg, &[offset]);
            pass.set_vertex_buffer(0, meshes[i].vertex_buffer.slice(..));
            pass.set_index_buffer(meshes[i].index_buffer.slice(..), wgpu::IndexFormat::Uint16);
            pass.draw_indexed(0..meshes[i].index_count, 0, 0..1);
        }
    }

    // Pass 4a: Bright extract
    {
        let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
            label: Some("Bright Pass"),
            color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                view: &bright_view, depth_slice: None, resolve_target: None,
                ops: wgpu::Operations { load: wgpu::LoadOp::Clear(wgpu::Color::BLACK), store: wgpu::StoreOp::Store },
            })],
            depth_stencil_attachment: None,
            timestamp_writes: None, occlusion_query_set: None, multiview_mask: None,
        });
        pass.set_pipeline(&bright_pipeline);
        pass.set_bind_group(0, &bright_bg, &[]);
        pass.draw(0..3, 0..1);
    }
    // Pass 4b: Blur H (bright → blur)
    {
        let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
            label: Some("Blur H Pass"),
            color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                view: &blur_view, depth_slice: None, resolve_target: None,
                ops: wgpu::Operations { load: wgpu::LoadOp::Clear(wgpu::Color::BLACK), store: wgpu::StoreOp::Store },
            })],
            depth_stencil_attachment: None,
            timestamp_writes: None, occlusion_query_set: None, multiview_mask: None,
        });
        pass.set_pipeline(&blur_h_pipeline);
        pass.set_bind_group(0, &blur_h_bg, &[]);
        pass.draw(0..3, 0..1);
    }
    // Pass 4c: Blur V (blur → bright)
    {
        let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
            label: Some("Blur V Pass"),
            color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                view: &bright_view, depth_slice: None, resolve_target: None,
                ops: wgpu::Operations { load: wgpu::LoadOp::Clear(wgpu::Color::BLACK), store: wgpu::StoreOp::Store },
            })],
            depth_stencil_attachment: None,
            timestamp_writes: None, occlusion_query_set: None, multiview_mask: None,
        });
        pass.set_pipeline(&blur_v_pipeline);
        pass.set_bind_group(0, &blur_v_bg, &[]);
        pass.draw(0..3, 0..1);
    }
    // Pass 5: Composite + Tonemap → final LDR
    {
        let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
            label: Some("Composite Pass"),
            color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                view: &final_view, depth_slice: None, resolve_target: None,
                ops: wgpu::Operations { load: wgpu::LoadOp::Clear(wgpu::Color::BLACK), store: wgpu::StoreOp::Store },
            })],
            depth_stencil_attachment: None,
            timestamp_writes: None, occlusion_query_set: None, multiview_mask: None,
        });
        pass.set_pipeline(&composite_pipeline);
        pass.set_bind_group(0, &composite_bg, &[]);
        pass.draw(0..3, 0..1);
    }

    // readback（从 final LDR）
    let bytes_per_row = WIDTH * 4;
    let padded_row = (bytes_per_row + 255) & !255;
    let readback = device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("Readback"),
        size: (padded_row * HEIGHT) as u64,
        usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
        mapped_at_creation: false,
    });
    encoder.copy_texture_to_buffer(
        wgpu::TexelCopyTextureInfo { texture: &final_texture, mip_level: 0, origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All },
        wgpu::TexelCopyBufferInfo { buffer: &readback, layout: wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(padded_row), rows_per_image: Some(HEIGHT) } },
        wgpu::Extent3d { width: WIDTH, height: HEIGHT, depth_or_array_layers: 1 },
    );
    queue.submit(std::iter::once(encoder.finish()));

    let slice = readback.slice(..);
    let (tx, rx) = std::sync::mpsc::channel();
    slice.map_async(wgpu::MapMode::Read, move |result| { tx.send(result).ok(); });
    device.poll(wgpu::PollType::Wait { submission_index: None, timeout: None }).expect("poll 失败");
    rx.recv().expect("map 回调未触发").expect("map 失败");
    let mapped = slice.get_mapped_range().expect("get_mapped_range 失败");
    let mut img = RgbaImage::new(WIDTH, HEIGHT);
    for y in 0..HEIGHT {
        let start = (y * padded_row) as usize;
        let src = &mapped[start..start + bytes_per_row as usize];
        for x in 0..WIDTH {
            let p = (x * 4) as usize;
            img.put_pixel(x, y, image::Rgba([src[p], src[p + 1], src[p + 2], src[p + 3]]));
        }
    }
    drop(mapped);
    readback.unmap();
    img.save(output_path).expect("保存 PNG 失败");
    println!("渲染完成: {}", output_path);
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let path = args.get(1).map(String::as_str).unwrap_or("render.png");
    let scene_path = args.get(2).map(String::as_str).unwrap_or("scenes/demo.json");
    let time: f32 = args.get(3).and_then(|s| s.parse().ok()).unwrap_or(1.5);
    pollster::block_on(render_frame(path, scene_path, time));
}
