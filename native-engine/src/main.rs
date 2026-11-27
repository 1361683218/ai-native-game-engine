//! Native Engine —— 从零用 Rust + wgpu 写的 3D 渲染原型。
//! 不依赖任何引擎框架。渲染公式来自 Filament/UE 源码阅读。
//!
//! 当前为离屏渲染：输出 PNG，用于验证 PBR 正确性（截图自测）。
//! 下一步接原生窗口（macOS AppKit）实现交互。

mod geometry;
mod math;

use geometry::{cube, plane, sphere, Vertex};
use image::RgbaImage;
use math::{Mat4, Vec3};
use wgpu::util::DeviceExt;

const SHADER: &str = include_str!("shaders/pbr.wgsl");
const UNIFORM_STRIDE: usize = 256;
const WIDTH: u32 = 1280;
const HEIGHT: u32 = 720;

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

async fn render_frame(output_path: &str, time: f32) {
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

    let format = wgpu::TextureFormat::Rgba8Unorm;
    let shader = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("PBR Shader"),
        source: wgpu::ShaderSource::Wgsl(SHADER.into()),
    });

    let uniform_buffer = device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("Uniform Buffer"),
        size: (UNIFORM_STRIDE * 8) as u64,
        usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
        mapped_at_creation: false,
    });

    let bind_group_layout = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("Bind Group Layout"),
        entries: &[wgpu::BindGroupLayoutEntry {
            binding: 0,
            visibility: wgpu::ShaderStages::VERTEX | wgpu::ShaderStages::FRAGMENT,
            ty: wgpu::BindingType::Buffer {
                ty: wgpu::BufferBindingType::Uniform,
                has_dynamic_offset: true,
                min_binding_size: Some(std::num::NonZeroU64::new(std::mem::size_of::<Uniforms>() as u64).unwrap()),
            },
            count: None,
        }],
    });
    let pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some("Pipeline Layout"),
        bind_group_layouts: &[Some(&bind_group_layout)],
        immediate_size: 0,
    });

    let pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
        label: Some("PBR Pipeline"),
        layout: Some(&pipeline_layout),
        vertex: wgpu::VertexState {
            module: &shader,
            entry_point: Some("vs_main"),
            buffers: &[Some(wgpu::VertexBufferLayout {
                array_stride: std::mem::size_of::<Vertex>() as u64,
                step_mode: wgpu::VertexStepMode::Vertex,
                attributes: &[
                    wgpu::VertexAttribute { offset: 0, shader_location: 0, format: wgpu::VertexFormat::Float32x3 },
                    wgpu::VertexAttribute { offset: 12, shader_location: 1, format: wgpu::VertexFormat::Float32x3 },
                ],
            })],
            compilation_options: Default::default(),
        },
        fragment: Some(wgpu::FragmentState {
            module: &shader,
            entry_point: Some("fs_main"),
            targets: &[Some(wgpu::ColorTargetState {
                format,
                blend: Some(wgpu::BlendState::REPLACE),
                write_mask: wgpu::ColorWrites::ALL,
            })],
            compilation_options: Default::default(),
        }),
        primitive: wgpu::PrimitiveState {
            topology: wgpu::PrimitiveTopology::TriangleList,
            cull_mode: Some(wgpu::Face::Back),
            ..Default::default()
        },
        depth_stencil: Some(wgpu::DepthStencilState {
            format: wgpu::TextureFormat::Depth24Plus,
            depth_write_enabled: Some(true),
            depth_compare: Some(wgpu::CompareFunction::Less),
            stencil: Default::default(),
            bias: Default::default(),
        }),
        multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
        multiview_mask: None,
        cache: None,
    });

    let bind_group = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("Bind Group"),
        layout: &bind_group_layout,
        entries: &[wgpu::BindGroupEntry {
            binding: 0,
            resource: wgpu::BindingResource::Buffer(wgpu::BufferBinding {
                buffer: &uniform_buffer,
                offset: 0,
                size: Some(std::num::NonZeroU64::new(std::mem::size_of::<Uniforms>() as u64).unwrap()),
            }),
        }],
    });

    // 程序化几何
    let (cv, ci) = cube();
    let (pv, pi) = plane(6.0);
    let (sv, si) = sphere(0.8, 24, 16);
    let meshes = vec![
        Mesh::new(&device, &pv, &pi),
        Mesh::new(&device, &cv, &ci),
        Mesh::new(&device, &sv, &si),
    ];

    // 渲染目标（离屏）
    let color_texture = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("Color Target"),
        size: wgpu::Extent3d { width: WIDTH, height: HEIGHT, depth_or_array_layers: 1 },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
        format, usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::COPY_SRC,
        view_formats: &[],
    });
    let color_view = color_texture.create_view(&wgpu::TextureViewDescriptor::default());
    let depth_texture = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("Depth Target"),
        size: wgpu::Extent3d { width: WIDTH, height: HEIGHT, depth_or_array_layers: 1 },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Depth24Plus, usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
        view_formats: &[],
    });
    let depth_view = depth_texture.create_view(&wgpu::TextureViewDescriptor::default());

    // readback buffer
    let bytes_per_row = WIDTH * 4;
    let padded_row = (bytes_per_row + 255) & !255;
    let readback = device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("Readback"),
        size: (padded_row * HEIGHT) as u64,
        usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
        mapped_at_creation: false,
    });

    let aspect = WIDTH as f32 / HEIGHT as f32;
    let proj = Mat4::perspective(50.0_f32.to_radians(), aspect, 0.1, 100.0);
    let eye = Vec3::new(time.sin() * 9.0, 7.0, time.cos() * 9.0);
    let view_mat = Mat4::look_at(eye, Vec3::new(0.0, 0.3, 0.0), Vec3::new(0.0, 1.0, 0.0));
    let view_proj = proj.multiply(&view_mat);

    let rotations = [Mat4::identity(), Mat4::rotate_y(time * 0.8), Mat4::rotate_y(-time * 0.6)];
    let translations = [Vec3::new(0.0, -0.5, 0.0), Vec3::new(-1.6, 0.6, 0.0), Vec3::new(1.6, 0.8, 0.0)];
    let albedos = [[0.22, 0.32, 0.28, 0.0], [0.85, 0.55, 0.25, 0.0], [0.85, 0.85, 0.9, 1.0]];
    let roughnesses = [0.9, 0.35, 0.15];

    let mut encoder = device.create_command_encoder(&wgpu::CommandEncoderDescriptor { label: Some("Render Encoder") });
    {
        let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
            label: Some("PBR Pass"),
            color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                view: &color_view,
                depth_slice: None,
                resolve_target: None,
                ops: wgpu::Operations {
                    load: wgpu::LoadOp::Clear(wgpu::Color { r: 0.05, g: 0.08, b: 0.11, a: 1.0 }),
                    store: wgpu::StoreOp::Store,
                },
            })],
            depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                view: &depth_view,
                depth_ops: Some(wgpu::Operations { load: wgpu::LoadOp::Clear(1.0), store: wgpu::StoreOp::Store }),
                stencil_ops: None,
            }),
            timestamp_writes: None,
            occlusion_query_set: None,
            multiview_mask: None,
        });
        pass.set_pipeline(&pipeline);
        for (i, mesh) in meshes.iter().enumerate() {
            let mut model = rotations[i];
            let tr = translations[i];
            model.cols[3][0] = tr.x;
            model.cols[3][1] = tr.y;
            model.cols[3][2] = tr.z;
            let uniforms = Uniforms {
                view_proj: view_proj.cols,
                model: model.cols,
                normal_matrix: model.cols,
                camera_pos: [eye.x, eye.y, eye.z, 1.0],
                // L 是指向光源的方向（WGSL 里 L=normalize(light_dir)），所以 y 为正
                light_dir: [0.5, 0.8, 0.3, 0.0],
                light_color: [1.0, 0.92, 0.82, 4.5],
                albedo: albedos[i],
                params: [roughnesses[i], 1.0, 0.0, 0.0],
            };
            let offset = (i * UNIFORM_STRIDE) as u64;
            queue.write_buffer(&uniform_buffer, offset, bytemuck::bytes_of(&uniforms));
            pass.set_bind_group(0, &bind_group, &[offset as u32]);
            pass.set_vertex_buffer(0, mesh.vertex_buffer.slice(..));
            pass.set_index_buffer(mesh.index_buffer.slice(..), wgpu::IndexFormat::Uint16);
            pass.draw_indexed(0..mesh.index_count, 0, 0..1);
        }
    }
    encoder.copy_texture_to_buffer(
        wgpu::TexelCopyTextureInfo { texture: &color_texture, mip_level: 0, origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All },
        wgpu::TexelCopyBufferInfo { buffer: &readback, layout: wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(padded_row), rows_per_image: Some(HEIGHT) } },
        wgpu::Extent3d { width: WIDTH, height: HEIGHT, depth_or_array_layers: 1 },
    );
    queue.submit(std::iter::once(encoder.finish()));

    // 读回并保存 PNG（wgpu 30 用回调式 map_async）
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
    let time: f32 = args.get(2).and_then(|s| s.parse().ok()).unwrap_or(1.5);
    pollster::block_on(render_frame(path, time));
}
