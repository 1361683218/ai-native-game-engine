//! Renderer —— 可复用的多 pass 渲染核心。
//! 支持两种输出：离屏纹理（截图自测）与窗口 surface（交互）。
//! pass 链：ShadowDepths → Sky → BasePass(HDR) → Bloom → Tonemap。

use crate::geometry::{cone, cube, cylinder, plane, sphere, torus, Vertex};
use crate::gltf;
use crate::math::{Mat4, Vec3};
use crate::particles::{simulate, ParticleGpu, MAX_PARTICLES};
use crate::scene::Scene;
use std::path::Path;
use wgpu::util::DeviceExt;

const GBUFFER_SHADER: &str = include_str!("shaders/gbuffer.wgsl");
const LIGHTING_SHADER: &str = include_str!("shaders/lighting.wgsl");
const SSAO_SHADER: &str = include_str!("shaders/ssao.wgsl");
const TAA_SHADER: &str = include_str!("shaders/taa.wgsl");
const EXPOSURE_SHADER: &str = include_str!("shaders/exposure.wgsl");
const SSR_SHADER: &str = include_str!("shaders/ssr.wgsl");
const GLASS_SHADER: &str = include_str!("shaders/glass.wgsl");
const SSGI_SHADER: &str = include_str!("shaders/ssgi.wgsl");
const FOG_SHADER: &str = include_str!("shaders/volumetric_fog.wgsl");
const DOF_SHADER: &str = include_str!("shaders/dof.wgsl");
const SHADOW_SHADER: &str = include_str!("shaders/shadow.wgsl");
const PARTICLE_SHADER: &str = include_str!("shaders/particles.wgsl");
const MOTION_BLUR_SHADER: &str = include_str!("shaders/motion_blur.wgsl");
const POST_SHADER: &str = include_str!("shaders/post.wgsl");

/// 延迟光照 pass 的 uniform（每帧一次，与物体数无关）
#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct LightUniforms {
    inv_view_proj: [[f32; 4]; 4],
    light_view_proj: [[f32; 4]; 4],
    camera_pos: [f32; 4],
    light_dir: [f32; 4],
    light_color: [f32; 4],
    fog_params: [f32; 4],
    sun_params: [f32; 4],
    post_params: [f32; 4], // x=exposure, y=ambient强度, z=金属反射强度, w=点光源数
    point_lights: [[f32; 4]; 4], // xyz=位置, w=半径
    point_colors: [[f32; 4]; 4],  // rgb=颜色, a=强度
    sky_horizon: [f32; 4],
    sky_zenith: [f32; 4],
    ambient_sky: [f32; 4],
    ambient_ground: [f32; 4],
    env_params: [f32; 4], // x=HDRI 强度, y=启用标志
    sky_params: [f32; 4],  // x=程序化天空启用, y=time_of_day, z=云量, w=云速
    sky_params2: [f32; 4], // x=星光强度, y=浑浊度, z=time, w=太阳高度 sin
    sky_sun: [f32; 4],     // xyz=指向太阳（夜晚方向光切到月亮，二者不同）
}

/// Particle pass uniform —— billboard 展开基 + 全局强度
#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct ParticleUniforms {
    view_proj: [[f32; 4]; 4],
    camera_right: [f32; 4],
    camera_up: [f32; 4],
    params: [f32; 4], // x=time, y=全局强度
}

/// SSAO pass uniform
#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct AOUniforms {
    inv_view_proj: [[f32; 4]; 4],
    view_proj: [[f32; 4]; 4],
    camera_pos: [f32; 4],
    params: [f32; 4],  // x=world_radius, y=fov_scale, z=fade_mul, w=fade_add
    texel: [f32; 4],
}

/// TAA pass uniform
#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct TAAUniforms {
    inv_view_proj: [[f32; 4]; 4],
    prev_view_proj: [[f32; 4]; 4],
    texel: [f32; 4],
    params: [f32; 4], // x=当前帧权重, y=历史有效(0/1)
}

// Uniforms = 4 mat4 + 7 vec4 = 368 字节，动态 offset 需 256 对齐 → stride 512
pub const UNIFORM_STRIDE: usize = 512;
// 一个 glTF 模型可含上百 primitive（Sponza 103），每个 primitive 占 2 个 slot（实体+阴影）
const MAX_DRAWS: usize = 256;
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

/// SSGI pass uniform —— 屏幕空间全局光照
#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct SSGIUniforms {
    inv_view_proj: [[f32; 4]; 4],
    view_proj: [[f32; 4]; 4],
    camera_pos: [f32; 4],  // xyz=相机, w=intensity
    params: [f32; 4],      // x=max_distance, y=step, z=thickness, w=frame_seed
    texel: [f32; 4],       // xy=1/wh, z=blur_step, w=unused
    ambient: [f32; 4],     // rgb=环境反弹色, w=ambient 强度
    sun: [f32; 4],         // xyz=光方向, w=天空亮度
}

/// Glass pass uniform —— 屏幕空间折射玻璃
#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct GlassUniforms {
    inv_view_proj: [[f32; 4]; 4],
    view_proj: [[f32; 4]; 4],
    camera_pos: [f32; 4],  // xyz=相机世界位置, w=启用标志
    params: [f32; 4],      // x=ior, y=dispersion, z=blur_px, w=thickness
    texel: [f32; 4],
}

/// Motion blur pass uniform —— 稳定矩阵重建屏幕空间速度
#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct MotionBlurUniforms {
    inv_view_proj: [[f32; 4]; 4],
    prev_view_proj: [[f32; 4]; 4],
    params: [f32; 4], // x=intensity, y=samples, z=enabled
    texel: [f32; 4],  // xy=1/wh, z=near, w=far
}

/// DOF pass uniform
#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct DOFUniforms {
    inv_view_proj: [[f32; 4]; 4],
    params: [f32; 4], // x=focus, y=aperture, z=max_coc, w=enabled
    texel: [f32; 4],  // xy=1/wh, z=near, w=far
}

/// Volumetric fog pass uniform
#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct FogUniforms {
    inv_view_proj: [[f32; 4]; 4],
    light_view_proj: [[f32; 4]; 4],
    camera_pos: [f32; 4],  // xyz=相机, w=fog_start
    fog_color: [f32; 4],   // rgb=雾色, a=density
    params: [f32; 4],      // x=height_falloff, y=scatter_g, z=inscatter, w=max_distance
    sun: [f32; 4],         // xyz=sun dir, w=intensity
    texel: [f32; 4],       // xy=1/wh, z=steps, w=shadow_bias
}

/// SSR pass uniform
#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct SSRUniforms {
    inv_view_proj: [[f32; 4]; 4],
    view_proj: [[f32; 4]; 4],
    camera_pos: [f32; 4],  // xyz=相机位置, w=最大反射距离
    params: [f32; 4],      // x=intensity, y=max_rough, z=step, w=thickness
    texel: [f32; 4],
}

/// Eye Adaptation pass uniform
#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct ExposureUniforms {
    params: [f32; 4],  // x=manual_exposure, y=min_lum, z=max_lum, w=auto_enabled
    speeds: [f32; 4],  // x=speed_up, y=speed_down, z=dt, w=bias
    texel: [f32; 4],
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
    pbr_bind_group: wgpu::BindGroup, // 每 primitive 独立（含该 primitive 的材质纹理）
    _textures: Vec<wgpu::Texture>,   // 保活：bind group 引用而这些纹理
    use_textures: bool,
    model_transform: Mat4,           // glTF 节点层级变换（程序化几何为单位矩阵）
    entity_index: usize,             // 属于哪个场景实体（位置/缩放/自旋/颜色从它取）
    base_color_factor: [f32; 4],     // glTF pbrMetallicRoughness 因子
    metallic_factor: f32,
    roughness_factor: f32,
    // 骨骼动画：模型数据缓存（每帧 CPU 蒙皮后写回 vertex_buffer）
    anim: Option<AnimState>,
}

struct AnimState {
    model: crate::gltf::Model,
    sub_index: usize,
    anim_index: usize,
    duration: f32,
    speed: f32,
    last_time: f32,
}

/// 从内存字节加载为 wgpu 纹理（GLB 内嵌贴图走这里，不落地临时文件）
fn load_texture_bytes(device: &wgpu::Device, queue: &wgpu::Queue, bytes: &[u8], label: &str) -> Result<wgpu::Texture, String> {
    let img = image::load_from_memory(bytes)
        .map_err(|e| format!("解码内嵌纹理 {} 失败: {}", label, e))?
        .to_rgba8();
    let (w, h) = (img.width(), img.height());
    let texture = device.create_texture(&wgpu::TextureDescriptor {
        label: Some(label),
        size: wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Rgba8UnormSrgb,
        usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
        view_formats: &[],
    });
    queue.write_texture(
        wgpu::TexelCopyTextureInfo { texture: &texture, mip_level: 0, origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All },
        &img,
        wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(w * 4), rows_per_image: Some(h) },
        wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
    );
    Ok(texture)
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
            yaw: scene.camera_yaw.to_radians(),
            pitch,
            distance: scene.camera_distance,
            target: Vec3::new(0.0, scene.camera_target_y, 0.0),
            fov: scene.fov,
        }
    }
    /// 场景带 camera.path 时按 time 求值运镜；否则退回静态相机。
    pub fn from_scene_at(scene: &Scene, time: f32) -> Self {
        if let Some((yaw, distance, height, target_y, fov)) = scene.sample_camera_path(time) {
            let pitch = (height / distance.max(0.01)).atan().clamp(0.05, 1.2);
            Self {
                yaw: yaw.to_radians(), pitch, distance,
                target: Vec3::new(0.0, target_y, 0.0), fov,
            }
        } else {
            Self::from_scene(scene)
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
    // GBuffer MRT（延迟渲染：A=法线 B=材质参数 C=BaseColor）
    gbuffer_a_view: wgpu::TextureView,
    gbuffer_b_view: wgpu::TextureView,
    gbuffer_c_view: wgpu::TextureView,
    ao_view: wgpu::TextureView,
    ssr_view: wgpu::TextureView,          // SSR 合成 HDR（供 SSGI 读）
    ssgi_raw_view: wgpu::TextureView,     // SSGI raw 间接光
    ssgi_denoise_view: wgpu::TextureView, // SSGI À-Trous 降噪后
    ssgi_view: wgpu::TextureView,         // SSGI 合成 HDR（供 Glass 读）
    glass_view: wgpu::TextureView,        // Glass 折射合成 HDR（供 Fog 读）
    fog_view: wgpu::TextureView,          // 体积雾合成 HDR
    motion_blur_view: wgpu::TextureView,  // 运动模糊合成 HDR（DOF 输入）
    dof_view: wgpu::TextureView,          // 景深合成 HDR（TAA 输入）
    taa_view: wgpu::TextureView,          // TAA 输出（供 bloom 读）
    taa_texture: wgpu::Texture,
    history_textures: [wgpu::Texture; 2],
    taa_bg: [wgpu::BindGroup; 2],         // 两个 ping-pong bind group
    ssr_bg: wgpu::BindGroup,
    ssgi_raw_bg: wgpu::BindGroup,
    ssgi_atrous_bg: wgpu::BindGroup,
    ssgi_composite_bg: wgpu::BindGroup,
    glass_bg: wgpu::BindGroup,
    fog_bg: wgpu::BindGroup,
    motion_blur_bg: wgpu::BindGroup,
    dof_bg: wgpu::BindGroup,
    lum_view: wgpu::TextureView,          // 1x1 平均亮度
    exposure_views: [wgpu::TextureView; 2], // 1x1 曝光 ping-pong
    exposure_textures: [wgpu::Texture; 2],
    exposure_current_texture: wgpu::Texture,
    exposure_bg_lum: wgpu::BindGroup,     // 亮度 pass：src=taa_view
    exposure_bg_adapt: [wgpu::BindGroup; 2], // 自适应 pass：src=lum, prev=exposure[1-i]
    ssao_bg: wgpu::BindGroup,
    lighting_bg: wgpu::BindGroup,
    bright_bg: wgpu::BindGroup,
    blur_h_bg: wgpu::BindGroup,
    blur_v_bg: wgpu::BindGroup,
    composite_bg: wgpu::BindGroup,
}

impl Targets {
    fn taa_texture(&self) -> &wgpu::Texture { &self.taa_texture }
    fn history_texture(&self, slot: usize) -> &wgpu::Texture { &self.history_textures[slot] }
    fn exposure_views_texture(&self, slot: usize) -> &wgpu::Texture { &self.exposure_textures[slot] }
}

pub struct Renderer {
    device: wgpu::Device,
    queue: wgpu::Queue,
    scene: Scene,
    camera: Camera,
    // 静态资源
    uniform_buffer: wgpu::Buffer,
    light_buffer: wgpu::Buffer,
    ao_buffer: wgpu::Buffer,
    taa_buffer: wgpu::Buffer,
    exposure_buffer: wgpu::Buffer,
    ssr_buffer: wgpu::Buffer,
    ssgi_buffer: wgpu::Buffer,
    glass_buffer: wgpu::Buffer,
    fog_buffer: wgpu::Buffer,
    motion_blur_buffer: wgpu::Buffer,
    dof_buffer: wgpu::Buffer,
    post_buffer: wgpu::Buffer,
    particle_buffer: wgpu::Buffer,       // storage：CPU 每帧写入的粒子实例
    particle_uniform_buffer: wgpu::Buffer,
    particle_bg: wgpu::BindGroup,
    particle_pipeline: wgpu::RenderPipeline,
    particle_count: u32,
    shadow_view: wgpu::TextureView,
    shadow_sampler: wgpu::Sampler,
    // HDRI 环境贴图（equirectangular LDR）：天空 + 金属反射的真实内容来源
    _env_texture: wgpu::Texture,
    env_view: wgpu::TextureView,
    env_strength: f32,
    use_env: bool,
    linear_sampler: wgpu::Sampler,
    meshes: Vec<Mesh>,
    shadow_pipeline: wgpu::RenderPipeline,
    gbuffer_pipeline: wgpu::RenderPipeline,
    ssao_pipeline: wgpu::RenderPipeline,
    taa_pipeline: wgpu::RenderPipeline,
    ssr_pipeline: wgpu::RenderPipeline,
    ssgi_raw_pipeline: wgpu::RenderPipeline,
    ssgi_atrous_pipeline: wgpu::RenderPipeline,
    ssgi_composite_pipeline: wgpu::RenderPipeline,
    glass_pipeline: wgpu::RenderPipeline,
    fog_pipeline: wgpu::RenderPipeline,
    motion_blur_pipeline: wgpu::RenderPipeline,
    dof_pipeline: wgpu::RenderPipeline,
    exposure_lum_pipeline: wgpu::RenderPipeline,
    exposure_adapt_pipeline: wgpu::RenderPipeline,
    lighting_pipeline: wgpu::RenderPipeline,
    bright_pipeline: wgpu::RenderPipeline,
    blur_h_pipeline: wgpu::RenderPipeline,
    blur_v_pipeline: wgpu::RenderPipeline,
    composite_pipeline: wgpu::RenderPipeline,
    ssao_bgl: wgpu::BindGroupLayout,
    taa_bgl: wgpu::BindGroupLayout,
    exposure_bgl: wgpu::BindGroupLayout,
    ssr_bgl: wgpu::BindGroupLayout,
    ssgi_bgl: wgpu::BindGroupLayout,
    glass_bgl: wgpu::BindGroupLayout,
    fog_bgl: wgpu::BindGroupLayout,
    motion_blur_bgl: wgpu::BindGroupLayout,
    dof_bgl: wgpu::BindGroupLayout,
    lighting_bgl: wgpu::BindGroupLayout,
    post_bgl: wgpu::BindGroupLayout,
    shadow_bg: wgpu::BindGroup,
    // 尺寸相关
    targets: Targets,
    frame_index: u32,
    prev_view_proj: Option<Mat4>,
    taa_enabled: bool,
    exposure_dt: f32,  // 帧时间（自适应速度用）；窗口=真实间隔，离屏=固定值
    hdr_format: wgpu::TextureFormat,
    ldr_format: wgpu::TextureFormat,
}

/// 实体世界矩阵 = T * nodeTransform * R * S。
/// 关键：缩放必须在旋转**之前**作用于顶点（矩阵里 S 右乘）。旧版写成 T*S*R，
/// 非均匀缩放的斜梁会先被旋转再按世界轴拉伸，结果被拉成竖直尖刺。
pub(crate) fn entity_model_matrix(e: &crate::scene::Entity, node: &Mat4, time: f32) -> Mat4 {
    let mut m = Mat4::identity();
    m.cols[3] = [e.position[0], e.position[1], e.position[2], 1.0];
    m = m.multiply(node);

    let mut rot = Mat4::identity();
    let spin = e.spin * time;
    if spin != 0.0 {
        rot = rot.multiply(&Mat4::rotate_y(spin));
    }
    if e.rotation[0] != 0.0 || e.rotation[1] != 0.0 || e.rotation[2] != 0.0 {
        let rx = Mat4::rotate_x(e.rotation[0].to_radians());
        let ry = Mat4::rotate_y(e.rotation[1].to_radians());
        rot = rot.multiply(&ry.multiply(&rx));
    }
    m = m.multiply(&rot);

    let radius_scale = if e.shape == "sphere" && e.model.is_none() { e.radius } else { 1.0 };
    let mut scale = Mat4::identity();
    scale.cols[0] = [e.scale[0] * radius_scale, 0.0, 0.0, 0.0];
    scale.cols[1] = [0.0, e.scale[1] * radius_scale, 0.0, 0.0];
    scale.cols[2] = [0.0, 0.0, e.scale[2] * radius_scale, 0.0];
    m.multiply(&scale)
}

/// Halton 低差异序列（UE HaltonUtilities.h 的简化版，base 2/3）
fn halton(index: u32, base: u32) -> f32 {
    let mut f = 1.0f32;
    let mut r = 0.0f32;
    let mut i = index;
    while i > 0 {
        f /= base as f32;
        r += f * (i % base) as f32;
        i /= base;
    }
    r
}

impl Renderer {
    pub async fn new(device: wgpu::Device, queue: wgpu::Queue, scene: Scene, width: u32, height: u32, final_format: wgpu::TextureFormat) -> Self {
        let hdr_format = wgpu::TextureFormat::Rgba16Float;
        let ldr_format = final_format;
        let taa_enabled = scene.taa_enabled; // 离屏=Rgba8Unorm, 窗口=surface 实际格式
        let gbuffer_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("GBuffer Shader"), source: wgpu::ShaderSource::Wgsl(GBUFFER_SHADER.into()),
        });
        let lighting_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("Lighting Shader"), source: wgpu::ShaderSource::Wgsl(LIGHTING_SHADER.into()),
        });
        let ssao_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("SSAO Shader"), source: wgpu::ShaderSource::Wgsl(SSAO_SHADER.into()),
        });
        let taa_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("TAA Shader"), source: wgpu::ShaderSource::Wgsl(TAA_SHADER.into()),
        });
        let exposure_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("Exposure Shader"), source: wgpu::ShaderSource::Wgsl(EXPOSURE_SHADER.into()),
        });
        let ssr_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("SSR Shader"), source: wgpu::ShaderSource::Wgsl(SSR_SHADER.into()),
        });
        let glass_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("Glass Shader"), source: wgpu::ShaderSource::Wgsl(GLASS_SHADER.into()),
        });
        let ssgi_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("SSGI Shader"), source: wgpu::ShaderSource::Wgsl(SSGI_SHADER.into()),
        });
        let fog_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("Fog Shader"), source: wgpu::ShaderSource::Wgsl(FOG_SHADER.into()),
        });
        let dof_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("DOF Shader"), source: wgpu::ShaderSource::Wgsl(DOF_SHADER.into()),
        });
        let shadow_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("Shadow Shader"), source: wgpu::ShaderSource::Wgsl(SHADOW_SHADER.into()),
        });
        let post_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("Post Shader"), source: wgpu::ShaderSource::Wgsl(POST_SHADER.into()),
        });
        let particle_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("Particle Shader"), source: wgpu::ShaderSource::Wgsl(PARTICLE_SHADER.into()),
        });
        let motion_blur_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("Motion Blur Shader"), source: wgpu::ShaderSource::Wgsl(MOTION_BLUR_SHADER.into()),
        });

        let camera = Camera::from_scene(&scene);
        let uniform_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("Uniform Buffer"),
            size: (UNIFORM_STRIDE * MAX_DRAWS * 2) as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let light_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("Light Uniform Buffer"),
            size: std::mem::size_of::<LightUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let ao_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("AO Uniform Buffer"),
            size: std::mem::size_of::<AOUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let taa_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("TAA Uniform Buffer"),
            size: std::mem::size_of::<TAAUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let exposure_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("Exposure Uniform Buffer"),
            size: std::mem::size_of::<ExposureUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let ssr_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("SSR Uniform Buffer"),
            size: std::mem::size_of::<SSRUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let ssgi_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("SSGI Uniform Buffer"),
            size: std::mem::size_of::<SSGIUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let glass_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("Glass Uniform Buffer"),
            size: std::mem::size_of::<GlassUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let fog_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("Fog Uniform Buffer"),
            size: std::mem::size_of::<FogUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let dof_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("DOF Uniform Buffer"),
            size: std::mem::size_of::<DOFUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let particle_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("Particle Instance Buffer"),
            size: (MAX_PARTICLES * std::mem::size_of::<ParticleGpu>()) as u64,
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let particle_uniform_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("Particle Uniform Buffer"),
            size: std::mem::size_of::<ParticleUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let motion_blur_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("Motion Blur Uniform Buffer"),
            size: std::mem::size_of::<MotionBlurUniforms>() as u64,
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
                // binding 4: 1x1 曝光纹理（textureLoad，非过滤）
                wgpu::BindGroupLayoutEntry {
                    binding: 4,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2,
                        multisampled: false,
                    },
                    count: None,
                },
            ],
        });

        // Particle BGL：uniform + 只读 storage（粒子实例数组）
        let particle_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("Particle BGL"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::VERTEX | wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false, min_binding_size: None,
                    },
                    count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1,
                    visibility: wgpu::ShaderStages::VERTEX,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Storage { read_only: true },
                        has_dynamic_offset: false, min_binding_size: None,
                    },
                    count: None,
                },
            ],
        });

        // TAA BGL：uniform + 当前帧色 + 历史色 + 深度 + sampler
        let taa_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("TAA BGL"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false, min_binding_size: None,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 3, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Depth,
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 4, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering), count: None,
                },
            ],
        });

        // Exposure BGL：uniform + sampler + scene/lum 纹理(filterable) + prev 曝光(non-filter)
        let exposure_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("Exposure BGL"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false, min_binding_size: None,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering), count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 3, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
            ],
        });

        // SSR BGL：uniform + 场景色 + GBufferA(法线) + GBufferB(材质) + 深度 + sampler
        let ssr_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("SSR BGL"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false, min_binding_size: None,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 3, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 4, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Depth,
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 5, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering), count: None,
                },
            ],
        });

        // Glass BGL：uniform + SSR 后场景色 + GBufferA 法线 + GBufferC(BaseColor/mask) + 深度 + sampler
        let glass_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("Glass BGL"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false, min_binding_size: None,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 3, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 4, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Depth,
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 5, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering), count: None,
                },
            ],
        });

        // SSGI BGL：uniform + 源纹理 + 间接光纹理 + 法线 + albedo + 深度 + sampler
        let ssgi_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("SSGI BGL"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false, min_binding_size: None,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 3, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 4, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 5, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Depth,
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 6, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering), count: None,
                },
            ],
        });

        // DOF BGL：uniform + 场景色 + 深度 + sampler
        let dof_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("DOF BGL"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false, min_binding_size: None,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Depth,
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 3, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering), count: None,
                },
            ],
        });

        // Motion Blur BGL：uniform + 场景色(filterable) + 深度 + 过滤 sampler
        let motion_blur_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("Motion Blur BGL"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false, min_binding_size: None,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Depth,
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 3, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering), count: None,
                },
            ],
        });

        // Fog BGL：uniform + 场景色 + 深度 + 阴影图 + sampler
        let fog_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("Fog BGL"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false, min_binding_size: None,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Depth,
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 3, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Depth,
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 4, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Comparison), count: None,
                },
            ],
        });

        // SSAO BGL：uniform + GBufferA(法线) + 场景深度
        let ssao_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("SSAO BGL"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false, min_binding_size: None,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 1, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Depth,
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
            ],
        });

        // Lighting BGL：3 张 GBuffer + 场景深度 + 阴影图 + 2 个 sampler + AO + uniform
        let lighting_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("Lighting BGL"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false, min_binding_size: None,
                    }, count: None,
                },
                // binding 1/2/3: GBuffer A/B/C（float 可过滤）
                wgpu::BindGroupLayoutEntry {
                    binding: 1, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 3, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                // binding 4: 场景深度（depth, non-filtering）
                wgpu::BindGroupLayoutEntry {
                    binding: 4, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Depth,
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                // binding 5: 阴影深度
                wgpu::BindGroupLayoutEntry {
                    binding: 5, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Depth,
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                // binding 6: 阴影比较 sampler
                wgpu::BindGroupLayoutEntry {
                    binding: 6, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Comparison), count: None,
                },
                // binding 7: 线性 sampler
                wgpu::BindGroupLayoutEntry {
                    binding: 7, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering), count: None,
                },
                // binding 8: SSAO 纹理（单通道 AO）
                wgpu::BindGroupLayoutEntry {
                    binding: 8, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                // binding 9: HDRI 环境贴图（equirectangular，可过滤）
                wgpu::BindGroupLayoutEntry {
                    binding: 9, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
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

        let gbuffer_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("GBuffer Layout"), bind_group_layouts: &[Some(&pbr_bgl)], immediate_size: 0,
        });
        // GBuffer pass：3 张 MRT 并存材质数据（Rgba16Float）
        let gbuffer_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("GBuffer Pipeline"),
            layout: Some(&gbuffer_pipeline_layout),
            vertex: wgpu::VertexState {
                module: &gbuffer_module, entry_point: Some("vs_main"),
                buffers: &[Some(vertex_layout)], compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &gbuffer_module, entry_point: Some("fs_main"),
                targets: &[0, 1, 2].map(|_| Some(wgpu::ColorTargetState {
                    format: hdr_format, blend: None, write_mask: wgpu::ColorWrites::ALL,
                })),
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

        // Particle pass：billboard 加法混合写进 HDR 场景色。
        // 读深度但不写深度——粒子被几何体遮挡，同时不干扰后续 pass 的深度重建。
        let particle_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("Particle Layout"), bind_group_layouts: &[Some(&particle_bgl)], immediate_size: 0,
        });
        let particle_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("Particle Pipeline"),
            layout: Some(&particle_pipeline_layout),
            vertex: wgpu::VertexState {
                module: &particle_module, entry_point: Some("vs_main"),
                buffers: &[], compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &particle_module, entry_point: Some("fs_main"),
                targets: &[Some(wgpu::ColorTargetState {
                    format: hdr_format,
                    blend: Some(wgpu::BlendState {
                        color: wgpu::BlendComponent {
                            src_factor: wgpu::BlendFactor::One,
                            dst_factor: wgpu::BlendFactor::One,
                            operation: wgpu::BlendOperation::Add,
                        },
                        alpha: wgpu::BlendComponent {
                            src_factor: wgpu::BlendFactor::One,
                            dst_factor: wgpu::BlendFactor::One,
                            operation: wgpu::BlendOperation::Add,
                        },
                    }),
                    write_mask: wgpu::ColorWrites::ALL,
                })],
                compilation_options: Default::default(),
            }),
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList,
                cull_mode: None, ..Default::default()
            },
            depth_stencil: Some(wgpu::DepthStencilState {
                format: wgpu::TextureFormat::Depth24Plus,
                depth_write_enabled: Some(false),
                depth_compare: Some(wgpu::CompareFunction::Less),
                stencil: Default::default(), bias: Default::default(),
            }),
            multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
            multiview_mask: None, cache: None,
        });

        let taa_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("TAA Layout"), bind_group_layouts: &[Some(&taa_bgl)], immediate_size: 0,
        });
        // TAA pass：时序累积，输出线性 HDR
        let taa_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("TAA Pipeline"),
            layout: Some(&taa_pipeline_layout),
            vertex: wgpu::VertexState {
                module: &taa_module, entry_point: Some("vs_fullscreen"),
                buffers: &[], compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &taa_module, entry_point: Some("fs_taa"),
                targets: &[Some(wgpu::ColorTargetState {
                    format: hdr_format, blend: None, write_mask: wgpu::ColorWrites::ALL,
                })],
                compilation_options: Default::default(),
            }),
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList, cull_mode: None, ..Default::default()
            },
            depth_stencil: None,
            multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
            multiview_mask: None, cache: None,
        });

        // Motion Blur pass：深度重投影速度 + gather 采样（关闭时 passthrough）
        let motion_blur_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("Motion Blur Layout"), bind_group_layouts: &[Some(&motion_blur_bgl)], immediate_size: 0,
        });
        let motion_blur_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("Motion Blur Pipeline"),
            layout: Some(&motion_blur_pipeline_layout),
            vertex: wgpu::VertexState {
                module: &motion_blur_module, entry_point: Some("vs_fullscreen"),
                buffers: &[], compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &motion_blur_module, entry_point: Some("fs_motion_blur"),
                targets: &[Some(wgpu::ColorTargetState {
                    format: hdr_format, blend: None, write_mask: wgpu::ColorWrites::ALL,
                })],
                compilation_options: Default::default(),
            }),
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList, cull_mode: None, ..Default::default()
            },
            depth_stencil: None,
            multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
            multiview_mask: None, cache: None,
        });

        // DOF pass：带符号 CoC + 16 点 bokeh 采样（关闭时 passthrough）
        let dof_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("DOF Layout"), bind_group_layouts: &[Some(&dof_bgl)], immediate_size: 0,
        });
        let dof_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("DOF Pipeline"),
            layout: Some(&dof_pipeline_layout),
            vertex: wgpu::VertexState {
                module: &dof_module, entry_point: Some("vs_fullscreen"),
                buffers: &[], compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &dof_module, entry_point: Some("fs_dof"),
                targets: &[Some(wgpu::ColorTargetState {
                    format: hdr_format, blend: None, write_mask: wgpu::ColorWrites::ALL,
                })],
                compilation_options: Default::default(),
            }),
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList, cull_mode: None, ..Default::default()
            },
            depth_stencil: None,
            multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
            multiview_mask: None, cache: None,
        });

        // Volumetric fog pass：全屏 ray marching，输出 scene×transmittance + inscatter
        let fog_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("Fog Layout"), bind_group_layouts: &[Some(&fog_bgl)], immediate_size: 0,
        });
        let fog_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("Fog Pipeline"),
            layout: Some(&fog_pipeline_layout),
            vertex: wgpu::VertexState {
                module: &fog_module, entry_point: Some("vs_fullscreen"),
                buffers: &[], compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &fog_module, entry_point: Some("fs_volumetric_fog"),
                targets: &[Some(wgpu::ColorTargetState {
                    format: hdr_format, blend: None, write_mask: wgpu::ColorWrites::ALL,
                })],
                compilation_options: Default::default(),
            }),
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList, cull_mode: None, ..Default::default()
            },
            depth_stencil: None,
            multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
            multiview_mask: None, cache: None,
        });

        // SSR pass：全屏输出 scene + reflection 合成 HDR
        let ssr_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("SSR Layout"), bind_group_layouts: &[Some(&ssr_bgl)], immediate_size: 0,
        });
        let ssr_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("SSR Pipeline"),
            layout: Some(&ssr_pipeline_layout),
            vertex: wgpu::VertexState {
                module: &ssr_module, entry_point: Some("vs_fullscreen"),
                buffers: &[], compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &ssr_module, entry_point: Some("fs_ssr"),
                targets: &[Some(wgpu::ColorTargetState {
                    format: hdr_format, blend: None, write_mask: wgpu::ColorWrites::ALL,
                })],
                compilation_options: Default::default(),
            }),
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList, cull_mode: None, ..Default::default()
            },
            depth_stencil: None,
            multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
            multiview_mask: None, cache: None,
        });

        // Glass pass：全屏输出 scene + 折射玻璃合成 HDR
        let glass_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("Glass Layout"), bind_group_layouts: &[Some(&glass_bgl)], immediate_size: 0,
        });
        let glass_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("Glass Pipeline"),
            layout: Some(&glass_pipeline_layout),
            vertex: wgpu::VertexState {
                module: &glass_module, entry_point: Some("vs_fullscreen"),
                buffers: &[], compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &glass_module, entry_point: Some("fs_glass"),
                targets: &[Some(wgpu::ColorTargetState {
                    format: hdr_format, blend: None, write_mask: wgpu::ColorWrites::ALL,
                })],
                compilation_options: Default::default(),
            }),
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList, cull_mode: None, ..Default::default()
            },
            depth_stencil: None,
            multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
            multiview_mask: None, cache: None,
        });

        // SSGI pass：三个全屏 pipeline（raw / atrous / composite）共享一个 layout
        let ssgi_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("SSGI Layout"), bind_group_layouts: &[Some(&ssgi_bgl)], immediate_size: 0,
        });
        let make_ssgi_pipeline = |entry: &'static str, label: &'static str| {
            device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
                label: Some(label),
                layout: Some(&ssgi_pipeline_layout),
                vertex: wgpu::VertexState {
                    module: &ssgi_module, entry_point: Some("vs_fullscreen"),
                    buffers: &[], compilation_options: Default::default(),
                },
                fragment: Some(wgpu::FragmentState {
                    module: &ssgi_module, entry_point: Some(entry),
                    targets: &[Some(wgpu::ColorTargetState {
                        format: hdr_format, blend: None, write_mask: wgpu::ColorWrites::ALL,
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
        let ssgi_raw_pipeline = make_ssgi_pipeline("fs_ssgi_raw", "SSGI Raw Pipeline");
        let ssgi_atrous_pipeline = make_ssgi_pipeline("fs_ssgi_atrous", "SSGI Atrous Pipeline");
        let ssgi_composite_pipeline = make_ssgi_pipeline("fs_ssgi_composite", "SSGI Composite Pipeline");

        // Eye Adaptation：两个全屏 pass，都输出到 1x1 Rgba16Float
        let exposure_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("Exposure Layout"), bind_group_layouts: &[Some(&exposure_bgl)], immediate_size: 0,
        });
        let make_exposure_pipeline = |label: &str, entry: &str| {
            device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
                label: Some(label),
                layout: Some(&exposure_pipeline_layout),
                vertex: wgpu::VertexState {
                    module: &exposure_module, entry_point: Some("vs_fullscreen"),
                    buffers: &[], compilation_options: Default::default(),
                },
                fragment: Some(wgpu::FragmentState {
                    module: &exposure_module, entry_point: Some(entry),
                    targets: &[Some(wgpu::ColorTargetState {
                        format: hdr_format, blend: None, write_mask: wgpu::ColorWrites::ALL,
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
        let exposure_lum_pipeline = make_exposure_pipeline("Luminance Pass", "fs_luminance");
        let exposure_adapt_pipeline = make_exposure_pipeline("Exposure Adapt Pass", "fs_adapt");

        let ssao_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("SSAO Layout"), bind_group_layouts: &[Some(&ssao_bgl)], immediate_size: 0,
        });
        // SSAO pass：全屏输出单通道 AO（R16Float）
        let ssao_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("SSAO Pipeline"),
            layout: Some(&ssao_pipeline_layout),
            vertex: wgpu::VertexState {
                module: &ssao_module, entry_point: Some("vs_fullscreen"),
                buffers: &[], compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &ssao_module, entry_point: Some("fs_ssao"),
                targets: &[Some(wgpu::ColorTargetState {
                    format: wgpu::TextureFormat::R16Float, blend: None, write_mask: wgpu::ColorWrites::ALL,
                })],
                compilation_options: Default::default(),
            }),
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList, cull_mode: None, ..Default::default()
            },
            depth_stencil: None,
            multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
            multiview_mask: None, cache: None,
        });

        let lighting_pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("Lighting Layout"), bind_group_layouts: &[Some(&lighting_bgl)], immediate_size: 0,
        });
        // Lighting pass：全屏延迟光照，输出线性 HDR
        let lighting_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("Lighting Pipeline"),
            layout: Some(&lighting_pipeline_layout),
            vertex: wgpu::VertexState {
                module: &lighting_module, entry_point: Some("vs_fullscreen"),
                buffers: &[], compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &lighting_module, entry_point: Some("fs_lighting"),
                targets: &[Some(wgpu::ColorTargetState {
                    format: hdr_format, blend: None, write_mask: wgpu::ColorWrites::ALL,
                })],
                compilation_options: Default::default(),
            }),
            primitive: wgpu::PrimitiveState {
                topology: wgpu::PrimitiveTopology::TriangleList, cull_mode: None, ..Default::default()
            },
            depth_stencil: None,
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
        let cylinder_data = cylinder(1.0, 2.0, 32);
        let cone_data = cone(1.0, 2.0, 32);
        let torus_data = torus(1.0, 0.3, 40, 12);
        // 一个场景实体可能展开为多个 GPU mesh（glTF 多 primitive / 节点层级）。
        // 每个 mesh 独占 uniform slot，绘制时按 mesh 索引取 slot。
        let meshes: Vec<Mesh> = scene.entities.iter().enumerate().flat_map(|(entity_index, e)| {
            // 每个 part = (顶点, 索引, 节点变换, glTF 材质因子, 动画状态)
            let parts: Vec<(Vec<Vertex>, Vec<u32>, Mat4, [f32; 4], f32, f32, Option<gltf::ModelMaterial>, Option<AnimState>)> =
                if let Some(model_path) = &e.model {
                    match gltf::load_model(Path::new(model_path)) {
                        Ok(m) => {
                            let total: usize = m.submeshes.iter().map(|s| s.indices.len() / 3).sum();
                            let verts: usize = m.submeshes.iter().map(|s| s.vertices.len()).sum();
                            println!("加载 glTF 模型 {}: {} submesh / {} 顶点 / {} 三角形{}",
                                m.name, m.submeshes.len(), verts, total,
                                if m.is_skinned { " [骨骼动画]" } else { "" });
                            let skinned = m.is_skinned;
                            let animations = m.animations.clone();
                            let model_for_anim = m.clone(); // into_iter 会消耗 m，动画需保留完整模型
                            m.submeshes.into_iter().enumerate()
                                .filter(|(pi, _)| e.primitive.map(|p| p == *pi).unwrap_or(true))
                                .map(|(sub_index, sm)| {
                                    let mat = sm.material;
                                    // 模块化资产：忽略 glTF 展示布局的平移/旋转，按场景位置重新摆位
                                    let transform = if e.ignore_node_transform {
                                        Mat4::identity()
                                    } else { sm.transform };
                                    // 场景可指定 animation（名字或序号），默认取第一个
                                    let anim_index = e.animation.as_ref()
                                        .and_then(|name| animations.iter().position(|a| &a.name == name))
                                        .unwrap_or(0);
                                    let anim = if skinned && !animations.is_empty() {
                                        Some(AnimState {
                                            model: model_for_anim.clone(), sub_index, anim_index,
                                            duration: animations[anim_index].duration,
                                            speed: e.animation_speed, last_time: -1.0,
                                        })
                                    } else { None };
                                    (sm.vertices, sm.indices, transform,
                                     mat.base_color_factor, mat.metallic_factor, mat.roughness_factor,
                                     Some(mat), anim)
                                }).collect()
                        }
                        Err(err) => {
                            eprintln!("glTF 加载失败 {}: {}（退回立方体）", model_path, err);
                            vec![(cube_data.0.clone(),
                                  cube_data.1.iter().map(|&x| x as u32).collect(),
                                  Mat4::identity(), [1.0; 4], 0.0, 0.5, None, None)]
                        }
                    }
                } else {
                    let (vv, ii) = match e.shape.as_str() {
                        "plane" => plane(e.size),
                        "sphere" => sphere_data.clone(),
                        "cylinder" => if e.radius == 1.0 && e.height == 2.0 {
                            cylinder_data.clone()
                        } else { cylinder(e.radius, e.height, 32) },
                        "cone" => if e.radius == 1.0 && e.height == 2.0 {
                            cone_data.clone()
                        } else { cone(e.radius, e.height, 32) },
                        "torus" => torus_data.clone(),
                        _ => cube_data.clone(),
                    };
                    vec![(vv, ii.into_iter().map(|x| x as u32).collect(),
                          Mat4::identity(), [1.0; 4], e.metallic, e.roughness, None, None)]
                };

            parts.into_iter().filter_map(|(v, idx, model_transform, bcf, mf, rf, mat, anim)| {
                if idx.is_empty() { return None; }
                let model_dir = e.model.as_ref()
                    .map(|p| Path::new(p).parent().unwrap_or(Path::new(".")).to_path_buf());
                let mut textures: Vec<wgpu::Texture> = Vec::new();
                let (base_view, mr_view, nrm_view) = if let (Some(m), Some(dir)) = (&mat, &model_dir) {
                    // 内嵌字节（GLB）优先；uri（.gltf 外部贴图）兜底
                    let mut load = |name: &Option<String>, bytes: &Option<Vec<u8>>, label: &str| -> wgpu::TextureView {
                        let result = if let Some(data) = bytes {
                            load_texture_bytes(&device, &queue, data, label)
                        } else if let Some(fname) = name {
                            load_texture(&device, &queue, &dir.join(fname), label)
                        } else { return dummy_view.clone() };
                        match result {
                            Ok(t) => { let view = t.create_view(&wgpu::TextureViewDescriptor::default()); textures.push(t); view }
                            Err(err) => { eprintln!("纹理加载失败 {}: {}", label, err); dummy_view.clone() }
                        }
                    };
                    (load(&m.base_color_texture, &m.base_color_bytes, "BaseColor"),
                     load(&m.metallic_roughness_texture, &m.metallic_roughness_bytes, "MetalRough"),
                     load(&m.normal_texture, &m.normal_bytes, "Normal"))
                } else if let Some(tex_path) = &e.texture {
                    // 程序化几何外部贴图（如城堡地面铺石砖），路径相对项目根
                    match load_texture(&device, &queue, Path::new(tex_path), "EntityTexture") {
                        Ok(t) => {
                            let view = t.create_view(&wgpu::TextureViewDescriptor::default());
                            textures.push(t);
                            (view, dummy_view.clone(), dummy_view.clone())
                        }
                        Err(err) => {
                            eprintln!("实体纹理加载失败 {}: {}", tex_path, err);
                            (dummy_view.clone(), dummy_view.clone(), dummy_view.clone())
                        }
                    }
                } else { (dummy_view.clone(), dummy_view.clone(), dummy_view.clone()) };
                let use_tex = e.texture.is_some()
                    || mat.as_ref().map(|m| m.base_color_texture.is_some()
                        || m.base_color_bytes.is_some()).unwrap_or(false);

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
                Some(Mesh {
                    vertex_buffer: device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some("Vertex Buffer"), contents: bytemuck::cast_slice(&v),
                        usage: wgpu::BufferUsages::VERTEX | wgpu::BufferUsages::COPY_DST,
                    }),
                    index_buffer: device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some("Index Buffer"), contents: bytemuck::cast_slice(&idx), usage: wgpu::BufferUsages::INDEX,
                    }),
                    index_count: idx.len() as u32,
                    pbr_bind_group: bg, _textures: textures, use_textures: use_tex,
                    model_transform, entity_index, base_color_factor: bcf,
                    metallic_factor: mf, roughness_factor: rf, anim,
                })
            }).collect::<Vec<_>>()
        }).collect();

        // sky / post uniform buffer（每帧更新相机，先创建占位）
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

        // HDRI 环境贴图：场景可指定 path，默认内置 CC0 天空。加载失败退回纯色天空。
        // HDRI 仅当场景显式声明 env_map 时启用，避免改变存量场景的默认外观
        let env_intensity = scene.env_intensity;
        let use_env = scene.env_map.is_some();
        let env_path = scene.env_map.clone().unwrap_or_default();
        let env_tex = if use_env {
            load_texture(&device, &queue, Path::new(&env_path), "EnvHDRI")
                .unwrap_or_else(|e| {
                    eprintln!("HDRI 加载失败 {}（退回纯色天空）: {}", env_path, e);
                    white_texture(&device, &queue)
                })
        } else {
            white_texture(&device, &queue)
        };
        let env_view = env_tex.create_view(&wgpu::TextureViewDescriptor::default());

        let particle_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("Particle BG"),
            layout: &particle_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: particle_uniform_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: particle_buffer.as_entire_binding() },
            ],
        });
        let particle_count = 0u32;

        let targets = Self::create_targets(
            &device, width, height, hdr_format,
            &post_bgl, &post_buffer, &linear_sampler,
            &lighting_bgl, &light_buffer, &ssao_bgl, &ao_buffer, &taa_bgl, &taa_buffer, &exposure_bgl, &exposure_buffer, &ssr_bgl, &ssr_buffer, &ssgi_bgl, &ssgi_buffer, &glass_bgl, &glass_buffer, &fog_bgl, &fog_buffer, &motion_blur_bgl, &motion_blur_buffer, &dof_bgl, &dof_buffer, &shadow_view, &shadow_sampler, &env_view,
        );

        let mut r = Self {
            device, queue, scene, camera,
            uniform_buffer, light_buffer, ao_buffer, taa_buffer, exposure_buffer, ssr_buffer, ssgi_buffer, glass_buffer, fog_buffer, motion_blur_buffer, dof_buffer, post_buffer,
            particle_buffer, particle_uniform_buffer, particle_bg, particle_pipeline, particle_count,
            shadow_view, shadow_sampler, linear_sampler,
            _env_texture: env_tex, env_view: env_view.clone(),
            env_strength: env_intensity, use_env,
            meshes,
            shadow_pipeline, gbuffer_pipeline, ssao_pipeline, taa_pipeline, exposure_lum_pipeline,
            ssr_pipeline, ssgi_raw_pipeline, ssgi_atrous_pipeline, ssgi_composite_pipeline, glass_pipeline,
            fog_pipeline, motion_blur_pipeline, dof_pipeline, exposure_adapt_pipeline, lighting_pipeline,
            bright_pipeline, blur_h_pipeline, blur_v_pipeline, composite_pipeline,
            ssao_bgl, taa_bgl, exposure_bgl, ssr_bgl, ssgi_bgl, glass_bgl, fog_bgl, motion_blur_bgl, dof_bgl, lighting_bgl, post_bgl,
            shadow_bg,
            targets, frame_index: 0, prev_view_proj: None, taa_enabled, exposure_dt: 0.2, hdr_format, ldr_format,
        };
        r.update_uniforms(0.0, (0.0, 0.0));
        r
    }

    #[allow(clippy::too_many_arguments)]
    fn create_targets(
        device: &wgpu::Device, width: u32, height: u32,
        hdr_format: wgpu::TextureFormat,
        post_bgl: &wgpu::BindGroupLayout, post_buffer: &wgpu::Buffer, linear_sampler: &wgpu::Sampler,
        lighting_bgl: &wgpu::BindGroupLayout, light_buffer: &wgpu::Buffer,
        ssao_bgl: &wgpu::BindGroupLayout, ao_buffer: &wgpu::Buffer,
        taa_bgl: &wgpu::BindGroupLayout, taa_buffer: &wgpu::Buffer,
        exposure_bgl: &wgpu::BindGroupLayout, exposure_buffer: &wgpu::Buffer,
        ssr_bgl: &wgpu::BindGroupLayout, ssr_buffer: &wgpu::Buffer,
        ssgi_bgl: &wgpu::BindGroupLayout, ssgi_buffer: &wgpu::Buffer,
        glass_bgl: &wgpu::BindGroupLayout, glass_buffer: &wgpu::Buffer,
        fog_bgl: &wgpu::BindGroupLayout, fog_buffer: &wgpu::Buffer,
        motion_blur_bgl: &wgpu::BindGroupLayout, motion_blur_buffer: &wgpu::Buffer,
        dof_bgl: &wgpu::BindGroupLayout, dof_buffer: &wgpu::Buffer,
        shadow_view: &wgpu::TextureView, shadow_sampler: &wgpu::Sampler,
        env_view: &wgpu::TextureView,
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
        // GBuffer 三张 MRT：法线 / 材质参数 / BaseColor
        let gbuffer_a = ct("GBufferA Normal", width, height, hdr_format, false);
        let gbuffer_b = ct("GBufferB Material", width, height, hdr_format, false);
        let gbuffer_c = ct("GBufferC Albedo", width, height, hdr_format, false);
        // SSAO 单通道 AO 纹理（R16Float，非过滤，textureLoad 读取）
        let ao_tex = ct("SSAO AO", width, height, wgpu::TextureFormat::R16Float, false);
        // TAA：输出纹理 + 两张 ping-pong 历史（都需 filterable 供历史采样）
        let dof_tex = ct("DOF Composite", width, height, hdr_format, false);
        let motion_blur_tex = ct("Motion Blur Composite", width, height, hdr_format, false);
        let fog_tex = ct("Volumetric Fog", width, height, hdr_format, false);
        let ssr_tex = ct("SSR Composite", width, height, hdr_format, false);
        let ssgi_raw_tex = ct("SSGI Raw Indirect", width, height, hdr_format, false);
        let ssgi_denoise_tex = ct("SSGI Denoised", width, height, hdr_format, false);
        let ssgi_tex = ct("SSGI Composite", width, height, hdr_format, false);
        let glass_tex = ct("Glass Refraction Composite", width, height, hdr_format, false);
        let taa_tex = ct("TAA Output", width, height, hdr_format, true);
        let hist_tex = |label: &str| device.create_texture(&wgpu::TextureDescriptor {
            label: Some(label),
            size: wgpu::Extent3d { width, height, depth_or_array_layers: 1 },
            mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
            format: hdr_format,
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::TEXTURE_BINDING
                 | wgpu::TextureUsages::COPY_DST,
            view_formats: &[],
        });
        let hist0 = hist_tex("TAA History 0");
        let hist1 = hist_tex("TAA History 1");
        // Eye Adaptation：1x1 平均亮度 + 1x1 曝光 ping-pong
        let small_tex = |label: &str| device.create_texture(&wgpu::TextureDescriptor {
            label: Some(label),
            size: wgpu::Extent3d { width: 1, height: 1, depth_or_array_layers: 1 },
            mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
            format: hdr_format,
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::TEXTURE_BINDING
                 | wgpu::TextureUsages::COPY_SRC | wgpu::TextureUsages::COPY_DST,
            view_formats: &[],
        });
        let lum_tex = small_tex("Avg Luminance 1x1");
        let exposure0 = small_tex("Exposure 0");
        let exposure1 = small_tex("Exposure 1");
        let exposure_current = small_tex("Exposure Current");
        let depth = device.create_texture(&wgpu::TextureDescriptor {
            label: Some("Depth Target"),
            size: wgpu::Extent3d { width, height, depth_or_array_layers: 1 },
            mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
            // 延迟光照要从深度重建世界坐标，所以必须能被采样
            format: wgpu::TextureFormat::Depth24Plus,
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::TEXTURE_BINDING,
            view_formats: &[],
        });
        let hdr_view = hdr.create_view(&wgpu::TextureViewDescriptor::default());
        let bright_view = bright.create_view(&wgpu::TextureViewDescriptor::default());
        let blur_view = blur.create_view(&wgpu::TextureViewDescriptor::default());
        let depth_view = depth.create_view(&wgpu::TextureViewDescriptor::default());
        let gbuffer_a_view = gbuffer_a.create_view(&wgpu::TextureViewDescriptor::default());
        let gbuffer_b_view = gbuffer_b.create_view(&wgpu::TextureViewDescriptor::default());
        let gbuffer_c_view = gbuffer_c.create_view(&wgpu::TextureViewDescriptor::default());
        let ao_view = ao_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let dof_view = dof_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let motion_blur_view = motion_blur_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let fog_view = fog_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let ssr_view = ssr_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let ssgi_raw_view = ssgi_raw_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let ssgi_denoise_view = ssgi_denoise_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let ssgi_view = ssgi_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let glass_view = glass_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let taa_view = taa_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let history_views = [
            hist0.create_view(&wgpu::TextureViewDescriptor::default()),
            hist1.create_view(&wgpu::TextureViewDescriptor::default()),
        ];
        let lum_view = lum_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let exposure_views = [
            exposure0.create_view(&wgpu::TextureViewDescriptor::default()),
            exposure1.create_view(&wgpu::TextureViewDescriptor::default()),
        ];
        let exposure_current_view = exposure_current.create_view(&wgpu::TextureViewDescriptor::default());

        // Motion Blur bg：场景色=fog_view（模糊在雾之后），深度
        let motion_blur_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("Motion Blur BG"), layout: motion_blur_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: motion_blur_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::TextureView(&fog_view) },
                wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&depth_view) },
                wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::Sampler(linear_sampler) },
            ],
        });

        // DOF bg：场景色=motion_blur_view（DOF 在运动模糊之后），深度
        let dof_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("DOF BG"), layout: dof_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: dof_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::TextureView(&motion_blur_view) },
                wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&depth_view) },
                wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::Sampler(linear_sampler) },
            ],
        });

        // Fog bg：场景色=glass_view（雾在 Glass 之后），深度 + 阴影图
        let fog_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("Fog BG"), layout: fog_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: fog_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::TextureView(&glass_view) },
                wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&depth_view) },
                wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::TextureView(shadow_view) },
                wgpu::BindGroupEntry { binding: 4, resource: wgpu::BindingResource::Sampler(shadow_sampler) },
            ],
        });

        // SSR bg：场景色=hdr_view（SSR 前），法线/材质=GBuffer，深度
        let ssr_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("SSR BG"), layout: ssr_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: ssr_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::TextureView(&hdr_view) },
                wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&gbuffer_a_view) },
                wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::TextureView(&gbuffer_b_view) },
                wgpu::BindGroupEntry { binding: 4, resource: wgpu::BindingResource::TextureView(&depth_view) },
                wgpu::BindGroupEntry { binding: 5, resource: wgpu::BindingResource::Sampler(linear_sampler) },
            ],
        });

        // SSGI bg：raw 源=ssr_view，atrous 源=ssgi_raw_view，composite 源=ssr_view + 间接=ssgi_denoise_view
        let make_ssgi_bg = |source: &wgpu::TextureView, indirect: &wgpu::TextureView| {
            device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some("SSGI BG"), layout: ssgi_bgl,
                entries: &[
                    wgpu::BindGroupEntry { binding: 0, resource: ssgi_buffer.as_entire_binding() },
                    wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::TextureView(source) },
                    wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(indirect) },
                    wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::TextureView(&gbuffer_a_view) },
                    wgpu::BindGroupEntry { binding: 4, resource: wgpu::BindingResource::TextureView(&gbuffer_c_view) },
                    wgpu::BindGroupEntry { binding: 5, resource: wgpu::BindingResource::TextureView(&depth_view) },
                    wgpu::BindGroupEntry { binding: 6, resource: wgpu::BindingResource::Sampler(linear_sampler) },
                ],
            })
        };
        let ssgi_raw_bg = make_ssgi_bg(&ssr_view, &gbuffer_b_view);
        let ssgi_atrous_bg = make_ssgi_bg(&ssgi_raw_view, &gbuffer_b_view);
        let ssgi_composite_bg = make_ssgi_bg(&ssr_view, &ssgi_denoise_view);

        // Glass bg：场景色=ssgi_view（Glass 在 SSGI 之后），法线=GBufferA，
        // BaseColor+mask=GBufferC，深度；no-glass 时 shader 直通
        let glass_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("Glass BG"), layout: glass_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: glass_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::TextureView(&ssgi_view) },
                wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&gbuffer_a_view) },
                wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::TextureView(&gbuffer_c_view) },
                wgpu::BindGroupEntry { binding: 4, resource: wgpu::BindingResource::TextureView(&depth_view) },
                wgpu::BindGroupEntry { binding: 5, resource: wgpu::BindingResource::Sampler(linear_sampler) },
            ],
        });

        // TAA bg[i]：当前帧=dof_view, 历史=history[1-i]；TAA 输出到 taa_tex，
        // 之后再 copy taa_tex → history[i]（由 render 里的 copy pass 完成）
        let make_taa_bg = |hist: &wgpu::TextureView| {
            device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some("TAA BG"), layout: taa_bgl,
                entries: &[
                    wgpu::BindGroupEntry { binding: 0, resource: taa_buffer.as_entire_binding() },
                    wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::TextureView(&dof_view) },
                    wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(hist) },
                    wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::TextureView(&depth_view) },
                    wgpu::BindGroupEntry { binding: 4, resource: wgpu::BindingResource::Sampler(linear_sampler) },
                ],
            })
        };
        let taa_bg = [make_taa_bg(&history_views[1]), make_taa_bg(&history_views[0])];

        // 亮度 pass：src=taa_view，prev 随便绑一张曝光（shader 不用）
        let exposure_bg_lum = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("Exposure Lum BG"), layout: exposure_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: exposure_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::Sampler(linear_sampler) },
                wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&taa_view) },
                wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::TextureView(&exposure_views[0]) },
            ],
        });
        // 自适应 pass[i]：src=lum_view，prev=exposure[1-i]
        let make_adapt_bg = |prev: &wgpu::TextureView| {
            device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some("Exposure Adapt BG"), layout: exposure_bgl,
                entries: &[
                    wgpu::BindGroupEntry { binding: 0, resource: exposure_buffer.as_entire_binding() },
                    wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::Sampler(linear_sampler) },
                    wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&lum_view) },
                    wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::TextureView(prev) },
                ],
            })
        };
        let exposure_bg_adapt = [make_adapt_bg(&exposure_views[1]), make_adapt_bg(&exposure_views[0])];

        let ssao_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("SSAO BG"), layout: ssao_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: ao_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::TextureView(&gbuffer_a_view) },
                wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&depth_view) },
            ],
        });

        let lighting_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("Lighting BG"), layout: lighting_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: light_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::TextureView(&gbuffer_a_view) },
                wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&gbuffer_b_view) },
                wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::TextureView(&gbuffer_c_view) },
                wgpu::BindGroupEntry { binding: 4, resource: wgpu::BindingResource::TextureView(&depth_view) },
                wgpu::BindGroupEntry { binding: 5, resource: wgpu::BindingResource::TextureView(shadow_view) },
                wgpu::BindGroupEntry { binding: 6, resource: wgpu::BindingResource::Sampler(shadow_sampler) },
                wgpu::BindGroupEntry { binding: 7, resource: wgpu::BindingResource::Sampler(linear_sampler) },
                wgpu::BindGroupEntry { binding: 8, resource: wgpu::BindingResource::TextureView(&ao_view) },
                wgpu::BindGroupEntry { binding: 9, resource: wgpu::BindingResource::TextureView(env_view) },
            ],
        });

        let make_bg = |label: &str, src: &wgpu::TextureView, bloom: &wgpu::TextureView, exp: &wgpu::TextureView| {
            device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some(label), layout: post_bgl,
                entries: &[
                    wgpu::BindGroupEntry { binding: 0, resource: post_buffer.as_entire_binding() },
                    wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::Sampler(linear_sampler) },
                    wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(src) },
                    wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::TextureView(bloom) },
                    wgpu::BindGroupEntry { binding: 4, resource: wgpu::BindingResource::TextureView(exp) },
                ],
            })
        };
        let exposure_placeholder = &exposure_views[0]; // bright/blur 不读曝光
        let bright_bg = make_bg("Bright BG", &taa_view, &taa_view, exposure_placeholder);
        let blur_h_bg = make_bg("BlurH BG", &bright_view, &bright_view, exposure_placeholder);
        let blur_v_bg = make_bg("BlurV BG", &blur_view, &blur_view, exposure_placeholder);
        let composite_bg = make_bg("Composite BG", &taa_view, &bright_view, &exposure_current_view);

        Targets {
            width, height, hdr_view, bright_view, blur_view, depth_view,
            gbuffer_a_view, gbuffer_b_view, gbuffer_c_view, ao_view,
            dof_view, motion_blur_view, fog_view, ssr_view, ssgi_raw_view, ssgi_denoise_view, ssgi_view, glass_view, taa_view, taa_texture: taa_tex,
            history_textures: [hist0, hist1], taa_bg, ssr_bg, ssgi_raw_bg, ssgi_atrous_bg, ssgi_composite_bg, glass_bg, fog_bg, motion_blur_bg, dof_bg,
            lum_view, exposure_views, exposure_textures: [exposure0, exposure1],
            exposure_current_texture: exposure_current,
            exposure_bg_lum, exposure_bg_adapt,
            ssao_bg, lighting_bg, bright_bg, blur_h_bg, blur_v_bg, composite_bg,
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
            &self.lighting_bgl, &self.light_buffer, &self.ssao_bgl, &self.ao_buffer, &self.taa_bgl, &self.taa_buffer, &self.exposure_bgl, &self.exposure_buffer, &self.ssr_bgl, &self.ssr_buffer, &self.ssgi_bgl, &self.ssgi_buffer, &self.glass_bgl, &self.glass_buffer, &self.fog_bgl, &self.fog_buffer, &self.motion_blur_bgl, &self.motion_blur_buffer, &self.dof_bgl, &self.dof_buffer, &self.shadow_view, &self.shadow_sampler, &self.env_view,
        );
        // 历史纹理随 resize 重建：重置 TAA 历史，避免采样未初始化的旧纹理
        self.frame_index = 0;
        self.prev_view_proj = None;
        self.update_uniforms(0.0, (0.0, 0.0));
    }

    pub fn camera_mut(&mut self) -> &mut Camera { &mut self.camera }

    /// 更新所有 uniform（相机变化时每帧调用）
    fn update_uniforms(&mut self, time: f32, jitter: (f32, f32)) {
        // CPU 骨骼蒙皮：按播放时间采样关键帧 → 变形顶点 → 写回 GPU buffer。
        // 只在时间变化时重算（静态帧渲染同一 time 会跳过）。
        for mesh in self.meshes.iter_mut() {
            let (ai, si, spd, dur, last) = match &mesh.anim {
                Some(a) => (a.anim_index, a.sub_index, a.speed, a.duration, a.last_time),
                None => continue,
            };
            let t = if dur > 0.0 { (time * spd) % dur } else { 0.0 };
            if (t - last).abs() <= 1e-5 { continue; }
            let vertices = {
                let a = mesh.anim.as_ref().unwrap();
                let sub = a.model.submeshes.get(si);
                match sub {
                    Some(s) => crate::gltf::skin_vertices(&a.model, s, ai, t).ok(),
                    None => None,
                }
            };
            if let Some(v) = vertices {
                self.queue.write_buffer(&mesh.vertex_buffer, 0, bytemuck::cast_slice(&v));
                if let Some(a) = mesh.anim.as_mut() { a.last_time = t; }
            }
        }

        let (eye, _forward, _right, _up) = self.camera.basis();
        let aspect = self.targets.width as f32 / self.targets.height as f32;
        let proj = Mat4::perspective(self.camera.fov.to_radians(), aspect, 0.1, 100.0);
        let view_mat = Mat4::look_at(eye, self.camera.target, Vec3::new(0.0, 1.0, 0.0));
        // 未 jittered 的 viewProj：TAA 重投影用稳定版本
        let stable_view_proj = proj.multiply(&view_mat);
        let prev_vp = self.prev_view_proj.unwrap_or(stable_view_proj);
        self.prev_view_proj = Some(stable_view_proj); // 留给下一帧
        let view_proj = proj.jittered(jitter.0, jitter.1).multiply(&view_mat);

        // 运动模糊的"上一帧"矩阵：
        // 离屏视频每帧是独立进程且同一 time 内多次累积，真实 prev_vp 恒等于当前帧 → 速度为 0。
        // 所以有运镜轨道时用 time-dt 重建上一视频帧的相机；无轨道（交互窗口）用真实 prev_vp。
        let motion_prev_vp = if self.scene.motion_blur_enabled && !self.scene.camera_path.is_empty() {
            let pc = Camera::from_scene_at(&self.scene, (time - self.scene.motion_blur_dt).max(0.0));
            let (pe, _, _, _) = pc.basis();
            let pp = Mat4::perspective(pc.fov.to_radians(), aspect, 0.1, 100.0);
            let pv = Mat4::look_at(pe, pc.target, Vec3::new(0.0, 1.0, 0.0));
            pp.multiply(&pv).cols
        } else {
            prev_vp.cols
        };

        // 程序化天空：日夜状态统一驱动方向光/太阳盘/雾色，避免太阳位置与阴影方向打架
        let sky_state = if self.scene.sky.procedural {
            Some(self.scene.sky.evaluate(time))
        } else { None };
        let (light_dir_src, light_color_v, light_intensity_v, sun_disc_v, fog_color_v) = match &sky_state {
            Some(s) => (s.light_dir, s.light_color, s.light_intensity, s.sun_disc, s.fog_color),
            None => (self.scene.light_dir, self.scene.light_color,
                     self.scene.light_intensity, self.scene.sun_disc, self.scene.fog_color),
        };
        let light_dir = Vec3::new(light_dir_src[0], light_dir_src[1], light_dir_src[2]).normalize();
        // 阴影正交范围按场景尺寸自适应：固定 ±12 会截断大场景（城堡半径 18m+），
        // 表现为地面上出现锯齿状阴影边界。地面自身不投影，排除出范围计算。
        let mut extent = self.scene.camera_distance.max(10.0) * 0.8;
        for e in &self.scene.entities {
            if e.model.is_none() && e.shape == "plane" { continue; }
            let reach = e.position.iter().map(|v| v.abs()).fold(0.0, f32::max)
                + e.size * 0.5 * e.scale.iter().map(|v| v.abs()).fold(0.0, f32::max)
                + 10.0; // glTF 模块局部几何偏移余量
            extent = extent.max(reach);
        }
        extent = extent.clamp(10.0, 120.0);
        let light_pos = light_dir * (extent * 2.0 + 10.0);
        let light_view = Mat4::look_at(light_pos, Vec3::new(0.0, 0.0, 0.0), Vec3::new(0.0, 1.0, 0.0));
        let light_proj = Mat4::orthographic(-extent, extent, -extent, extent, 0.1, extent * 4.0 + 40.0);
        let light_view_proj = light_proj.multiply(&light_view);

        // 每个 GPU mesh（primitive）一个 uniform slot：变换来自所属实体，材质因子来自 primitive
        for (i, mesh) in self.meshes.iter().enumerate() {
            let e = &self.scene.entities[mesh.entity_index];
            // T * node * R * S：先缩放后旋转，斜梁方向才正确（见 entity_model_matrix 注释）
            let model = entity_model_matrix(e, &mesh.model_transform, time);
            // glTF baseColorFactor 乘场景实体色（场景色默认 1.0 即纯材质）
            let bcf = mesh.base_color_factor;
            let u = Uniforms {
                view_proj: view_proj.cols,
                model: model.cols,
                normal_matrix: model.cols,
                camera_pos: [eye.x, eye.y, eye.z, 1.0],
                light_dir: [light_dir.x, light_dir.y, light_dir.z, 0.0],
                light_color: [light_color_v[0], light_color_v[1], light_color_v[2], light_intensity_v],
                albedo: [e.color[0] * bcf[0], e.color[1] * bcf[1], e.color[2] * bcf[2], e.metallic * mesh.metallic_factor],
                // params.y 在 gbuffer.wgsl 中透传为 GBufferC.a（glass mask），供 Glass pass 读取
                params: [e.roughness * mesh.roughness_factor, e.glass, e.emissive, if mesh.use_textures { 1.0 } else { 0.0 }],
                light_view_proj: light_view_proj.cols,
                fog_params: [fog_color_v[0], fog_color_v[1], fog_color_v[2], self.scene.fog_density],
                sun_params: [light_dir.x, light_dir.y, light_dir.z, sun_disc_v],
            };
            self.queue.write_buffer(&self.uniform_buffer, ((i * 2) * UNIFORM_STRIDE) as u64, bytemuck::bytes_of(&u));
            let mut shadow_u = u;
            shadow_u.view_proj = light_view_proj.cols;
            self.queue.write_buffer(&self.uniform_buffer, ((i * 2 + 1) * UNIFORM_STRIDE) as u64, bytemuck::bytes_of(&shadow_u));
        }

        // 延迟光照 uniform：每帧一次，与物体数无关
        let mut point_lights = [[0.0f32; 4]; 4];
        let mut point_colors = [[0.0f32; 4]; 4];
        for (i, pl) in self.scene.point_lights.iter().take(4).enumerate() {
            point_lights[i] = [pl.position[0], pl.position[1], pl.position[2], pl.radius];
            point_colors[i] = [pl.color[0], pl.color[1], pl.color[2], pl.intensity];
        }
        let light_u = LightUniforms {
            inv_view_proj: view_proj.inverse().cols,
            light_view_proj: light_view_proj.cols,
            camera_pos: [eye.x, eye.y, eye.z, 1.0],
            light_dir: [light_dir.x, light_dir.y, light_dir.z, 0.0],
            light_color: [light_color_v[0], light_color_v[1], light_color_v[2], light_intensity_v],
            fog_params: [fog_color_v[0], fog_color_v[1], fog_color_v[2], self.scene.fog_density],
            sun_params: [light_dir.x, light_dir.y, light_dir.z, sun_disc_v],
            post_params: [self.scene.exposure, 0.6, 0.8, self.scene.point_lights.len().min(4) as f32],
            point_lights, point_colors,
            sky_horizon: [self.scene.sky_horizon[0], self.scene.sky_horizon[1], self.scene.sky_horizon[2], 0.0],
            sky_zenith: [self.scene.sky_zenith[0], self.scene.sky_zenith[1], self.scene.sky_zenith[2], 0.0],
            ambient_sky: [self.scene.ambient_sky[0], self.scene.ambient_sky[1], self.scene.ambient_sky[2], 0.0],
            ambient_ground: [self.scene.ambient_ground[0], self.scene.ambient_ground[1], self.scene.ambient_ground[2], 0.0],
            env_params: [self.env_strength, if self.use_env { 1.0 } else { 0.0 }, 0.0, 0.0],
            sky_params: [
                if sky_state.is_some() { 1.0 } else { 0.0 },
                sky_state.as_ref().map(|s| s.time_of_day).unwrap_or(0.0),
                self.scene.sky.cloud_cover,
                self.scene.sky.cloud_speed,
            ],
            sky_params2: [
                self.scene.sky.star_intensity,
                sky_state.as_ref().map(|s| s.elevation).unwrap_or(0.0),
                time,
                sky_state.as_ref().map(|s| s.day_factor).unwrap_or(0.0),
            ],
            sky_sun: [
                sky_state.as_ref().map(|s| s.sun_dir[0]).unwrap_or(light_dir_src[0]),
                sky_state.as_ref().map(|s| s.sun_dir[1]).unwrap_or(light_dir_src[1]),
                sky_state.as_ref().map(|s| s.sun_dir[2]).unwrap_or(light_dir_src[2]),
                sky_state.as_ref().map(|s| s.sunset).unwrap_or(0.0),
            ],
        };
        self.queue.write_buffer(&self.light_buffer, 0, bytemuck::bytes_of(&light_u));

        // SSAO uniform：fov_scale = 高度 × invTanHalfFov（UE :870）
        let fov_scale = self.targets.height as f32 / (self.camera.fov.to_radians() * 0.5).tan();
        let ao_u = AOUniforms {
            inv_view_proj: view_proj.inverse().cols,
            view_proj: view_proj.cols,
            camera_pos: [eye.x, eye.y, eye.z, 1.0],
            // radius=ao_radius, fov_scale, fade_mul=ao_fade/距离, 强度通过 lighting 侧 mix
            params: [self.scene.ao_radius, fov_scale, self.scene.ao_fade, self.scene.ao_intensity],
            texel: [1.0 / self.targets.width as f32, 1.0 / self.targets.height as f32, 0.0, 0.0],
        };
        self.queue.write_buffer(&self.ao_buffer, 0, bytemuck::bytes_of(&ao_u));

        // TAA uniform：inv 用未 jittered（稳定重建），prev 是上一帧 viewProj
        let taa_u = TAAUniforms {
            inv_view_proj: stable_view_proj.inverse().cols,
            prev_view_proj: prev_vp.cols,
            texel: [1.0 / self.targets.width as f32, 1.0 / self.targets.height as f32, 0.0, 0.0],
            // blend: TAA 开=0.12（强时间平滑）；关=1.0（纯当前帧，等价 passthrough）
            // valid: 第 0 帧无历史
            params: [if self.taa_enabled { 0.12 } else { 1.0 },
                     if self.taa_enabled && self.frame_index > 0 { 1.0 } else { 0.0 }, 0.0, 0.0],
        };
        self.queue.write_buffer(&self.taa_buffer, 0, bytemuck::bytes_of(&taa_u));

        // Eye Adaptation uniform
        let exp_u = ExposureUniforms {
            params: [self.scene.exposure, self.scene.exposure_min, self.scene.exposure_max,
                     if self.scene.auto_exposure { 1.0 } else { 0.0 }],
            speeds: [self.scene.exposure_speed_up, self.scene.exposure_speed_down,
                     self.exposure_dt, self.scene.exposure_key],
            texel: [1.0 / self.targets.width as f32, 1.0 / self.targets.height as f32, 0.0, 0.0],
        };
        self.queue.write_buffer(&self.exposure_buffer, 0, bytemuck::bytes_of(&exp_u));

        // SSR uniform：用未 jittered 的稳定矩阵（射线重建/投影都要稳定）
        let ssr_u = SSRUniforms {
            inv_view_proj: stable_view_proj.inverse().cols,
            view_proj: stable_view_proj.cols,
            camera_pos: [eye.x, eye.y, eye.z, self.scene.ssr_max_distance],
            params: [self.scene.ssr_intensity, self.scene.ssr_max_roughness,
                     self.scene.ssr_step, self.scene.ssr_thickness],
            texel: [1.0 / self.targets.width as f32, 1.0 / self.targets.height as f32, 0.0, 0.0],
        };
        self.queue.write_buffer(&self.ssr_buffer, 0, bytemuck::bytes_of(&ssr_u));

        // SSGI uniform：帧种子用 time 驱动——视频逐帧是独立进程，frame_index 永远为 0
        let frame_seed = (time * 24.0) as u32;
        let ssgi_u = SSGIUniforms {
            inv_view_proj: stable_view_proj.inverse().cols,
            view_proj: stable_view_proj.cols,
            camera_pos: [eye.x, eye.y, eye.z, self.scene.ssgi_intensity],
            params: [self.scene.ssgi_distance, self.scene.ssgi_step,
                     self.scene.ssgi_thickness, frame_seed as f32],
            texel: [1.0 / self.targets.width as f32, 1.0 / self.targets.height as f32,
                    self.scene.ssgi_denoise as f32, 0.0],
            ambient: [self.scene.ambient_sky[0], self.scene.ambient_sky[1], self.scene.ambient_sky[2], 1.0],
            sun: [light_dir.x, light_dir.y, light_dir.z, light_intensity_v],
        };
        self.queue.write_buffer(&self.ssgi_buffer, 0, bytemuck::bytes_of(&ssgi_u));

        // Glass uniform：仅当场景有 glass>0 的实体时启用（否则 shader 直通）
        let glass_enabled = self.scene.entities.iter().any(|e| e.glass > 0.0);
        let glass_u = GlassUniforms {
            inv_view_proj: stable_view_proj.inverse().cols,
            view_proj: stable_view_proj.cols,
            camera_pos: [eye.x, eye.y, eye.z, if glass_enabled { 1.0 } else { 0.0 }],
            params: [self.scene.glass_ior, self.scene.glass_dispersion,
                     self.scene.glass_blur, self.scene.glass_thickness],
            texel: [1.0 / self.targets.width as f32, 1.0 / self.targets.height as f32, 0.0, 0.0],
        };
        self.queue.write_buffer(&self.glass_buffer, 0, bytemuck::bytes_of(&glass_u));

        // Volumetric fog uniform
        let fog_u = FogUniforms {
            inv_view_proj: stable_view_proj.inverse().cols,
            light_view_proj: light_view_proj.cols,
            camera_pos: [eye.x, eye.y, eye.z, self.scene.fog_start],
            fog_color: [fog_color_v[0], fog_color_v[1],
                        fog_color_v[2], self.scene.fog_density],
            params: [self.scene.fog_height_falloff, self.scene.fog_scatter_g,
                     self.scene.fog_inscatter, self.scene.fog_max_distance],
            sun: [light_dir.x, light_dir.y, light_dir.z, light_intensity_v],
            texel: [1.0 / self.targets.width as f32, 1.0 / self.targets.height as f32,
                    self.scene.fog_steps as f32, 0.002],
        };
        self.queue.write_buffer(&self.fog_buffer, 0, bytemuck::bytes_of(&fog_u));

        // DOF uniform
        let dof_u = DOFUniforms {
            inv_view_proj: stable_view_proj.inverse().cols,
            params: [self.scene.dof_focus_distance, self.scene.dof_aperture,
                     self.scene.dof_max_coc, if self.scene.dof_enabled { 1.0 } else { 0.0 }],
            texel: [1.0 / self.targets.width as f32, 1.0 / self.targets.height as f32,
                    0.1, 100.0], // near/far 与 perspective() 一致
        };
        self.queue.write_buffer(&self.dof_buffer, 0, bytemuck::bytes_of(&dof_u));

        // Motion blur uniform：与 TAA 一样用未 jittered 的稳定矩阵，避免抖动被误当成运动
        let mb_u = MotionBlurUniforms {
            inv_view_proj: stable_view_proj.inverse().cols,
            prev_view_proj: motion_prev_vp,
            params: [self.scene.motion_blur_intensity, self.scene.motion_blur_samples as f32,
                     if self.scene.motion_blur_enabled { 1.0 } else { 0.0 }, 0.0],
            texel: [1.0 / self.targets.width as f32, 1.0 / self.targets.height as f32, 0.1, 100.0],
        };
        self.queue.write_buffer(&self.motion_blur_buffer, 0, bytemuck::bytes_of(&mb_u));

        // Particle：CPU 按 time 确定性求值 → storage buffer；billboard 展开基来自相机。
        // 没有发射器时 count=0，render 里跳过 pass，存量场景零开销。
        let (gpu, count) = simulate(&self.scene.particles, time);
        if !gpu.is_empty() {
            self.queue.write_buffer(&self.particle_buffer, 0, bytemuck::cast_slice(&gpu));
        }
        self.particle_count = count;
        let (_, _, right, up) = self.camera.basis();
        let particle_u = ParticleUniforms {
            view_proj: view_proj.cols,
            camera_right: [right.x, right.y, right.z, 0.0],
            camera_up: [up.x, up.y, up.z, 0.0],
            params: [time, self.scene.particle_intensity, 0.0, 0.0],
        };
        self.queue.write_buffer(&self.particle_uniform_buffer, 0, bytemuck::bytes_of(&particle_u));
    }

    /// 渲染所有 pass。final_view 是最终 LDR 输出目标（surface texture 或离屏纹理）。
    pub fn render(&mut self, final_view: &wgpu::TextureView, time: f32) {
        // 运镜优先级：数据化关键帧轨道 > 自动环绕 > 静态相机
        // 有 path 时每帧按 time 重建相机（电影回放，用户拖拽不参与）
        if !self.scene.camera_path.is_empty() {
            self.camera = Camera::from_scene_at(&self.scene, time);
        } else if self.scene.orbit_speed != 0.0 {
            self.camera.yaw += self.scene.orbit_speed * 0.016;
        }
        // TAA jitter：Halton(2/3) ∈ [-0.5,0.5] 像素，换算成 NDC 偏移要 ×2/分辨率
        // （UE 的 TemporalJitterPixels 是像素值，送入投影前除以 viewport）
        let jitter = if self.taa_enabled {
            let idx = self.frame_index + 1;
            let jx = (halton(idx, 2) - 0.5) * 2.0 / self.targets.width as f32;
            let jy = (halton(idx, 3) - 0.5) * 2.0 / self.targets.height as f32;
            (jx, jy)
        } else { (0.0, 0.0) };
        self.update_uniforms(time, jitter);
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
                pass.set_index_buffer(mesh.index_buffer.slice(..), wgpu::IndexFormat::Uint32);
                pass.draw_indexed(0..mesh.index_count, 0, 0..1);
            }
        }

        // Pass 2: GBuffer — MRT 写材质数据（法线/参数/BaseColor），不算光照
        {
            let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("GBuffer Pass"),
                color_attachments: &[
                    Some(wgpu::RenderPassColorAttachment {
                        view: &self.targets.gbuffer_a_view, depth_slice: None, resolve_target: None,
                        ops: wgpu::Operations { load: wgpu::LoadOp::Clear(wgpu::Color::TRANSPARENT), store: wgpu::StoreOp::Store },
                    }),
                    Some(wgpu::RenderPassColorAttachment {
                        view: &self.targets.gbuffer_b_view, depth_slice: None, resolve_target: None,
                        ops: wgpu::Operations { load: wgpu::LoadOp::Clear(wgpu::Color::TRANSPARENT), store: wgpu::StoreOp::Store },
                    }),
                    Some(wgpu::RenderPassColorAttachment {
                        view: &self.targets.gbuffer_c_view, depth_slice: None, resolve_target: None,
                        ops: wgpu::Operations { load: wgpu::LoadOp::Clear(wgpu::Color::TRANSPARENT), store: wgpu::StoreOp::Store },
                    }),
                ],
                depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                    view: &self.targets.depth_view,
                    depth_ops: Some(wgpu::Operations { load: wgpu::LoadOp::Clear(1.0), store: wgpu::StoreOp::Store }),
                    stencil_ops: None,
                }),
                timestamp_writes: None, occlusion_query_set: None, multiview_mask: None,
            });
            pass.set_pipeline(&self.gbuffer_pipeline);
            for i in 0..self.meshes.len() {
                let offset = ((i * 2) * UNIFORM_STRIDE) as u32;
                pass.set_bind_group(0, &self.meshes[i].pbr_bind_group, &[offset]);
                pass.set_vertex_buffer(0, self.meshes[i].vertex_buffer.slice(..));
                pass.set_index_buffer(self.meshes[i].index_buffer.slice(..), wgpu::IndexFormat::Uint32);
                pass.draw_indexed(0..self.meshes[i].index_count, 0, 0..1);
            }
        }

        // Pass 3: SSAO — 从 GBuffer+深度算接触阴影（单通道 AO 纹理）
        self.fullscreen_pass(&mut encoder, "SSAO Pass", &self.ssao_pipeline, &self.targets.ssao_bg, &self.targets.ao_view);
        // Pass 4: Lighting — 全屏读 GBuffer + AO + 深度重建世界坐标，逐像素算 PBR
        self.fullscreen_pass(&mut encoder, "Lighting Pass", &self.lighting_pipeline, &self.targets.lighting_bg, &self.targets.hdr_view);

        // Pass: Particle — billboard 加法混合进 HDR 场景色；读深度使粒子被几何体遮挡
        // 没有发射器时跳过，保证存量场景渲染链完全一致
        if self.particle_count > 0 {
            let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("Particle Pass"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: &self.targets.hdr_view, depth_slice: None, resolve_target: None,
                    ops: wgpu::Operations { load: wgpu::LoadOp::Load, store: wgpu::StoreOp::Store },
                })],
                depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                    view: &self.targets.depth_view,
                    depth_ops: Some(wgpu::Operations { load: wgpu::LoadOp::Load, store: wgpu::StoreOp::Store }),
                    stencil_ops: None,
                }),
                timestamp_writes: None, occlusion_query_set: None, multiview_mask: None,
            });
            pass.set_pipeline(&self.particle_pipeline);
            pass.set_bind_group(0, &self.particle_bg, &[]);
            pass.draw(0..6, 0..self.particle_count);
        }

        // Pass 4: SSR — 屏幕空间反射，输出 scene+reflection 到 ssr_view
        // intensity=0 时 shader 直接 passthrough，所以永远运行以保证管线一致
        self.fullscreen_pass(&mut encoder, "SSR Pass", &self.ssr_pipeline, &self.targets.ssr_bg, &self.targets.ssr_view);

        // Pass 5: SSGI — 半球射线采间接光 → À-Trous 双边降噪 → 乘接收面 albedo 合成
        // intensity=0 时 composite 直通，三个 pass 永远运行以保证管线一致
        self.fullscreen_pass(&mut encoder, "SSGI Raw Pass", &self.ssgi_raw_pipeline, &self.targets.ssgi_raw_bg, &self.targets.ssgi_raw_view);
        self.fullscreen_pass(&mut encoder, "SSGI Atrous Pass", &self.ssgi_atrous_pipeline, &self.targets.ssgi_atrous_bg, &self.targets.ssgi_denoise_view);
        self.fullscreen_pass(&mut encoder, "SSGI Composite Pass", &self.ssgi_composite_pipeline, &self.targets.ssgi_composite_bg, &self.targets.ssgi_view);

        // Pass 6: Glass — 屏幕空间折射玻璃，输出 scene+refraction 到 glass_view
        // 无 glass 实体时 shader 直通，永远运行以保证管线一致
        self.fullscreen_pass(&mut encoder, "Glass Pass", &self.glass_pipeline, &self.targets.glass_bg, &self.targets.glass_view);

        // Pass 6: Volumetric Fog — ray marching 体积雾 + 方向光散射（雾在 Glass 后）
        // density=0 时 shader passthrough，所以永远运行保证管线一致
        self.fullscreen_pass(&mut encoder, "Volumetric Fog Pass", &self.fog_pipeline, &self.targets.fog_bg, &self.targets.fog_view);

        // Motion Blur — 深度重投影速度 → gather 采样（关闭时 passthrough）
        self.fullscreen_pass(&mut encoder, "Motion Blur Pass", &self.motion_blur_pipeline,
                             &self.targets.motion_blur_bg, &self.targets.motion_blur_view);

        // Pass 4: DOF — 带符号 CoC 景深（关闭时 passthrough），TAA 会平滑其采样噪点
        self.fullscreen_pass(&mut encoder, "DOF Pass", &self.dof_pipeline, &self.targets.dof_bg, &self.targets.dof_view);

        // Pass 4: TAA — 当前帧 + 历史 → taa_view，再 copy 到历史槽供下帧用
        let hist_slot = (self.frame_index % 2) as usize;
        self.fullscreen_pass(&mut encoder, "TAA Pass", &self.taa_pipeline,
                             &self.targets.taa_bg[hist_slot], &self.targets.taa_view);
        encoder.copy_texture_to_texture(
            wgpu::TexelCopyTextureInfo {
                texture: &self.targets.taa_texture(), mip_level: 0,
                origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All,
            },
            wgpu::TexelCopyTextureInfo {
                texture: &self.targets.history_texture(hist_slot), mip_level: 0,
                origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All,
            },
            wgpu::Extent3d { width: self.targets.width, height: self.targets.height, depth_or_array_layers: 1 },
        );
        // Pass 4d-4e: Eye Adaptation — 亮度降采样 → 对数域自适应 → 1x1 曝光
        self.fullscreen_pass(&mut encoder, "Luminance Pass", &self.exposure_lum_pipeline,
                             &self.targets.exposure_bg_lum, &self.targets.lum_view);
        let exp_slot = (self.frame_index % 2) as usize;
        self.fullscreen_pass(&mut encoder, "Exposure Adapt Pass", &self.exposure_adapt_pipeline,
                             &self.targets.exposure_bg_adapt[exp_slot], &self.targets.exposure_views[exp_slot]);
        // 把当前曝光 copy 到固定纹理供 composite 读取
        encoder.copy_texture_to_texture(
            wgpu::TexelCopyTextureInfo {
                texture: &self.targets.exposure_views_texture(exp_slot), mip_level: 0,
                origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All,
            },
            wgpu::TexelCopyTextureInfo {
                texture: &self.targets.exposure_current_texture, mip_level: 0,
                origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All,
            },
            wgpu::Extent3d { width: 1, height: 1, depth_or_array_layers: 1 },
        );
        self.frame_index += 1;

        // Pass 5a: Bright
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

        // 离屏 TAA：多帧 jitter 累积（窗口模式天然有历史，离屏要自己循环）
        // 重置历史，避免跨场景污染
        self.frame_index = 0;
        self.prev_view_proj = None;
        // 离屏累积帧数：TAA 需 8 帧；自动曝光要收敛（消除曝光起点差异）需更多帧
        let taa_frames = if self.scene.auto_exposure { 32 } else if self.taa_enabled { 8 } else { 1 };

        // 渲染：composite 输出到 LDR 离屏目标。TAA 多帧累积时每帧覆盖，最后一帧为结果。
        let final_tex = self.device.create_texture(&wgpu::TextureDescriptor {
            label: Some("Offscreen LDR"),
            size: wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
            mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
            format: self.ldr_format,
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::COPY_SRC,
            view_formats: &[],
        });
        let final_view = final_tex.create_view(&wgpu::TextureViewDescriptor::default());
        for _ in 0..taa_frames {
            self.render(&final_view, time);
        }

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

    #[test]
    fn entity_matrix_scales_before_rotating() {
        // 一根沿 Y 拉长 10 倍、绕 X 转 90° 的斜梁：正确结果应该指向 +Z 且长度仍是 10。
        // 旧版 T*S*R 会把旋转后的梁再按世界轴缩放，长度错成 0.2（拉成竖直尖刺）。
        let mut e = crate::scene::Scene::load(std::path::Path::new("scenes/demo.json"))
            .unwrap().entities[0].clone();
        e.shape = "cube".into();
        e.position = [0.0, 0.0, 0.0];
        e.scale = [0.2, 10.0, 0.2];
        e.rotation = [90.0, 0.0, 0.0];
        e.spin = 0.0;
        let m = entity_model_matrix(&e, &Mat4::identity(), 0.0);
        let axis_y = [m.cols[1][0], m.cols[1][1], m.cols[1][2]];
        assert!(axis_y[0].abs() < 1e-4, "X 分量应为 0，实际 {:?}", axis_y);
        assert!(axis_y[1].abs() < 1e-4, "Y 分量应为 0，实际 {:?}", axis_y);
        assert!((axis_y[2] - 10.0).abs() < 1e-4, "应指向 +Z 且长度 10，实际 {:?}", axis_y);
    }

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
            camera_distance: 20.0, camera_height: 8.0, camera_target_y: 3.0, camera_yaw: 0.0,
            camera_path: vec![], camera_path_duration: 3.0, camera_path_loop: false,
            fov: 60.0, orbit_speed: 0.0,
            light_dir: [0.5, 0.85, 0.3], light_color: [1.0; 3], light_intensity: 4.0,
            sun_disc: 1.0, fog_color: [0.7; 3], fog_density: 0.02,
            bloom_threshold: 0.7, bloom_intensity: 1.0, exposure: 1.0,
            ao_intensity: 0.8, ao_radius: 2.0, ao_fade: 0.01, taa_enabled: true,
            auto_exposure: true, exposure_min: 0.01, exposure_max: 8.0,
            exposure_speed_up: 3.0, exposure_speed_down: 1.0, exposure_key: 0.4,
            ssr_intensity: 0.0, ssr_max_roughness: 0.5, ssr_step: 0.35,
            ssr_thickness: 0.3, ssr_max_distance: 30.0,
            ssgi_intensity: 0.0, ssgi_distance: 14.0, ssgi_step: 0.35, ssgi_thickness: 0.55, ssgi_denoise: 2,
            glass_ior: 1.45, glass_dispersion: 0.06, glass_blur: 3.0, glass_thickness: 0.55,
            sky: crate::scene::SkyConfig {
                procedural: false, time_of_day: 12.0, cycle_speed: 0.0,
                cloud_cover: 0.35, cloud_speed: 0.4, star_intensity: 1.0, turbidity: 1.0,
            },
            particles: vec![], particle_intensity: 1.0,
            motion_blur_enabled: false, motion_blur_intensity: 0.55,
            motion_blur_samples: 12, motion_blur_dt: 1.0 / 24.0,
            fog_height_falloff: 0.08, fog_scatter_g: 0.4, fog_inscatter: 1.0,
            fog_start: 1.0, fog_max_distance: 60.0, fog_steps: 16,
            env_map: None, env_intensity: 1.0,
            dof_enabled: false, dof_focus_distance: 12.0, dof_aperture: 8.0, dof_max_coc: 12.0,
            sky_horizon: [0.72,0.80,0.86], sky_zenith: [0.16,0.34,0.60],
            ambient_sky: [0.45,0.58,0.72], ambient_ground: [0.18,0.15,0.12],
            point_lights: vec![],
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
