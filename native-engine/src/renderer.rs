//! Renderer —— 可复用的多 pass 渲染核心。
//! 支持两种输出：离屏纹理（截图自测）与窗口 surface（交互）。
//! pass 链：ShadowDepths → Sky → BasePass(HDR) → Bloom → Tonemap。

use crate::geometry::{cube, plane, sphere, Vertex};
use crate::gltf;
use crate::math::{Mat4, Vec3};
use crate::scene::Scene;
use std::path::Path;
use wgpu::util::DeviceExt;

const PBR_SHADER: &str = include_str!("shaders/pbr.wgsl");
const SHADOW_SHADER: &str = include_str!("shaders/shadow.wgsl");
const SKY_SHADER: &str = include_str!("shaders/sky.wgsl");
const POST_SHADER: &str = include_str!("shaders/post.wgsl");
// Uniforms = 4 mat4 + 7 vec4 = 368 字节，动态 offset 需 256 对齐 → stride 512
pub const UNIFORM_STRIDE: usize = 512;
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
    params: [f32; 4],
    texel: [f32; 4],
}

struct Mesh {
    vertex_buffer: wgpu::Buffer,
    index_buffer: wgpu::Buffer,
    index_count: u32,
    pbr_bind_group: wgpu::BindGroup, // 每实体独立（含该实体的纹理）
    _textures: Vec<wgpu::Texture>,   // 保活：bind group 引用而这些纹理
    use_textures: bool,
    model_transform: Mat4,           // glTF 节点变换（程序化几何为单位矩阵）
}

/// 从图片文件加载为 wgpu 纹理（sRGB 色彩空间）
fn load_texture(device: &wgpu::Device, queue: &wgpu::Queue, path: &Path, label: &str) -> Result<wgpu::Texture, String> {
    let img = image::open(path)
        .map_err(|e| format!("加载纹理 {} 失败: {}", path.display(), e))?
        .to_rgba8();
    let w = img.width();
    let h = img.height();
    let texture = device.create_texture(&wgpu::TextureDescriptor {
        label: Some(label),
        size: wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Rgba8UnormSrgb,
        usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
        view_formats: &[],
    });
    let bytes_per_row = w * 4;
    queue.write_texture(
        wgpu::TexelCopyTextureInfo { texture: &texture, mip_level: 0, origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All },
        &img,
        wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(bytes_per_row), rows_per_image: Some(h) },
        wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
    );
    Ok(texture)
}

/// 1x1 白色 dummy 纹理（无纹理的实体用）
fn white_texture(device: &wgpu::Device, queue: &wgpu::Queue) -> wgpu::Texture {
    let t = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("White Dummy"),
        size: wgpu::Extent3d { width: 1, height: 1, depth_or_array_layers: 1 },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Rgba8Unorm,
        usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
        view_formats: &[],
    });
    queue.write_texture(
        wgpu::TexelCopyTextureInfo { texture: &t, mip_level: 0, origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All },
        &[255u8, 255, 255, 255],
        wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(4), rows_per_image: Some(1) },
        wgpu::Extent3d { width: 1, height: 1, depth_or_array_layers: 1 },
    );
    t
}

/// 相机交互状态
pub struct Camera {
    pub yaw: f32,
    pub pitch: f32,
    pub distance: f32,
    pub target: Vec3,
    pub fov: f32,
}

impl Camera {
    pub fn from_scene(scene: &Scene) -> Self {
        // 从 scene 的 camera_height 反推 pitch：height = distance * sin(pitch)
        let pitch = (scene.camera_height / scene.camera_distance).atan().clamp(0.05, 1.2);
        Self {
            yaw: 0.0,
            pitch,
            distance: scene.camera_distance,
            target: Vec3::new(0.0, scene.camera_target_y, 0.0),
            fov: scene.fov,
        }
    }
    pub fn reset(&mut self, scene: &Scene) {
        *self = Self::from_scene(scene);
    }
    fn eye(&self) -> Vec3 {
        // yaw/pitch 球坐标偏移 + target = 绝对相机位置
        let cp = self.pitch.cos();
        let offset = Vec3::new(
            self.yaw.sin() * cp * self.distance,
            self.pitch.sin() * self.distance,
            self.yaw.cos() * cp * self.distance,
        );
        self.target + offset
    }
    /// 输入系统用：相机当前绝对位置
    pub fn eye_for_input(&self) -> Vec3 {
        self.eye()
    }
    /// 拖拽旋转（dx/dy 为屏幕像素增量）
    pub fn rotate(&mut self, dx: f32, dy: f32) {
        self.yaw -= dx * 0.008;
        self.pitch = (self.pitch + dy * 0.008).clamp(-0.2, 1.4);
    }
    /// 滚轮缩放（scroll > 0 拉近）
    pub fn zoom(&mut self, scroll: f32) {
        self.distance = (self.distance * (-scroll * 0.1).exp()).clamp(3.0, 60.0);
    }
    /// 平移目标点（delta 为世界空间位移）
    pub fn translate(&mut self, delta: Vec3) {
        self.target = self.target + delta;
    }
    fn basis(&self) -> (Vec3, Vec3, Vec3, Vec3) {
        let eye = self.eye();
        let forward = (self.target - eye).normalize();
        let right = Vec3::new(0.0, 1.0, 0.0).cross(forward).normalize();
        let up = forward.cross(right).normalize();
        (eye, forward, right, up)
    }
}

/// 尺寸相关的渲染目标（resize 时重建）
struct Targets {
    width: u32,
    height: u32,
    hdr_view: wgpu::TextureView,
    bright_view: wgpu::TextureView,
    blur_view: wgpu::TextureView,
    depth_view: wgpu::TextureView,
    bright_bg: wgpu::BindGroup,
    blur_h_bg: wgpu::BindGroup,
    blur_v_bg: wgpu::BindGroup,
    composite_bg: wgpu::BindGroup,
}

pub struct Renderer {
    device: wgpu::Device,
    queue: wgpu::Queue,
    scene: Scene,
    camera: Camera,
    // 静态资源
    uniform_buffer: wgpu::Buffer,
    sky_buffer: wgpu::Buffer,
    post_buffer: wgpu::Buffer,
    shadow_view: wgpu::TextureView,
    linear_sampler: wgpu::Sampler,
    meshes: Vec<Mesh>,
    shadow_pipeline: wgpu::RenderPipeline,
    sky_pipeline: wgpu::RenderPipeline,
    pbr_pipeline: wgpu::RenderPipeline,
    bright_pipeline: wgpu::RenderPipeline,
    blur_h_pipeline: wgpu::RenderPipeline,
    blur_v_pipeline: wgpu::RenderPipeline,
    composite_pipeline: wgpu::RenderPipeline,
    post_bgl: wgpu::BindGroupLayout,
    shadow_bg: wgpu::BindGroup,
    sky_bg: wgpu::BindGroup,
    // 尺寸相关
    targets: Targets,
    hdr_format: wgpu::TextureFormat,
    ldr_format: wgpu::TextureFormat,
}

impl Renderer {
    pub async fn new(device: wgpu::Device, queue: wgpu::Queue, scene: Scene, width: u32, height: u32, final_format: wgpu::TextureFormat) -> Self {
        let hdr_format = wgpu::TextureFormat::Rgba16Float;
        let ldr_format = final_format; // 离屏=Rgba8Unorm, 窗口=surface 实际格式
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

        let camera = Camera::from_scene(&scene);
        let uniform_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("Uniform Buffer"),
            size: (UNIFORM_STRIDE * 16) as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });

        // ---------- Bind group layouts ----------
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
                // glTF 纹理：baseColor / metallicRoughness / normal + filtering sampler
                wgpu::BindGroupLayoutEntry {
                    binding: 3,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 4,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 5,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 6,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering),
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

        // ---------- Pipelines ----------
        let vertex_layout = wgpu::VertexBufferLayout {
            array_stride: std::mem::size_of::<Vertex>() as u64,
            step_mode: wgpu::VertexStepMode::Vertex,
            attributes: &[
                wgpu::VertexAttribute { offset: 0, shader_location: 0, format: wgpu::VertexFormat::Float32x3 },
                wgpu::VertexAttribute { offset: 12, shader_location: 1, format: wgpu::VertexFormat::Float32x3 },
                wgpu::VertexAttribute { offset: 24, shader_location: 2, format: wgpu::VertexFormat::Float32x2 },
            ],
        };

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

        let post_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("Post Layout"), bind_group_layouts: &[Some(&post_bgl)], immediate_size: 0,
        });
        let make_post = |label: &str, entry: &str, format| {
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
        let bright_pipeline = make_post("Bright Pass", "fs_bright", hdr_format);
        let blur_h_pipeline = make_post("Blur H Pass", "fs_blur_h", hdr_format);
        let blur_v_pipeline = make_post("Blur V Pass", "fs_blur_v", hdr_format);
        let composite_pipeline = make_post("Composite Pass", "fs_composite", ldr_format);

        // ---------- 静态资源 ----------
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
        let linear_sampler = device.create_sampler(&wgpu::SamplerDescriptor {
            label: Some("Post Sampler"),
            address_mode_u: wgpu::AddressMode::ClampToEdge,
            address_mode_v: wgpu::AddressMode::ClampToEdge,
            address_mode_w: wgpu::AddressMode::ClampToEdge,
            mag_filter: wgpu::FilterMode::Linear,
            min_filter: wgpu::FilterMode::Linear,
            ..Default::default()
        });

        // 纹理采样器（glTF 纹理用）+ 1x1 白色 dummy（无纹理实体用）
        let tex_sampler = device.create_sampler(&wgpu::SamplerDescriptor {
            label: Some("Texture Sampler"),
            address_mode_u: wgpu::AddressMode::Repeat,
            address_mode_v: wgpu::AddressMode::Repeat,
            address_mode_w: wgpu::AddressMode::Repeat,
            mag_filter: wgpu::FilterMode::Linear,
            min_filter: wgpu::FilterMode::Linear,
            mipmap_filter: wgpu::MipmapFilterMode::Linear,
            ..Default::default()
        });
        let dummy_tex = white_texture(&device, &queue);
        let dummy_view = dummy_tex.create_view(&wgpu::TextureViewDescriptor::default());

        let cube_data = cube();
        let sphere_data = sphere(1.0, 32, 24);
        let meshes: Vec<Mesh> = scene.entities.iter().map(|e| {
            // 1. 几何：glTF 模型 or 程序化
            let (v, idx, model_transform, use_tex, mut textures, mat) = if let Some(model_path) = &e.model {
                match gltf::load_model(Path::new(model_path)) {
                    Ok(m) => {
                        println!("加载 glTF 模型 {}: {} 顶点 / {} 三角形", m.name, m.vertices.len(), m.indices.len()/3);
                        (m.vertices, m.indices, m.transform, true, Vec::<wgpu::Texture>::new(), Some(m.material))
                    }
                    Err(err) => {
                        eprintln!("glTF 加载失败 {}: {}（退回立方体）", model_path, err);
                        (cube_data.0.clone(), cube_data.1.clone(), Mat4::identity(), false, Vec::new(), None)
                    }
                }
            } else {
                let (vv, ii) = match e.shape.as_str() {
                    "plane" => plane(e.size),
                    "sphere" => sphere_data.clone(),
                    _ => cube_data.clone(),
                };
                (vv, ii, Mat4::identity(), false, Vec::new(), None)
            };

            // 2. 纹理视图（glTF 实体加载真实纹理，否则 dummy）
            let (base_view, mr_view, nrm_view) = if use_tex {
                let mat = mat.as_ref().unwrap();
                let model_dir = Path::new(e.model.as_ref().unwrap()).parent().unwrap_or(Path::new("."));
                let mut load = |name: &Option<String>, label: &str| -> wgpu::TextureView {
                    if let Some(fname) = name {
                        match load_texture(&device, &queue, &model_dir.join(fname), label) {
                            Ok(t) => { let view = t.create_view(&wgpu::TextureViewDescriptor::default()); textures.push(t); view }
                            Err(err) => { eprintln!("纹理加载失败 {}: {}", fname, err); dummy_view.clone() }
                        }
                    } else { dummy_view.clone() }
                };
                let b = load(&mat.base_color_texture, "BaseColor");
                let mr = load(&mat.metallic_roughness_texture, "MetalRough");
                let n = load(&mat.normal_texture, "Normal");
                (b, mr, n)
            } else {
                (dummy_view.clone(), dummy_view.clone(), dummy_view.clone())
            };

            // 3. 每实体 PBR bind group（uniform 动态 offset 在绘制时传）
            let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some("PBR BG"), layout: &pbr_bgl,
                entries: &[
                    wgpu::BindGroupEntry {
                        binding: 0,
                        resource: wgpu::BindingResource::Buffer(wgpu::BufferBinding {
                            buffer: &uniform_buffer, offset: 0,
                            size: Some(std::num::NonZeroU64::new(std::mem::size_of::<Uniforms>() as u64).unwrap()),
                        }),
                    },
                    wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::TextureView(&shadow_view) },
                    wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::Sampler(&shadow_sampler) },
                    wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::TextureView(&base_view) },
                    wgpu::BindGroupEntry { binding: 4, resource: wgpu::BindingResource::TextureView(&mr_view) },
                    wgpu::BindGroupEntry { binding: 5, resource: wgpu::BindingResource::TextureView(&nrm_view) },
                    wgpu::BindGroupEntry { binding: 6, resource: wgpu::BindingResource::Sampler(&tex_sampler) },
                ],
            });

            Mesh {
                vertex_buffer: device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("Vertex Buffer"), contents: bytemuck::cast_slice(&v), usage: wgpu::BufferUsages::VERTEX,
                }),
                index_buffer: device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("Index Buffer"), contents: bytemuck::cast_slice(&idx), usage: wgpu::BufferUsages::INDEX,
                }),
                index_count: idx.len() as u32,
                pbr_bind_group: bg,
                _textures: textures,
                use_textures: use_tex,
                model_transform,
            }
        }).collect();

        // sky / post uniform buffer（每帧更新相机，先创建占位）
        let sky_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("Sky Uniform"), size: std::mem::size_of::<SkyUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST, mapped_at_creation: false,
        });
        let post_uniforms = PostUniforms {
            params: [scene.bloom_threshold, scene.bloom_intensity, scene.exposure, 0.0],
            texel: [1.0 / width as f32, 1.0 / height as f32, 0.0, 0.0],
        };
        let post_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("Post Uniform"), contents: bytemuck::bytes_of(&post_uniforms),
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
        });

        let make_base_bg = |layout: &wgpu::BindGroupLayout| {
            device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some("Base BG"), layout,
                entries: &[wgpu::BindGroupEntry {
                    binding: 0,
                    resource: wgpu::BindingResource::Buffer(wgpu::BufferBinding {
                        buffer: &uniform_buffer, offset: 0,
                        size: Some(std::num::NonZeroU64::new(std::mem::size_of::<Uniforms>() as u64).unwrap()),
                    }),
                }],
            })
        };
        let shadow_bg = make_base_bg(&shadow_bgl);
        let sky_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("Sky BG"), layout: &sky_bgl,
            entries: &[wgpu::BindGroupEntry { binding: 0, resource: sky_buffer.as_entire_binding() }],
        });

        let targets = Self::create_targets(
            &device, width, height, hdr_format,
            &post_bgl, &post_buffer, &linear_sampler,
        );

        let mut r = Self {
            device, queue, scene, camera,
            uniform_buffer, sky_buffer, post_buffer,
            shadow_view, linear_sampler,
            meshes,
            shadow_pipeline, sky_pipeline, pbr_pipeline,
            bright_pipeline, blur_h_pipeline, blur_v_pipeline, composite_pipeline,
            post_bgl,
            shadow_bg, sky_bg,
            targets, hdr_format, ldr_format,
        };
        r.update_uniforms(0.0);
        r
    }

    fn create_targets(
        device: &wgpu::Device, width: u32, height: u32,
        hdr_format: wgpu::TextureFormat,
        post_bgl: &wgpu::BindGroupLayout, post_buffer: &wgpu::Buffer, linear_sampler: &wgpu::Sampler,
    ) -> Targets {
        let ct = |label: &str, w: u32, h: u32, fmt: wgpu::TextureFormat, copy_src: bool| {
            let mut usage = wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::TEXTURE_BINDING;
            if copy_src { usage |= wgpu::TextureUsages::COPY_SRC; }
            device.create_texture(&wgpu::TextureDescriptor {
                label: Some(label),
                size: wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
                mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
                format: fmt, usage, view_formats: &[],
            })
        };
        let hdr = ct("HDR Scene", width, height, hdr_format, true);
        let bright = ct("Bright", width, height, hdr_format, false);
        let blur = ct("Blur Temp", width, height, hdr_format, false);
        let depth = device.create_texture(&wgpu::TextureDescriptor {
            label: Some("Depth Target"),
            size: wgpu::Extent3d { width, height, depth_or_array_layers: 1 },
            mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::Depth24Plus, usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
            view_formats: &[],
        });
        let hdr_view = hdr.create_view(&wgpu::TextureViewDescriptor::default());
        let bright_view = bright.create_view(&wgpu::TextureViewDescriptor::default());
        let blur_view = blur.create_view(&wgpu::TextureViewDescriptor::default());
        let depth_view = depth.create_view(&wgpu::TextureViewDescriptor::default());

        let make_bg = |label: &str, src: &wgpu::TextureView, bloom: &wgpu::TextureView| {
            device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some(label), layout: post_bgl,
                entries: &[
                    wgpu::BindGroupEntry { binding: 0, resource: post_buffer.as_entire_binding() },
                    wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::Sampler(linear_sampler) },
                    wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(src) },
                    wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::TextureView(bloom) },
                ],
            })
        };
        let bright_bg = make_bg("Bright BG", &hdr_view, &hdr_view);
        let blur_h_bg = make_bg("BlurH BG", &bright_view, &bright_view);
        let blur_v_bg = make_bg("BlurV BG", &blur_view, &blur_view);
        let composite_bg = make_bg("Composite BG", &hdr_view, &bright_view);

        Targets {
            width, height, hdr_view, bright_view, blur_view, depth_view,
            bright_bg, blur_h_bg, blur_v_bg, composite_bg,
        }
    }

    pub fn resize(&mut self, width: u32, height: u32) {
        if width == 0 || height == 0 || (width == self.targets.width && height == self.targets.height) {
            return;
        }
        // 更新 post uniform 的 texel
        let mut pu = PostUniforms {
            params: [self.scene.bloom_threshold, self.scene.bloom_intensity, self.scene.exposure, 0.0],
            texel: [1.0 / width as f32, 1.0 / height as f32, 0.0, 0.0],
        };
        let _ = &mut pu;
        self.queue.write_buffer(&self.post_buffer, 0, bytemuck::bytes_of(&pu));
        self.targets = Self::create_targets(
            &self.device, width, height, self.hdr_format,
            &self.post_bgl, &self.post_buffer, &self.linear_sampler,
        );
        self.update_uniforms(0.0);
    }

    pub fn camera_mut(&mut self) -> &mut Camera { &mut self.camera }

    /// 更新所有 uniform（相机变化时每帧调用）
    fn update_uniforms(&mut self, time: f32) {
        let (eye, forward, right, up) = self.camera.basis();
        let aspect = self.targets.width as f32 / self.targets.height as f32;
        let proj = Mat4::perspective(self.camera.fov.to_radians(), aspect, 0.1, 100.0);
        let view_mat = Mat4::look_at(eye, self.camera.target, Vec3::new(0.0, 1.0, 0.0));
        let view_proj = proj.multiply(&view_mat);

        let light_dir = Vec3::new(self.scene.light_dir[0], self.scene.light_dir[1], self.scene.light_dir[2]).normalize();
        let light_pos = light_dir * 18.0;
        let light_view = Mat4::look_at(light_pos, Vec3::new(0.0, 0.0, 0.0), Vec3::new(0.0, 1.0, 0.0));
        let light_proj = Mat4::orthographic(-12.0, 12.0, -12.0, 12.0, 0.1, 60.0);
        let light_view_proj = light_proj.multiply(&light_view);

        let model_transforms: Vec<Mat4> = self.meshes.iter().map(|m| m.model_transform).collect();
        let use_textures: Vec<bool> = self.meshes.iter().map(|m| m.use_textures).collect();
        for (i, e) in self.scene.entities.iter().enumerate() {
            let spin = e.spin * time;
            let (c, s) = (spin.cos(), spin.sin());
            let sx = e.scale[0]; let sy = e.scale[1]; let sz = e.scale[2];
            let radius_scale = if e.shape == "sphere" && e.model.is_none() { e.radius } else { 1.0 };
            let mut model = Mat4::identity();
            model.cols[0] = [c * sx * radius_scale, 0.0, -s * sx * radius_scale, 0.0];
            model.cols[1] = [0.0, sy * radius_scale, 0.0, 0.0];
            model.cols[2] = [s * sz * radius_scale, 0.0, c * sz * radius_scale, 0.0];
            model.cols[3] = [e.position[0], e.position[1], e.position[2], 1.0];
            // 叠 glTF 节点变换（Y-up→引擎坐标等）
            model = model.multiply(&model_transforms[i]);
            // 场景侧欧拉角补偿（如把 Z-up 模型转正）
            if e.rotation[0] != 0.0 || e.rotation[1] != 0.0 || e.rotation[2] != 0.0 {
                let rx = Mat4::rotate_x(e.rotation[0].to_radians());
                let ry = Mat4::rotate_y(e.rotation[1].to_radians());
                model = model.multiply(&ry.multiply(&rx));
            }
            let u = Uniforms {
                view_proj: view_proj.cols,
                model: model.cols,
                normal_matrix: model.cols,
                camera_pos: [eye.x, eye.y, eye.z, 1.0],
                light_dir: [light_dir.x, light_dir.y, light_dir.z, 0.0],
                light_color: [self.scene.light_color[0], self.scene.light_color[1], self.scene.light_color[2], self.scene.light_intensity],
                albedo: [e.color[0], e.color[1], e.color[2], e.metallic],
                params: [e.roughness, 1.0, e.emissive, if use_textures[i] { 1.0 } else { 0.0 }],
                light_view_proj: light_view_proj.cols,
                fog_params: [self.scene.fog_color[0], self.scene.fog_color[1], self.scene.fog_color[2], self.scene.fog_density],
                sun_params: [light_dir.x, light_dir.y, light_dir.z, self.scene.sun_disc],
            };
            self.queue.write_buffer(&self.uniform_buffer, ((i * 2) * UNIFORM_STRIDE) as u64, bytemuck::bytes_of(&u));
            let mut shadow_u = u;
            shadow_u.view_proj = light_view_proj.cols;
            self.queue.write_buffer(&self.uniform_buffer, ((i * 2 + 1) * UNIFORM_STRIDE) as u64, bytemuck::bytes_of(&shadow_u));
        }

        let sky = SkyUniforms {
            cam_right: [right.x, right.y, right.z, (self.camera.fov.to_radians() * 0.5).tan()],
            cam_up: [up.x, up.y, up.z, aspect],
            cam_forward: [forward.x, forward.y, forward.z, 0.0],
            camera_pos: [eye.x, eye.y, eye.z, 1.0],
            sun_dir: [light_dir.x, light_dir.y, light_dir.z, self.scene.sun_disc],
            params: [self.scene.exposure, 0.0, 0.0, 0.0],
        };
        self.queue.write_buffer(&self.sky_buffer, 0, bytemuck::bytes_of(&sky));
    }

    /// 渲染所有 pass。final_view 是最终 LDR 输出目标（surface texture 或离屏纹理）。
    pub fn render(&mut self, final_view: &wgpu::TextureView, time: f32) {
        // 场景可选自动环绕（orbit_speed > 0 时生效；用户拖拽仍可叠加）
        if self.scene.orbit_speed != 0.0 {
            self.camera.yaw += self.scene.orbit_speed * 0.016;
        }
        self.update_uniforms(time);
        let mut encoder = self.device.create_command_encoder(&wgpu::CommandEncoderDescriptor { label: Some("Render Encoder") });

        // Pass 1: ShadowDepths
        {
            let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("Shadow Pass"),
                color_attachments: &[],
                depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                    view: &self.shadow_view,
                    depth_ops: Some(wgpu::Operations { load: wgpu::LoadOp::Clear(1.0), store: wgpu::StoreOp::Store }),
                    stencil_ops: None,
                }),
                timestamp_writes: None, occlusion_query_set: None, multiview_mask: None,
            });
            pass.set_pipeline(&self.shadow_pipeline);
            for (i, mesh) in self.meshes.iter().enumerate() {
                let offset = ((i * 2 + 1) * UNIFORM_STRIDE) as u32;
                pass.set_bind_group(0, &self.shadow_bg, &[offset]);
                pass.set_vertex_buffer(0, mesh.vertex_buffer.slice(..));
                pass.set_index_buffer(mesh.index_buffer.slice(..), wgpu::IndexFormat::Uint16);
                pass.draw_indexed(0..mesh.index_count, 0, 0..1);
            }
        }

        // Pass 2+3: Sky + BasePass → HDR
        {
            let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("Base Pass"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: &self.targets.hdr_view, depth_slice: None, resolve_target: None,
                    ops: wgpu::Operations { load: wgpu::LoadOp::Clear(wgpu::Color::BLACK), store: wgpu::StoreOp::Store },
                })],
                depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                    view: &self.targets.depth_view,
                    depth_ops: Some(wgpu::Operations { load: wgpu::LoadOp::Clear(1.0), store: wgpu::StoreOp::Store }),
                    stencil_ops: None,
                }),
                timestamp_writes: None, occlusion_query_set: None, multiview_mask: None,
            });
            pass.set_pipeline(&self.sky_pipeline);
            pass.set_bind_group(0, &self.sky_bg, &[]);
            pass.draw(0..3, 0..1);
            pass.set_pipeline(&self.pbr_pipeline);
            for i in 0..self.meshes.len() {
                let offset = ((i * 2) * UNIFORM_STRIDE) as u32;
                pass.set_bind_group(0, &self.meshes[i].pbr_bind_group, &[offset]);
                pass.set_vertex_buffer(0, self.meshes[i].vertex_buffer.slice(..));
                pass.set_index_buffer(self.meshes[i].index_buffer.slice(..), wgpu::IndexFormat::Uint16);
                pass.draw_indexed(0..self.meshes[i].index_count, 0, 0..1);
            }
        }

        // Pass 4a: Bright
        self.fullscreen_pass(&mut encoder, "Bright Pass", &self.bright_pipeline, &self.targets.bright_bg, &self.targets.bright_view);
        // Pass 4b: Blur H
        self.fullscreen_pass(&mut encoder, "Blur H Pass", &self.blur_h_pipeline, &self.targets.blur_h_bg, &self.targets.blur_view);
        // Pass 4c: Blur V
        self.fullscreen_pass(&mut encoder, "Blur V Pass", &self.blur_v_pipeline, &self.targets.blur_v_bg, &self.targets.bright_view);
        // Pass 5: Composite → final_view
        self.fullscreen_pass(&mut encoder, "Composite Pass", &self.composite_pipeline, &self.targets.composite_bg, final_view);

        self.queue.submit(std::iter::once(encoder.finish()));
    }

    fn fullscreen_pass(&self, encoder: &mut wgpu::CommandEncoder, label: &str, pipeline: &wgpu::RenderPipeline, bg: &wgpu::BindGroup, view: &wgpu::TextureView) {
        let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
            label: Some(label),
            color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                view, depth_slice: None, resolve_target: None,
                ops: wgpu::Operations { load: wgpu::LoadOp::Clear(wgpu::Color::BLACK), store: wgpu::StoreOp::Store },
            })],
            depth_stencil_attachment: None,
            timestamp_writes: None, occlusion_query_set: None, multiview_mask: None,
        });
        pass.set_pipeline(pipeline);
        pass.set_bind_group(0, bg, &[]);
        pass.draw(0..3, 0..1);
    }

    /// 离屏渲染到 PNG（截图自测用）
    pub async fn render_to_png(&mut self, path: &str, time: f32) {
        let w = self.targets.width;
        let h = self.targets.height;
        let bytes_per_row = w * 4;
        let padded_row = (bytes_per_row + 255) & !255;
        let readback = self.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("Readback"),
            size: (padded_row * h) as u64,
            usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
            mapped_at_creation: false,
        });

        // 渲染：composite 输出到 HDR texture（离屏时也用 LDR view 更合适，但 final 目标是 ldr_format）
        // 需要一个 LDR 离屏目标。临时创建一个。
        let final_tex = self.device.create_texture(&wgpu::TextureDescriptor {
            label: Some("Offscreen LDR"),
            size: wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
            mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
            format: self.ldr_format,
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::COPY_SRC,
            view_formats: &[],
        });
        let final_view = final_tex.create_view(&wgpu::TextureViewDescriptor::default());
        self.render(&final_view, time);

        // copy 到 readback（单独 encoder，因为 render 已 submit）
        let mut encoder = self.device.create_command_encoder(&wgpu::CommandEncoderDescriptor { label: Some("Readback Encoder") });
        encoder.copy_texture_to_buffer(
            wgpu::TexelCopyTextureInfo { texture: &final_tex, mip_level: 0, origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All },
            wgpu::TexelCopyBufferInfo { buffer: &readback, layout: wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(padded_row), rows_per_image: Some(h) } },
            wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
        );
        self.queue.submit(std::iter::once(encoder.finish()));

        let slice = readback.slice(..);
        let (tx, rx) = std::sync::mpsc::channel();
        slice.map_async(wgpu::MapMode::Read, move |result| { tx.send(result).ok(); });
        self.device.poll(wgpu::PollType::Wait { submission_index: None, timeout: None }).expect("poll 失败");
        rx.recv().expect("map 回调未触发").expect("map 失败");
        let mapped = slice.get_mapped_range().expect("get_mapped_range 失败");
        let mut img = image::RgbaImage::new(w, h);
        for y in 0..h {
            let start = (y * padded_row) as usize;
            let src = &mapped[start..start + bytes_per_row as usize];
            for x in 0..w {
                let p = (x * 4) as usize;
                img.put_pixel(x, y, image::Rgba([src[p], src[p + 1], src[p + 2], src[p + 3]]));
            }
        }
        // 像素统计：给 AI 可判定的「构图级」诊断。
        // 三档信息：全局曝光 / 3×3 区域亮度（判断主体位置）/ 色调与主色（判断氛围是否跑偏）。
        let mut sum_luma = 0.0f64;
        let mut non_dark = 0u32;
        let mut color_bins = std::collections::HashSet::new();
        let mut grid_sum = [0.0f64; 9];
        let mut grid_count = [0u32; 9];
        let mut tone = [0u32; 3]; // shadow / mid / highlight
        let mut hue_bins = [0u32; 64]; // 每通道 4 档 → 4^3=64 桶，统计主色占比
        let total = (w * h) as u32;
        for y in 0..h {
            let start = (y * padded_row) as usize;
            let src = &mapped[start..start + bytes_per_row as usize];
            let gy = ((y * 3 / h) as usize).min(2);
            for x in 0..w {
                let p = (x * 4) as usize;
                let (r, g, b) = (src[p] as f64, src[p + 1] as f64, src[p + 2] as f64);
                let luma = 0.2126 * r + 0.7152 * g + 0.0722 * b;
                sum_luma += luma;
                if luma > 20.0 { non_dark += 1; }
                let bin = ((r / 32.0) as u16) * 64 + ((g / 32.0) as u16) * 8 + ((b / 32.0) as u16);
                color_bins.insert(bin);
                let gx = ((x * 3 / w) as usize).min(2);
                let gi = gy * 3 + gx;
                grid_sum[gi] += luma;
                grid_count[gi] += 1;
                if luma < 64.0 { tone[0] += 1; }
                else if luma < 192.0 { tone[1] += 1; }
                else { tone[2] += 1; }
                let hb = ((r / 64.0) as usize).min(3) * 16
                       + ((g / 64.0) as usize).min(3) * 4
                       + ((b / 64.0) as usize).min(3);
                hue_bins[hb] += 1;
            }
        }
        drop(mapped);
        readback.unmap();
        img.save(path).expect("保存 PNG 失败");
        let avg_luma = sum_luma / total as f64;
        let grid: Vec<f64> = (0..9).map(|i| {
            if grid_count[i] > 0 { grid_sum[i] / grid_count[i] as f64 } else { 0.0 }
        }).collect();
        let grid_js = grid.iter().map(|v| format!("{:.1}", v)).collect::<Vec<_>>().join(",");
        let tone_js = tone.iter().map(|&c| format!("{:.4}", c as f64 / total as f64)).collect::<Vec<_>>().join(",");
        // 主色 top-4：返回桶中心色与占比，AI 能判断「夜景天空还是白天色」这类风格问题
        let mut top: Vec<(usize, u32)> = hue_bins.iter().copied().enumerate().collect();
        top.sort_by(|a, b| b.1.cmp(&a.1));
        let dominant_js = top.into_iter().take(4).filter(|(_, c)| *c > 0).map(|(idx, c)| {
            let r = (idx / 16) * 64 + 32;
            let g = ((idx % 16) / 4) * 64 + 32;
            let b = (idx % 4) * 64 + 32;
            format!("{{\"rgb\":[{},{},{}],\"ratio\":{:.4}}}", r, g, b, c as f64 / total as f64)
        }).collect::<Vec<_>>().join(",");
        println!("渲染完成: {}", path);
        println!("STATS_JSON:{{\"avg_luma\":{:.2},\"non_dark_ratio\":{:.4},\"color_bins\":{},\"width\":{},\"height\":{},\"grid_luma\":[{}],\"tone\":[{}],\"dominant\":[{}]}}",
                 avg_luma, non_dark as f64 / total as f64, color_bins.len(), w, h, grid_js, tone_js, dominant_js);
    }

    /// 呈现 surface 帧（wgpu 30: queue.present 接管所有权）
    pub fn present(&self, tex: wgpu::SurfaceTexture) {
        self.queue.present(tex);
    }

    pub fn scene_name(&self) -> &str { &self.scene.name }
    pub fn entity_count(&self) -> usize { self.scene.entities.len() }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn test_camera() -> Camera {
        Camera {
            yaw: 0.0, pitch: 0.35, distance: 14.0,
            target: Vec3::new(0.0, 2.0, 0.0), fov: 50.0,
        }
    }

    #[test]
    fn drag_rotates_camera_and_clamps_pitch() {
        let mut c = test_camera();
        c.rotate(100.0, 0.0);
        assert!((c.yaw - (-0.8)).abs() < 1e-5, "yaw 应随拖拽变化");
        c.rotate(0.0, 10000.0);
        assert!(c.pitch <= 1.4, "pitch 应被 clamp 到 1.4");
        c.rotate(0.0, -10000.0);
        assert!(c.pitch >= -0.2, "pitch 应被 clamp 到 -0.2");
    }

    #[test]
    fn wheel_zooms_and_clamps_distance() {
        let mut c = test_camera();
        c.zoom(1.0); // 向上滚 → 拉近
        assert!(c.distance < 14.0, "放大应减小距离");
        c.zoom(-100.0); // 向下滚很多 → 推远
        assert!(c.distance <= 60.0, "距离应被 clamp 到 60");
        c.zoom(100.0); // 向上滚很多 → 拉近
        assert!(c.distance >= 3.0, "距离应被 clamp 到 3");
    }

    #[test]
    fn translate_moves_target() {
        let mut c = test_camera();
        c.translate(Vec3::new(1.0, 2.0, 3.0));
        assert!((c.target.x - 1.0).abs() < 1e-5);
        assert!((c.target.y - 4.0).abs() < 1e-5); // 原 y=2 + 2
        assert!((c.target.z - 3.0).abs() < 1e-5);
    }

    #[test]
    fn reset_restores_scene_defaults() {
        let scene = crate::scene::Scene {
            name: "test".into(),
            camera_distance: 20.0, camera_height: 8.0, camera_target_y: 3.0,
            fov: 60.0, orbit_speed: 0.0,
            light_dir: [0.5, 0.85, 0.3], light_color: [1.0; 3], light_intensity: 4.0,
            sun_disc: 1.0, fog_color: [0.7; 3], fog_density: 0.02,
            bloom_threshold: 0.7, bloom_intensity: 1.0, exposure: 1.0,
            entities: vec![],
        };
        let mut c = test_camera();
        c.rotate(100.0, 100.0);
        c.zoom(5.0);
        c.reset(&scene);
        assert!((c.distance - 20.0).abs() < 1e-5, "reset 应恢复场景距离");
        assert!((c.yaw - 0.0).abs() < 1e-5, "reset 应恢复 yaw");
        let expected_pitch = (8.0_f32 / 20.0).atan();
        assert!((c.pitch - expected_pitch).abs() < 1e-5, "reset 应恢复由 height 推导的 pitch");
    }
}
