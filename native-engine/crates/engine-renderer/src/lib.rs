//! Renderer —— 可复用的多 pass 渲染核心。
//! 支持两种输出：离屏纹理（截图自测）与窗口 surface（交互）。
//! pass 链：ShadowDepths → Sky → BasePass(HDR) → Bloom → Tonemap。

use ktx2_rw::{Ktx2Texture, TranscodeFormat};
use engine_geometry::{cone, cube, cylinder, plane, sphere, torus, Vertex};

use engine_math::{Frustum, Mat4, Vec3};
use engine_particles::{simulate, ParticleGpu, MAX_PARTICLES};
use engine_scene::Scene;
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
const HUD_SHADER: &str = include_str!("shaders/hud.wgsl");
const SHADOW_SHADER: &str = include_str!("shaders/shadow.wgsl");
const RT_SHADOW_SHADER: &str = include_str!("shaders/rt_shadow.wgsl");
const PARTICLE_SHADER: &str = include_str!("shaders/particles.wgsl");
const MOTION_BLUR_SHADER: &str = include_str!("shaders/motion_blur.wgsl");
const POST_SHADER: &str = include_str!("shaders/post.wgsl");
const FXAA_SHADER: &str = include_str!("shaders/fxaa.wgsl");
const HZB_SHADER: &str = include_str!("shaders/hzb.wgsl");
const HZB_DEBUG_SHADER: &str = include_str!("shaders/hzb_debug.wgsl");
const GPU_DRIVEN_SHADER: &str = include_str!("shaders/gpu_driven.wgsl");
const SKIN_SHADER: &str = include_str!("shaders/skin.wgsl");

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
    sky_horizon: [f32; 4],
    sky_zenith: [f32; 4],
    ambient_sky: [f32; 4],
    ambient_ground: [f32; 4],
    env_params: [f32; 4], // x=HDRI 强度, y=启用标志
    sky_params: [f32; 4],  // x=程序化天空启用, y=time_of_day, z=云量, w=云速
    sky_params2: [f32; 4], // x=星光强度, y=浑浊度, z=time, w=太阳高度 sin
    sky_sun: [f32; 4],     // xyz=指向太阳（夜晚方向光切到月亮，二者不同）
    view_proj: [[f32; 4]; 4], // Contact Shadows：世界点投回屏幕空间
    contact_params: [f32; 4], // x=ray length, y=strength, z=steps, w=enabled(0/1)
    soft_shadow_params: [f32; 4], // x=PCSS开关, y=最大半影半径(texel), z=blocker搜索半径(texel), w=保留
    csm_params: [f32; 4], // x=CSM开关, y=近景级联切换距离, z=层数, w=保留
    csm_vp_near: [[f32; 4]; 4],
}

/// v4.0 硬件光追阴影诊断 uniform（对齐 rt_shadow.wgsl 的 RTUniforms）
#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct RtShadowUniforms {
    inv_view_proj: [[f32; 4]; 4],
    light_dir: [f32; 4],
    camera_pos: [f32; 4],
    params: [f32; 4], // x=最大阴影距离
}

/// v4.5 贴花 GPU 数据（对齐 lighting.wgsl 的 Decal，64 bytes）
#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct DecalGpu {
    center: [f32; 4], // xyz=中心, w=intensity
    half: [f32; 4],   // xyz=半尺寸, w=fade
    normal: [f32; 4],
    color: [f32; 4],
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
// 每 mesh 占 2 个 uniform slot（相机 + 光源），buffer 大小 = MAX_DRAWS*512*2。
// 从 256 提到 4096（4MB）：256 在 300 实体压力测试下溢出——这是 CPU 逐实体提交的硬上限，
// 真正的解除需要 GPU-driven indirect draw（见 docs/engine-ceiling.md）。
const MAX_DRAWS: usize = 4096;
const SHADOW_SIZE: u32 = 2048;
// CSM（texture_2d_array）：每层一个级联，独立 depth attachment，避免 atlas 半边映射串采样
const CSM_LAYERS: u32 = 2;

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
    /// x=世界三平面投影开关(程序化几何), y=每世界米贴图重复数, zw=保留
    tex_params: [f32; 4],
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
    params: [f32; 4],   // x=threshold, y=bloom_intensity, z=exposure, w=tone_mapper(0=aces,1=agx)
    texel: [f32; 4],    // xy = 1/w, 1/h, z=agx_look(0/1/2), w=unused
    grade_a: [f32; 4],  // slope.rgb, saturation
    grade_b: [f32; 4],  // offset.rgb, contrast
    grade_c: [f32; 4],  // power.rgb, temperature
}

#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct FxaaUniforms {
    rcp_frame: [f32; 4],  // xy = 1/w, 1/h
    params: [f32; 4],     // subpix, edgeThreshold, edgeThresholdMin, unused
}

/// GPU-driven 实例数据（144 bytes，对齐 WGSL struct Instance）
#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct GpuInstance {
    model: [[f32; 4]; 4],
    albedo: [f32; 4],
    params: [f32; 4],
    aabb_center: [f32; 4], // xyz=世界 AABB 中心, w=bucket id
    aabb_half: [f32; 4],   // xyz=世界 AABB 半尺寸
    tex_layer: [f32; 4],   // x=base color texture array layer
}

/// glTF 多 submesh 合批：把同材质、无动画的 primitive 合并成一个大 mesh。
/// 每个 submesh 的节点变换烘进顶点，索引整体偏移；材质相同才能共享一次 draw call。
/// 收益：FortModule 45 submesh / 3 材质 → 3 次 draw call（15×）。
fn merge_submesh_parts(
    parts: Vec<(Vec<Vertex>, Vec<u32>, Mat4, [f32; 4], f32, f32, Option<engine_gltf::ModelMaterial>, Option<AnimState>)>,
) -> Vec<(Vec<Vertex>, Vec<u32>, Mat4, [f32; 4], f32, f32, Option<engine_gltf::ModelMaterial>, Option<AnimState>)> {
    // 材质身份：纹理 uri/内嵌字节 hash + 材质因子。动画 mesh 不合并（AnimState.sub_index 会失效）。
    fn material_key(m: &Option<engine_gltf::ModelMaterial>) -> String {
        match m {
            None => "none".to_string(),
            Some(mat) => {
                let byte_sig = |b: &Option<Vec<u8>>| -> String {
                    match b { Some(v) => format!("{}:{}", v.len(), v.iter().map(|&x| x as u32).sum::<u32>()), None => "-".into() }
                };
                let f = mat.base_color_factor.iter().chain(&[mat.metallic_factor, mat.roughness_factor])
                    .map(|x| x.to_bits()).collect::<Vec<_>>();
                format!("{}|{}|{}|{}|{}|{:?}",
                    mat.base_color_texture.as_deref().unwrap_or("-"),
                    byte_sig(&mat.base_color_bytes), byte_sig(&mat.metallic_roughness_bytes),
                    byte_sig(&mat.normal_bytes), mat.has_uv, f)
            }
        }
    }

    let mut groups: Vec<(String, usize)> = Vec::new(); // (key, parts 索引)
    let mut group_of: Vec<Option<usize>> = vec![None; parts.len()];
    for (i, p) in parts.iter().enumerate() {
        if p.7.is_some() { continue; } // 动画 mesh 不合批
        let key = material_key(&p.6);
        let g = match groups.iter().position(|(k, _)| k == &key) {
            Some(x) => x,
            None => { groups.push((key, i)); groups.len() - 1 }
        };
        group_of[i] = Some(g);
    }
    let mut out: Vec<_> = Vec::new();
    let mut consumed = vec![false; parts.len()];
    for (gi, (_, first_idx)) in groups.iter().enumerate() {
        let members: Vec<usize> = (0..parts.len()).filter(|&i| group_of[i] == Some(gi)).collect();
        if members.len() <= 1 { continue; }
        let mut verts = Vec::new();
        let mut idxs = Vec::new();
        for &i in &members {
            let (v, ix, tf, _, _, _, _, _) = &parts[i];
            let base = verts.len() as u32;
            for vtx in v {
                let p = [
                    tf.cols[0][0]*vtx.position[0] + tf.cols[1][0]*vtx.position[1] + tf.cols[2][0]*vtx.position[2] + tf.cols[3][0],
                    tf.cols[0][1]*vtx.position[0] + tf.cols[1][1]*vtx.position[1] + tf.cols[2][1]*vtx.position[2] + tf.cols[3][1],
                    tf.cols[0][2]*vtx.position[0] + tf.cols[1][2]*vtx.position[1] + tf.cols[2][2]*vtx.position[2] + tf.cols[3][2],
                ];
                let n = [
                    tf.cols[0][0]*vtx.normal[0] + tf.cols[1][0]*vtx.normal[1] + tf.cols[2][0]*vtx.normal[2],
                    tf.cols[0][1]*vtx.normal[0] + tf.cols[1][1]*vtx.normal[1] + tf.cols[2][1]*vtx.normal[2],
                    tf.cols[0][2]*vtx.normal[0] + tf.cols[1][2]*vtx.normal[1] + tf.cols[2][2]*vtx.normal[2],
                ];
                verts.push(Vertex { position: p, normal: n, uv: vtx.uv });
            }
            idxs.extend(ix.iter().map(|&x| x + base));
            consumed[i] = true;
        }
        // 合并后 transform 为单位矩阵（已烘进顶点），材质取第一组的
        let (_, _, _, bcf, mf, rf, mat, _) = &parts[*first_idx];
        out.push((verts, idxs, Mat4::identity(), *bcf, *mf, *rf, mat.clone(), None));
    }
    // 未合并的 part 原样保留
    for (i, p) in parts.into_iter().enumerate() {
        if !consumed[i] { out.push(p); }
    }
    out
}

/// GPU 蒙皮资源（每个有骨骼动画的 mesh 一套）
#[allow(dead_code)] // 多数 buffer 只需保活（bind group 引用），不直接读取
struct GpuSkin {
    params_buffer: wgpu::Buffer,
    rest_buffer: wgpu::Buffer,
    joints_buffer: wgpu::Buffer,
    weights_buffer: wgpu::Buffer,
    joint_mats_buffer: wgpu::Buffer,
    bind_group: wgpu::BindGroup,
    pipeline: wgpu::ComputePipeline,
    joint_count: u32,
    vertex_count: u32,
    out_buffer: wgpu::Buffer, // compute 输出目标（与 mesh.vertex_buffer 同一 GPU 资源）
}

#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct SkinParams {
    joint_count: u32,
    vertex_count: u32,
    pad0: u32,
    pad1: u32,
}

#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct CullParams {
    planes: [[f32; 4]; 6],
    meta: [f32; 4],      // x=实例总数, y=容量, z=遮挡剔除开关, w=HZB 最大 mip
    view_proj: [[f32; 4]; 4],
    screen: [f32; 4],    // x=宽, y=高, z=深度 bias, w=帧号>0
}

#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct RenderParams {
    view_proj: [[f32; 4]; 4],
    bucket: [f32; 4], // x=bucket id, y=capacity
}

const GPU_BUCKETS: usize = 32; // 按几何内容 hash 分桶的最大数量（不同参数几何各占一桶）
const GPU_BUCKET_CAP: u32 = 4096; // 每桶最多实例数

fn make_post_uniforms(scene: &engine_scene::Scene, w: u32, h: u32) -> PostUniforms {
    PostUniforms {
        params: [scene.bloom_threshold, scene.bloom_intensity, scene.exposure, scene.tone_mapper as f32],
        // LUT 未指定时强制 intensity=0（dummy LUT 是纯白，采样会把画面刷白）
        texel: [1.0 / w as f32, 1.0 / h as f32, scene.agx_look as f32,
                if scene.lut_file.is_some() { scene.lut_intensity } else { 0.0 }],
        grade_a: [scene.color_slope[0], scene.color_slope[1], scene.color_slope[2], scene.color_saturation],
        grade_b: [scene.color_offset[0], scene.color_offset[1], scene.color_offset[2], scene.color_contrast],
        grade_c: [scene.color_power[0], scene.color_power[1], scene.color_power[2], scene.color_temperature],
    }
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
    // 视锥剔除用的局部包围盒（中心 + 半尺寸），从创建时顶点数据算出
    local_aabb_center: [f32; 3],
    local_aabb_half: [f32; 3],
    // 几何内容 hash（相同几何的实例可合入同一 GPU-driven bucket）
    geom_hash: u64,
    // 骨骼动画：模型数据缓存（每帧 CPU 蒙皮后写回 vertex_buffer）
    anim: Option<AnimState>,
}

struct AnimState {
    model: engine_gltf::Model,
    sub_index: usize,
    anim_index: usize,
    duration: f32,
    speed: f32,
    last_time: f32,
    // v6.2 动画混合树：第二动画 + 权重。None=单动画零开销。
    blend_index: Option<usize>,
    blend_duration: f32,
    blend_weight: f32,
    last_blend: f32,
}

/// 解码图片为 RGBA8：自动识别 KTX2/Basis Universal（glTF KTX2 贴图走这里）。
/// 检测 KTX2 magic 后转码为 RGBA32，其余格式仍走 image crate。
fn decode_image_rgba(bytes: &[u8], label: &str) -> Result<(u32, u32, Vec<u8>), String> {
    let is_ktx2 = bytes.len() >= 12 && bytes[0] == 0xAB && &bytes[1..4] == b"KTX";
    if is_ktx2 {
        let mut ktx = Ktx2Texture::from_memory(bytes)
            .map_err(|e| format!("KTX2 解析 {} 失败: {:?}", label, e))?;
        if ktx.needs_transcoding() {
            ktx.transcode_basis(TranscodeFormat::Rgba32)
                .map_err(|e| format!("KTX2 Basis 转码 {} 失败: {:?}", label, e))?;
        }
        let (w, h) = (ktx.width(), ktx.height());
        let data = ktx.get_image_data(0, 0, 0)
            .map_err(|e| format!("KTX2 取像素 {} 失败: {:?}", label, e))?
            .to_vec();
        return Ok((w, h, data));
    }
    let img = image::load_from_memory(bytes)
        .map_err(|e| format!("解码纹理 {} 失败: {}", label, e))?
        .to_rgba8();
    Ok((img.width(), img.height(), img.into_raw()))
}

/// 从内存字节加载为 wgpu 纹理（GLB 内嵌贴图走这里，不落地临时文件）
fn load_texture_bytes(device: &wgpu::Device, queue: &wgpu::Queue, bytes: &[u8], label: &str) -> Result<wgpu::Texture, String> {
    let (w, h, rgba) = decode_image_rgba(bytes, label)?;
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
        &rgba,
        wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(w * 4), rows_per_image: Some(h) },
        wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
    );
    Ok(texture)
}

/// 从图片文件加载为 wgpu 纹理（sRGB 色彩空间）
fn load_texture(device: &wgpu::Device, queue: &wgpu::Queue, path: &Path, label: &str) -> Result<wgpu::Texture, String> {
    let bytes = std::fs::read(path)
        .map_err(|e| format!("加载纹理 {} 失败: {}", path.display(), e))?;
    let (w, h, rgba) = decode_image_rgba(&bytes, label)?;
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
        &rgba,
        wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(bytes_per_row), rows_per_image: Some(h) },
        wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
    );
    Ok(texture)
}

/// 解析 Adobe .cube LUT 并创建 3D 纹理（Rgba8Unorm, N³）。
/// 数据顺序：r 最快、g 次之、b 最慢 —— 与 wgpu 3D 纹理 x/y/z 一致。
fn load_cube_lut(device: &wgpu::Device, queue: &wgpu::Queue, path: &Path) -> Result<wgpu::Texture, String> {
    let text = std::fs::read_to_string(path)
        .map_err(|e| format!("读取 LUT {} 失败: {}", path.display(), e))?;
    let mut size: u32 = 0;
    let mut values: Vec<[f32; 3]> = Vec::new();
    for line in text.lines() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') || line.starts_with("TITLE") { continue; }
        let parts: Vec<&str> = line.split_whitespace().collect();
        if parts.is_empty() { continue; }
        if parts[0] == "LUT_3D_SIZE" {
            size = parts.get(1).and_then(|s| s.parse().ok()).ok_or("LUT_3D_SIZE 无效")?;
        } else if parts[0] == "DOMAIN_MIN" || parts[0] == "DOMAIN_MAX" {
            continue; // 我们固定 [0,1] 域
        } else if parts.len() >= 3 {
            let r: f32 = parts[0].parse().map_err(|_| "LUT 数值无效")?;
            let g: f32 = parts[1].parse().map_err(|_| "LUT 数值无效")?;
            let b: f32 = parts[2].parse().map_err(|_| "LUT 数值无效")?;
            values.push([r, g, b]);
        }
    }
    if !(2..=64).contains(&size) { return Err("LUT_3D_SIZE 需在 2~64 之间".into()); }
    if values.len() != (size * size * size) as usize {
        return Err(format!("LUT 数据数量 {} ≠ {}³={}", values.len(), size, size * size * size));
    }
    let mut bytes = Vec::with_capacity(values.len() * 4);
    for v in values {
        bytes.extend_from_slice(&[
            (v[0].clamp(0.0, 1.0) * 255.0).round() as u8,
            (v[1].clamp(0.0, 1.0) * 255.0).round() as u8,
            (v[2].clamp(0.0, 1.0) * 255.0).round() as u8,
            255,
        ]);
    }
    let tex = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("Color Grading LUT"),
        size: wgpu::Extent3d { width: size, height: size, depth_or_array_layers: size },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D3,
        format: wgpu::TextureFormat::Rgba8Unorm,
        usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
        view_formats: &[],
    });
    queue.write_texture(
        wgpu::TexelCopyTextureInfo { texture: &tex, mip_level: 0, origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All },
        &bytes,
        wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(size * 4), rows_per_image: Some(size) },
        wgpu::Extent3d { width: size, height: size, depth_or_array_layers: size },
    );
    Ok(tex)
}

/// 为单个骨骼动画 mesh 创建 GPU 蒙皮资源。
/// rest 顶点 / joints / weights 从 AnimState 的 model 取（一次性上传），
/// compute 结果直接写回 mesh.vertex_buffer（需 STORAGE usage）。
fn create_gpu_skin(
    device: &wgpu::Device, queue: &wgpu::Queue, anim: &AnimState, out: &wgpu::Buffer,
) -> Option<GpuSkin> {
    let sub = anim.model.submeshes.get(anim.sub_index)?;
    if sub.skin.is_none() || sub.vertices.is_empty() { return None; }
    let joint_mats = engine_gltf::joint_matrices(&anim.model, sub, anim.anim_index, 0.0).ok()?;
    let joint_count = joint_mats.len().max(1) as u32;
    let vertex_count = sub.vertices.len() as u32;

    // rest 顶点：按 8 f32/顶点打包（与 WGSL array<f32> 布局严格一致）
    let mut rest_f32 = Vec::with_capacity(sub.vertices.len() * 8);
    for v in &sub.vertices {
        rest_f32.extend_from_slice(&v.position);
        rest_f32.extend_from_slice(&v.normal);
        rest_f32.extend_from_slice(&v.uv);
    }
    let rest_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("Skin Rest Vertices"), contents: bytemuck::cast_slice(&rest_f32),
        usage: wgpu::BufferUsages::STORAGE,
    });
    // joints：sub.joints 是 Vec<[u32;4]>，与 WGSL vec4<u32> 布局一致（16B）
    let joints_flat: Vec<u32> = sub.joints.iter().flat_map(|j| j.iter().copied()).collect();
    let joints_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("Skin Joints"),
        contents: if joints_flat.is_empty() { bytemuck::cast_slice(&[0u32; 4]) } else { bytemuck::cast_slice(&joints_flat) },
        usage: wgpu::BufferUsages::STORAGE,
    });
    let weights_flat: Vec<f32> = sub.weights.iter().flat_map(|w| w.iter().copied()).collect();
    let weights_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("Skin Weights"),
        contents: if weights_flat.is_empty() { bytemuck::cast_slice(&[1.0f32, 0.0, 0.0, 0.0]) } else { bytemuck::cast_slice(&weights_flat) },
        usage: wgpu::BufferUsages::STORAGE,
    });
    let joint_mats_buffer = device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("Skin Joint Matrices"),
        size: (joint_count as u64) * 64,
        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
        mapped_at_creation: false,
    });
    let params_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("Skin Params"),
        contents: bytemuck::bytes_of(&SkinParams { joint_count, vertex_count, pad0: 0, pad1: 0 }),
        usage: wgpu::BufferUsages::UNIFORM,
    });

    let module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("Skin Shader"), source: wgpu::ShaderSource::Wgsl(SKIN_SHADER.into()),
    });
    let bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: Some("Skin BGL"),
        entries: &[
            wgpu::BindGroupLayoutEntry { binding: 0, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Uniform, has_dynamic_offset: false, min_binding_size: None }, count: None },
            wgpu::BindGroupLayoutEntry { binding: 1, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Storage { read_only: true }, has_dynamic_offset: false, min_binding_size: None }, count: None },
            wgpu::BindGroupLayoutEntry { binding: 2, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Storage { read_only: true }, has_dynamic_offset: false, min_binding_size: None }, count: None },
            wgpu::BindGroupLayoutEntry { binding: 3, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Storage { read_only: true }, has_dynamic_offset: false, min_binding_size: None }, count: None },
            wgpu::BindGroupLayoutEntry { binding: 4, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Storage { read_only: true }, has_dynamic_offset: false, min_binding_size: None }, count: None },
            wgpu::BindGroupLayoutEntry { binding: 5, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Storage { read_only: false }, has_dynamic_offset: false, min_binding_size: None }, count: None },
        ],
    });
    let bind_group = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("Skin BG"), layout: &bgl,
        entries: &[
            wgpu::BindGroupEntry { binding: 0, resource: params_buffer.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 1, resource: rest_buffer.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 2, resource: joints_buffer.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 3, resource: weights_buffer.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 4, resource: joint_mats_buffer.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 5, resource: out.as_entire_binding() },
        ],
    });
    let layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: Some("Skin Layout"), bind_group_layouts: &[Some(&bgl)], immediate_size: 0,
    });
    let pipeline = device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
        label: Some("Skin Pipeline"), layout: Some(&layout), module: &module,
        entry_point: Some("cs_skin"), compilation_options: Default::default(), cache: None,
    });
    // 初始化 joint 矩阵（第一帧前）
    let mats_flat: Vec<f32> = joint_mats.iter().flat_map(|m| m.cols.iter().flatten().copied()).collect();
    queue.write_buffer(&joint_mats_buffer, 0, bytemuck::cast_slice(&mats_flat));

    Some(GpuSkin { params_buffer, rest_buffer, joints_buffer, weights_buffer,
        joint_mats_buffer, bind_group, pipeline, joint_count, vertex_count, out_buffer: out.clone() })
}

/// 创建 base-color texture array（layer 0 = 白色）。
/// GPU-driven 用 array layer 索引替代逐 mesh bind group，让有纹理网格也能合批。
fn create_gpu_texture_array(device: &wgpu::Device, queue: &wgpu::Queue, paths: &[String], size: u32) -> wgpu::Texture {
    let tex_size: u32 = size; // 按平台能力裁剪（M 系列 1024，低端 256）
    let tex = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("GPU BaseColor Array"),
        size: wgpu::Extent3d { width: tex_size, height: tex_size, depth_or_array_layers: paths.len() as u32 },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Rgba8UnormSrgb,
        usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
        view_formats: &[],
    });
    for (layer, path) in paths.iter().enumerate() {
        let rgba = if path.is_empty() {
            vec![255u8; (tex_size * tex_size * 4) as usize]
        } else {
            let raw = std::fs::read(path).map_err(|e| format!("读取纹理 {} 失败: {}", path, e)).ok();
            match raw.and_then(|b| decode_image_rgba(&b, path).ok()) {
                Some((iw, ih, data)) => {
                    let img = image::RgbaImage::from_raw(iw, ih, data)
                        .ok_or_else(|| format!("纹理 {} 尺寸不匹配", path)).unwrap();
                    image::DynamicImage::ImageRgba8(img)
                        .resize_exact(tex_size, tex_size, image::imageops::FilterType::Triangle)
                        .to_rgba8().into_raw()
                }
                None => {
                    eprintln!("GPU texture array 加载失败 {}（用白色）", path);
                    vec![255u8; (tex_size * tex_size * 4) as usize]
                }
            }
        };
        queue.write_texture(
            wgpu::TexelCopyTextureInfo { texture: &tex, mip_level: 0,
                origin: wgpu::Origin3d { x: 0, y: 0, z: layer as u32 }, aspect: wgpu::TextureAspect::All },
            &rgba,
            wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(tex_size * 4), rows_per_image: Some(tex_size) },
            wgpu::Extent3d { width: tex_size, height: tex_size, depth_or_array_layers: 1 },
        );
    }
    tex
}

/// 顶点几何内容 hash（FNV-1a）：相同形状+参数的几何得到相同 hash，可合入同一实例 bucket
fn geometry_hash(v: &[Vertex], idx: &[u32]) -> u64 {
    let mut h: u64 = 0xcbf29ce484222325;
    for vtx in v {
        for val in vtx.position.iter().chain(vtx.normal.iter()) {
            let bits = val.to_bits();
            for byte in bits.to_le_bytes() {
                h ^= byte as u64;
                h = h.wrapping_mul(0x100000001b3);
            }
        }
    }
    for &i in idx {
        h ^= i as u64;
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}

/// 把局部 AABB 经 model 矩阵变换为世界 AABB（取 8 角点，保守）
fn world_aabb(model: &Mat4, center: [f32; 3], half: [f32; 3]) -> ([f32; 3], [f32; 3]) {
    let mut lo = [f32::INFINITY; 3];
    let mut hi = [f32::NEG_INFINITY; 3];
    for ix in 0..2 {
        for iy in 0..2 {
            for iz in 0..2 {
                let p = [
                    center[0] + if ix == 0 { -half[0] } else { half[0] },
                    center[1] + if iy == 0 { -half[1] } else { half[1] },
                    center[2] + if iz == 0 { -half[2] } else { half[2] },
                ];
                // 列主序：world = M * p，分量 r = Σ cols[k][r]*p[k] + cols[3][r]
                let w = [
                    model.cols[0][0]*p[0] + model.cols[1][0]*p[1] + model.cols[2][0]*p[2] + model.cols[3][0],
                    model.cols[0][1]*p[0] + model.cols[1][1]*p[1] + model.cols[2][1]*p[2] + model.cols[3][1],
                    model.cols[0][2]*p[0] + model.cols[1][2]*p[1] + model.cols[2][2]*p[2] + model.cols[3][2],
                ];
                for k in 0..3 { lo[k] = lo[k].min(w[k]); hi[k] = hi[k].max(w[k]); }
            }
        }
    }
    ([(lo[0]+hi[0])*0.5, (lo[1]+hi[1])*0.5, (lo[2]+hi[2])*0.5],
     [(hi[0]-lo[0])*0.5, (hi[1]-lo[1])*0.5, (hi[2]-lo[2])*0.5])
}

/// 1³ dummy LUT（未启用 LUT 的 pass 绑定；shader 里 intensity=0 不采样它）
fn identity_lut_texture(device: &wgpu::Device, queue: &wgpu::Queue) -> wgpu::Texture {
    let tex = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("Identity LUT"),
        size: wgpu::Extent3d { width: 1, height: 1, depth_or_array_layers: 1 },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D3,
        format: wgpu::TextureFormat::Rgba8Unorm,
        usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
        view_formats: &[],
    });
    queue.write_texture(
        wgpu::TexelCopyTextureInfo { texture: &tex, mip_level: 0, origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All },
        &[255, 255, 255, 255],
        wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(4), rows_per_image: Some(1) },
        wgpu::Extent3d { width: 1, height: 1, depth_or_array_layers: 1 },
    );
    tex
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
    /// 自由相机模式：Some(eye) 时 eye() 直接返回绝对位置，忽略球坐标。
    /// 巨构场景需要俯冲/穿越/拉升，不能简化成绕一个点转。
    pub free_eye: Option<Vec3>,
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
            free_eye: None,
        }
    }
    /// 场景带 camera.path 时按 time 求值运镜；否则退回静态相机。
    /// v1.2 优先级：VM 运行时 camera.position/look_at > camera.path 自由路径 > camera.path 轨道 > 静态。
    /// 全部关键帧带 position+look_at → 自由相机（巨构专用）；否则旧轨道。
    pub fn from_scene_at(scene: &Scene, time: f32) -> Self {
        // v1.2：VM 运行时写的绝对相机（逐帧穿越）——最高优先级，覆盖所有编译期运镜
        if let (Some(eye), Some(target)) = (scene.runtime_eye, scene.runtime_target) {
            return Self {
                yaw: 0.0, pitch: 0.0,
                distance: scene.camera_distance.max(1.0),
                target: Vec3::new(target[0], target[1], target[2]),
                fov: scene.fov,
                free_eye: Some(Vec3::new(eye[0], eye[1], eye[2])),
            };
        }
        if let Some((eye, target, fov)) = scene.sample_free_camera_path(time) {
            Self {
                yaw: 0.0, pitch: 0.0,
                distance: scene.camera_distance.max(1.0),
                target: Vec3::new(target[0], target[1], target[2]),
                fov,
                free_eye: Some(Vec3::new(eye[0], eye[1], eye[2])),
            }
        } else if let Some((yaw, distance, height, target_y, fov)) = scene.sample_camera_path(time) {
            let pitch = (height / distance.max(0.01)).atan().clamp(0.05, 1.2);
            Self {
                yaw: yaw.to_radians(), pitch, distance,
                target: Vec3::new(0.0, target_y, 0.0), fov,
                free_eye: None,
            }
        } else {
            Self::from_scene(scene)
        }
    }
    pub fn reset(&mut self, scene: &Scene) {
        *self = Self::from_scene(scene);
    }
    fn eye(&self) -> Vec3 {
        // 自由相机：绝对位置直接返回（巨构穿越/拉升镜头）
        if let Some(e) = self.free_eye { return e; }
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
    // v4.0 RT 阴影 visibility（R8Unorm，ray query pass 写，Lighting 读）
    rt_shadow_view: wgpu::TextureView,
    // Transient 纹理池（借鉴 UE RDG transient aliasing）：
    // 链式 pass 生命周期不重叠，3 张轮换覆盖全部中间结果（SSGI composite 需
    // 同时读 current + 降噪间接光，故至少 3 张）。
    // 原 8 张独立纹理（ssr/ssgi_raw/ssgi_denoise/ssgi/glass/fog/motion_blur/dof）由此替代。
    chain_views: [wgpu::TextureView; 3],  // view 持有 texture 引用，无需单独存 Texture
    taa_view: wgpu::TextureView,          // TAA 输出（供 bloom 读）
    taa_texture: wgpu::Texture,
    history_textures: [wgpu::Texture; 2],
    history_views: [wgpu::TextureView; 2], // 与 history_textures 对应的 view（PostChain 动态绑定用）
    // 链式 pass 的 bind group 全部由 PostChain::make_chain_bg 运行时创建，不预创建
    lum_view: wgpu::TextureView,          // 1x1 平均亮度
    exposure_views: [wgpu::TextureView; 2], // 1x1 曝光 ping-pong
    exposure_textures: [wgpu::Texture; 2],
    exposure_current_texture: wgpu::Texture,
    exposure_bg_lum: wgpu::BindGroup,     // 亮度 pass：src=taa_view
    exposure_bg_adapt: [wgpu::BindGroup; 2], // 自适应 pass：src=lum, prev=exposure[1-i]
    ssao_bg: wgpu::BindGroup,
    lighting_bg: wgpu::BindGroup,
    bright_bg: wgpu::BindGroup,
    blur_v_bg: wgpu::BindGroup,
    composite_bg: wgpu::BindGroup,
    // FXAA：LDR 中间目标 + bind group（composite → ldr → fxaa → final）
    ldr_view: wgpu::TextureView,
    fxaa_bg: wgpu::BindGroup,
}

impl Targets {
    fn taa_texture(&self) -> &wgpu::Texture { &self.taa_texture }
    fn history_texture(&self, slot: usize) -> &wgpu::Texture { &self.history_textures[slot] }
    fn exposure_views_texture(&self, slot: usize) -> &wgpu::Texture { &self.exposure_textures[slot] }
}

/// v8.0 HUD 资源：懒加载，scene 无 hud 时始终 None（零开销）。
struct HudRes {
    texture: wgpu::Texture,
    view: wgpu::TextureView,
    bind_group: wgpu::BindGroup,
    pipeline: wgpu::RenderPipeline,
    width: u32,
    height: u32,
}

pub struct Renderer {
    /// v9.1: Renderer::new 总耗时（ms）。shader 创建散布在 2000 行函数体各处，
    /// 强行按代码段拆分会撒谎——这里只记真实可测的构造总耗时。
    /// 更细的分段（adapter / device / renderer / 首帧）由调用方测，见 startup_profile.rs。
    creation_ms: f64,
    hud: Option<HudRes>,
    hud_format: wgpu::TextureFormat,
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
    // CSM（新增独立路径，原单张 shadow map 不动）：texture_2d_array 每层一个级联
    #[allow(dead_code)] // 保活：layer/full views 引用它
    csm_texture: wgpu::Texture,
    csm_layer_views: Vec<wgpu::TextureView>, // 每层单独 D2 view（render attachment）
    csm_full_view: wgpu::TextureView,        // D2Array view（lighting shader 采样）
    csm_uniform_buffer: wgpu::Buffer,        // 每 mesh 一个 slot：近景级联 VP
    csm_shadow_bg: wgpu::BindGroup,
    csm_vp_near: Mat4,
    // HDRI 环境贴图（equirectangular LDR）：天空 + 金属反射的真实内容来源
    _env_texture: wgpu::Texture,
    env_view: wgpu::TextureView,
    env_strength: f32,
    use_env: bool,
    linear_sampler: wgpu::Sampler,
    meshes: Vec<Mesh>,
    // v4.0 硬件光追（ray query）：静态场景 BLAS/TLAS。feature 不支持或构建失败时为 None。
    ray_scene: Option<engine_raytracing::RayScene>,
    rt_shadow_uniform: wgpu::Buffer,
    // v4.5 贴花
    decal_buffer: wgpu::Buffer,
    decal_count_buffer: wgpu::Buffer,
    rt_shadow_pipeline: Option<wgpu::RenderPipeline>,
    rt_shadow_bgl: Option<wgpu::BindGroupLayout>,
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
    blur_v_pipeline: wgpu::RenderPipeline,
    composite_pipeline: wgpu::RenderPipeline,
    fxaa_pipeline: wgpu::RenderPipeline,
    fxaa_buffer: wgpu::Buffer,  // 复用 post_bgl（FXAA shader 只用前 3 个 binding）
    lut_view: wgpu::TextureView,
    identity_lut_view: wgpu::TextureView,
    // HZB 深度金字塔（调试/后续遮挡剔除用）
    #[allow(dead_code)] // 保活：cull bind group 引用
    hzb_full_view: wgpu::TextureView, // HZB 全 mip 链 view（遮挡剔除读）
    hzb_levels: u32,
    hzb_views: Vec<wgpu::TextureView>,
    hzb_bg_depth: wgpu::BindGroup,
    hzb_bg_down: Vec<wgpu::BindGroup>,
    hzb_pipeline_depth: wgpu::RenderPipeline,
    hzb_pipeline_down: wgpu::RenderPipeline,
    hzb_debug_pipeline: wgpu::RenderPipeline,
    hzb_debug_bg: wgpu::BindGroup,
    // 视锥剔除用的当前帧矩阵（update_uniforms 里同步更新）
    cull_camera_vp: Mat4,
    cull_light_vp: Mat4,
    cull_visible: Vec<bool>,      // 每 mesh 是否在相机视锥内
    cull_visible_shadow: Vec<bool>, // 每 mesh 是否在光源视锥内
    last_culled: usize,   // 上一帧可见 mesh 数（诊断用）
    // ── GPU-driven：可实例化的程序化 mesh ──
    gpu_mesh_indices: Vec<usize>,       // 纳入 GPU-driven 的 mesh 索引（对应 instance buffer 顺序）
    gpu_bucket_of: Vec<u32>,            // 每个实例所属 bucket
    gpu_tex_layer: Vec<u32>,            // 每个实例的 base color texture array layer（0=无纹理）
    gpu_instance_buffer: wgpu::Buffer,
    #[allow(dead_code)] // 保活：bind group 引用
    gpu_visible_buffer: wgpu::Buffer,
    gpu_args_buffer: wgpu::Buffer,
    gpu_cull_uniform: wgpu::Buffer,
    gpu_cull_bg: wgpu::BindGroup,
    gpu_cull_pipeline: wgpu::ComputePipeline,
    gpu_render_pipeline: wgpu::RenderPipeline,
    gpu_render_uniform: wgpu::Buffer,
    gpu_render_bg: wgpu::BindGroup,
    gpu_shape_geometry: Vec<Option<(wgpu::Buffer, wgpu::Buffer, u32)>>, // 每 bucket 的共享几何
    gpu_enabled: bool,
    // GPU 骨骼蒙皮：每 mesh 一套（None = 无动画或资源创建失败，回退 CPU 蒙皮）
    gpu_skins: Vec<Option<GpuSkin>>,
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
    // Clustered Lighting：光源 storage buffer + 3D 簇索引纹理
    gpu_light_buffer: wgpu::Buffer,
    cluster_texture: wgpu::Texture,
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
    profiler: Option<engine_profiler::GpuProfiler>,
}

/// 实体世界矩阵 = T * nodeTransform * R * S。
/// 关键：缩放必须在旋转**之前**作用于顶点（矩阵里 S 右乘）。旧版写成 T*S*R，
/// 非均匀缩放的斜梁会先被旋转再按世界轴拉伸，结果被拉成竖直尖刺。
pub(crate) fn entity_model_matrix(e: &engine_scene::Entity, node: &Mat4, time: f32) -> Mat4 {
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
        let rz = Mat4::rotate_z(e.rotation[2].to_radians());
        rot = rot.multiply(&rz.multiply(&ry.multiply(&rx)));
    }
    m = m.multiply(&rot);

    let radius_scale = if e.shape == "sphere" && e.model.is_none() { e.radius } else { 1.0 };
    let mut scale = Mat4::identity();
    scale.cols[0] = [e.scale[0] * radius_scale, 0.0, 0.0, 0.0];
    scale.cols[1] = [0.0, e.scale[1] * radius_scale, 0.0, 0.0];
    scale.cols[2] = [0.0, 0.0, e.scale[2] * radius_scale, 0.0];
    m.multiply(&scale)
}

/// 链式后处理 pass 的种类（借鉴 UE RDG：pass 声明化，运行时按需重连）
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum ChainPass {
    Ssr,
    SsgiRaw,
    SsgiAtrous,
    SsgiComposite,
    Glass,
    Fog,
    MotionBlur,
    Dof,
    Taa,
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
    pub async fn new(device: wgpu::Device, queue: wgpu::Queue, scene: Scene, width: u32, height: u32,
                     final_format: wgpu::TextureFormat, caps: &engine_capabilities::GpuCapabilities) -> Self {
        let startup_t0 = std::time::Instant::now();  // v9.1: 构造总耗时起点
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
        let fxaa_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("FXAA Shader"), source: wgpu::ShaderSource::Wgsl(FXAA_SHADER.into()),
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
        // v4.0 RT 阴影诊断 uniform（pipeline/BGL 在 ray_scene 构建之后创建）
        let rt_shadow_uniform = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("RT Shadow Uniform"),
            size: std::mem::size_of::<RtShadowUniforms>() as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        // v4.5 贴花：storage buffer（32 × 64B）+ 数量 uniform（16B）。
        let decal_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("Decal Storage"),
            size: (32 * 64) as u64,
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let decal_count_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("Decal Count"),
            size: 16,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        // 无贴花时绑定 1 项全 0（count=0），shader 循环不执行。
        queue.write_buffer(&decal_count_buffer, 0, &[0u8; 16]);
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
                // binding 5: 3D Color Grading LUT（三线性采样；未使用的 pass 绑 1³ identity）
                wgpu::BindGroupLayoutEntry {
                    binding: 5,
                    visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D3,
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
                // binding 10: 光源 storage buffer（每光源 2 个 vec4）
                wgpu::BindGroupLayoutEntry {
                    binding: 10, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Storage { read_only: true },
                        has_dynamic_offset: false, min_binding_size: None }, count: None,
                },
                // binding 11: 3D 簇索引表（r32uint，textureLoad）
                wgpu::BindGroupLayoutEntry {
                    binding: 11, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Uint,
                        view_dimension: wgpu::TextureViewDimension::D3, multisampled: false,
                    }, count: None,
                },
                // binding 12: CSM shadow array（每层一个级联）
                wgpu::BindGroupLayoutEntry {
                    binding: 12, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Depth,
                        view_dimension: wgpu::TextureViewDimension::D2Array, multisampled: false,
                    }, count: None,
                },
                // binding 13: v4.0 RT visibility（R8Unorm，textureLoad 读）
                wgpu::BindGroupLayoutEntry {
                    binding: 13, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture {
                        sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false,
                    }, count: None,
                },
                // binding 14: v4.5 贴花 storage buffer（最多 32 项 × 64 bytes）
                wgpu::BindGroupLayoutEntry {
                    binding: 14, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Storage { read_only: true },
                        has_dynamic_offset: false, min_binding_size: None }, count: None,
                },
                // binding 15: 贴花数量 uniform（vec4<u32>，x=count）
                wgpu::BindGroupLayoutEntry {
                    binding: 15, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false, min_binding_size: None }, count: None,
                },
            ],
        });

        // Clustered Lighting 资源：光源 storage buffer + 3D 簇索引纹理
        let gpu_light_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("Clustered Lights"),
            size: (engine_clusters::MAX_LIGHTS as u64) * 32,
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let cluster_tex_w = engine_clusters::CLUSTER_X * engine_clusters::MAX_PER_CLUSTER;
        let cluster_texture = device.create_texture(&wgpu::TextureDescriptor {
            label: Some("Cluster Light Table"),
            size: wgpu::Extent3d { width: cluster_tex_w, height: engine_clusters::CLUSTER_Y, depth_or_array_layers: engine_clusters::CLUSTER_Z },
            mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D3,
            format: wgpu::TextureFormat::R32Uint,
            usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
            view_formats: &[],
        });
        // 初始化簇表全 0（计数=0）
        {
            let zero = vec![0u32; (cluster_tex_w * engine_clusters::CLUSTER_Y * engine_clusters::CLUSTER_Z) as usize];
            queue.write_texture(
                wgpu::TexelCopyTextureInfo { texture: &cluster_texture, mip_level: 0,
                    origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All },
                bytemuck::cast_slice(&zero),
                wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(cluster_tex_w * 4),
                    rows_per_image: Some(engine_clusters::CLUSTER_Y) },
                wgpu::Extent3d { width: cluster_tex_w, height: engine_clusters::CLUSTER_Y,
                    depth_or_array_layers: engine_clusters::CLUSTER_Z },
            );
        }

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
        // Bright + BlurH 合并为单 pass（省一次全屏 pass 切换）；fs_bright_blur_h 读 taa 直接输出水平模糊结果
        let bright_pipeline = make_post("Bright+BlurH Pass", "fs_bright_blur_h", hdr_format);
        let blur_v_pipeline = make_post("Blur V Pass", "fs_blur_v", hdr_format);
        let composite_pipeline = make_post("Composite Pass", "fs_composite", ldr_format);
        // FXAA：复用 Post 布局（shader 只声明 binding 0/1/2），输出 LDR 格式
        let fxaa_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("FXAA Pipeline"),
            layout: Some(&post_pipeline_layout),
            vertex: wgpu::VertexState {
                module: &fxaa_module, entry_point: Some("vs_fullscreen"),
                buffers: &[], compilation_options: Default::default(),
            },
            fragment: Some(wgpu::FragmentState {
                module: &fxaa_module, entry_point: Some("fs_fxaa"),
                targets: &[Some(wgpu::ColorTargetState {
                    format: ldr_format, blend: None, write_mask: wgpu::ColorWrites::ALL,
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
        let fxaa_uniforms = FxaaUniforms {
            rcp_frame: [1.0 / width as f32, 1.0 / height as f32, 0.0, 0.0],
            params: [0.75, 0.166, 0.0833, 0.0],  // UE FXAA_PRESET=3
        };
        let fxaa_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("FXAA Uniform"), contents: bytemuck::bytes_of(&fxaa_uniforms),
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
        });

        // ── HZB 深度金字塔（UE FHZBOcclusionTester 对应物）──
        let hzb_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("HZB Shader"), source: wgpu::ShaderSource::Wgsl(HZB_SHADER.into()),
        });
        let hzb_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("HZB BGL"),
            entries: &[
                wgpu::BindGroupLayoutEntry {
                    binding: 1, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture { sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false }, count: None,
                },
                wgpu::BindGroupLayoutEntry {
                    binding: 2, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture { sample_type: wgpu::TextureSampleType::Depth,
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false }, count: None,
                },
            ],
        });
        let hzb_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("HZB Layout"), bind_group_layouts: &[Some(&hzb_bgl)], immediate_size: 0,
        });
        let make_hzb_pipeline = |label: &str, entry: &str| {
            device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
                label: Some(label), layout: Some(&hzb_layout),
                vertex: wgpu::VertexState { module: &hzb_module, entry_point: Some("vs_fullscreen"),
                    buffers: &[], compilation_options: Default::default() },
                fragment: Some(wgpu::FragmentState { module: &hzb_module, entry_point: Some(entry),
                    targets: &[Some(wgpu::ColorTargetState { format: wgpu::TextureFormat::R32Float,
                        blend: None, write_mask: wgpu::ColorWrites::ALL })],
                    compilation_options: Default::default() }),
                primitive: wgpu::PrimitiveState { topology: wgpu::PrimitiveTopology::TriangleList,
                    cull_mode: None, ..Default::default() },
                depth_stencil: None,
                multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
                multiview_mask: None, cache: None,
            })
        };
        let hzb_pipeline_depth = make_hzb_pipeline("HZB From Depth", "fs_from_depth");
        let hzb_pipeline_down = make_hzb_pipeline("HZB Downsample", "fs_downsample");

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
        // CSM：texture_2d_array，每层独立 depth attachment（非 atlas，避免半边映射串采样）
        let csm_texture = device.create_texture(&wgpu::TextureDescriptor {
            label: Some("CSM Shadow Array"),
            size: wgpu::Extent3d { width: SHADOW_SIZE, height: SHADOW_SIZE, depth_or_array_layers: CSM_LAYERS },
            mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::Depth32Float,
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::TEXTURE_BINDING,
            view_formats: &[],
        });
        let csm_layer_views: Vec<wgpu::TextureView> = (0..CSM_LAYERS).map(|layer| {
            csm_texture.create_view(&wgpu::TextureViewDescriptor {
                label: Some(&format!("CSM Layer {}", layer)),
                dimension: Some(wgpu::TextureViewDimension::D2),
                base_array_layer: layer, array_layer_count: Some(1), ..Default::default()
            })
        }).collect();
        let csm_full_view = csm_texture.create_view(&wgpu::TextureViewDescriptor {
            label: Some("CSM Full Array"), dimension: Some(wgpu::TextureViewDimension::D2Array),
            ..Default::default()
        });
        let csm_uniform_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("CSM Near VP Buffer"),
            size: (UNIFORM_STRIDE * MAX_DRAWS) as u64,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let csm_shadow_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("CSM Shadow BG"), layout: &shadow_bgl,
            entries: &[wgpu::BindGroupEntry {
                binding: 0,
                resource: wgpu::BindingResource::Buffer(wgpu::BufferBinding {
                    buffer: &csm_uniform_buffer, offset: 0,
                    size: Some(std::num::NonZeroU64::new(std::mem::size_of::<Uniforms>() as u64).unwrap()),
                }),
            }],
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
        // v4.0 RT：在 mesh 构建时顺手收集静态几何的世界空间副本（供 BLAS 用）。
        // 只收无动画的 mesh——动画顶点每帧变，BLAS 不重建就会给出错误阴影。
        let rt_supported = device.features().contains(wgpu::Features::EXPERIMENTAL_RAY_QUERY)
            && std::env::var_os("AGX_NO_RT").is_none();
        let mut rt_geoms: Vec<(Vec<[f32; 3]>, Vec<u32>, [f32; 12], u32)> = Vec::new();

        // 一个场景实体可能展开为多个 GPU mesh（glTF 多 primitive / 节点层级）。
        // 每个 mesh 独占 uniform slot，绘制时按 mesh 索引取 slot。
        let meshes: Vec<Mesh> = scene.entities.iter().enumerate().flat_map(|(entity_index, e)| {
            // 每个 part = (顶点, 索引, 节点变换, glTF 材质因子, 动画状态)
            let parts: Vec<(Vec<Vertex>, Vec<u32>, Mat4, [f32; 4], f32, f32, Option<engine_gltf::ModelMaterial>, Option<AnimState>)> =
                if let Some(model_path) = &e.model {
                    match engine_gltf::load_model(Path::new(model_path)) {
                        Ok(m) => {
                            let total: usize = m.submeshes.iter().map(|s| s.indices.len() / 3).sum();
                            let verts: usize = m.submeshes.iter().map(|s| s.vertices.len()).sum();
                            println!("加载 glTF 模型 {}: {} submesh / {} 顶点 / {} 三角形{}",
                                m.name, m.submeshes.len(), verts, total,
                                if m.is_skinned { " [骨骼动画]" } else { "" });
                            let skinned = m.is_skinned;
                            let animations = m.animations.clone();
                            let model_for_anim = m.clone(); // into_iter 会消耗 m，动画需保留完整模型
                            let parts = m.submeshes.into_iter().enumerate()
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
                                            blend_index: e.animation_blend_to.as_ref()
                                                .and_then(|n| animations.iter().position(|a| &a.name == n)),
                                            blend_duration: e.animation_blend_to.as_ref()
                                                .and_then(|n| animations.iter().find(|a| &a.name == n))
                                                .map(|a| a.duration).unwrap_or(0.0),
                                            blend_weight: e.animation_blend, last_blend: -1.0,
                                        })
                                    } else { None };
                                    (sm.vertices, sm.indices, transform,
                                     mat.base_color_factor, mat.metallic_factor, mat.roughness_factor,
                                     Some(mat), anim)
                                }).collect::<Vec<_>>();
                            // 多 submesh 合批：同材质 primitive 合并，减少 draw call
                            let merged = if scene.merge_submeshes { merge_submesh_parts(parts) } else { parts };
                            merged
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

            // v4.0 RT：烘世界空间顶点到 BLAS。静态 + 非皮肤 mesh 才收。
            if rt_supported {
                for (v, idx, node, _, _, _, _, anim) in &parts {
                    if anim.is_some() || idx.is_empty() || v.is_empty() { continue; }
                    let world = entity_model_matrix(e, node, 0.0);
                    // 列主序 Mat4 × [x,y,z,1]：逐列累加（w 恒 1，无透视）。
                    let wp: Vec<[f32; 3]> = v.iter().map(|vt| {
                        let p = vt.position;
                        let mut out = [world.cols[3][0], world.cols[3][1], world.cols[3][2]];
                        for k in 0..3 {
                            out[0] += world.cols[k][0] * p[k];
                            out[1] += world.cols[k][1] * p[k];
                            out[2] += world.cols[k][2] * p[k];
                        }
                        out
                    }).collect();
                    // [f32;12] 是 3x4 行主序变换；BLAS 顶点已是世界空间，用单位变换。
                    let ident = [1.0,0.0,0.0,0.0, 0.0,1.0,0.0,0.0, 0.0,0.0,1.0,0.0];
                    rt_geoms.push((wp, idx.clone(), ident, entity_index as u32));
                }
            }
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
                        usage: wgpu::BufferUsages::VERTEX | wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::STORAGE,
                    }),
                    index_buffer: device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                        label: Some("Index Buffer"), contents: bytemuck::cast_slice(&idx), usage: wgpu::BufferUsages::INDEX,
                    }),
                    index_count: idx.len() as u32,
                    pbr_bind_group: bg, _textures: textures, use_textures: use_tex,
                    model_transform, entity_index, base_color_factor: bcf,
                    metallic_factor: mf, roughness_factor: rf, anim,
                    local_aabb_center: {
                        if v.is_empty() { [0.0; 3] } else {
                            let mut lo = v[0].position;
                            let mut hi = v[0].position;
                            for vtx in &v {
                                for k in 0..3 {
                                    lo[k] = lo[k].min(vtx.position[k]);
                                    hi[k] = hi[k].max(vtx.position[k]);
                                }
                            }
                            [(lo[0]+hi[0])*0.5, (lo[1]+hi[1])*0.5, (lo[2]+hi[2])*0.5]
                        }
                    },
                    local_aabb_half: {
                        if v.is_empty() { [0.0; 3] } else {
                            let mut lo = v[0].position;
                            let mut hi = v[0].position;
                            for vtx in &v {
                                for k in 0..3 {
                                    lo[k] = lo[k].min(vtx.position[k]);
                                    hi[k] = hi[k].max(vtx.position[k]);
                                }
                            }
                            [(hi[0]-lo[0])*0.5, (hi[1]-lo[1])*0.5, (hi[2]-lo[2])*0.5]
                        }
                    },
                    geom_hash: geometry_hash(&v, &idx),
                })
            }).collect::<Vec<_>>()
        }).collect();

        // v4.0 RT：构建静态场景加速结构。失败只禁用 RT，不影响传统渲染链。
        let ray_scene = if rt_supported && !rt_geoms.is_empty() {
            match engine_raytracing::RayScene::build(&device, &queue, &rt_geoms) {
                Ok(rs) => Some(rs),
                Err(e) => { eprintln!("RT 加速结构构建失败，回退传统阴影: {}", e); None }
            }
        } else { None };

        // v4.0 RT 阴影诊断 pass：有 AS 才创建。只有 scene.rt_shadow_debug=true 时执行。
        let (rt_shadow_bgl, rt_shadow_pipeline) = if let Some(rs) = &ray_scene {
            let rt_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
                label: Some("RT Shadow Shader"), source: wgpu::ShaderSource::Wgsl(RT_SHADOW_SHADER.into()),
            });
            let bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
                label: Some("RT Shadow BGL"),
                entries: &[
                    wgpu::BindGroupLayoutEntry { binding: 0,
                        visibility: wgpu::ShaderStages::FRAGMENT,
                        ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Uniform,
                            has_dynamic_offset: false, min_binding_size: None }, count: None },
                    wgpu::BindGroupLayoutEntry { binding: 1,
                        visibility: wgpu::ShaderStages::FRAGMENT,
                        ty: wgpu::BindingType::Texture { sample_type: wgpu::TextureSampleType::Depth,
                            view_dimension: wgpu::TextureViewDimension::D2, multisampled: false }, count: None },
                    wgpu::BindGroupLayoutEntry { binding: 2,
                        visibility: wgpu::ShaderStages::FRAGMENT,
                        ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering), count: None },
                ],
            });
            let layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
                label: Some("RT Shadow Layout"), bind_group_layouts: &[Some(&bgl), Some(rs.bind_group_layout())],
                immediate_size: 0,
            });
            let pipe = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
                label: Some("RT Shadow Pipeline"), layout: Some(&layout),
                vertex: wgpu::VertexState { module: &rt_module, entry_point: Some("vs_main"),
                    buffers: &[], compilation_options: Default::default() },
                fragment: Some(wgpu::FragmentState { module: &rt_module, entry_point: Some("fs_main"),
                    targets: &[Some(wgpu::ColorTargetState { format: wgpu::TextureFormat::R8Unorm,
                        blend: None, write_mask: wgpu::ColorWrites::ALL })],
                    compilation_options: Default::default() }),
                primitive: wgpu::PrimitiveState { topology: wgpu::PrimitiveTopology::TriangleList,
                    ..Default::default() },
                depth_stencil: None, multisample: wgpu::MultisampleState::default(),
                multiview_mask: None, cache: None,
            });
            (Some(bgl), Some(pipe))
        } else { (None, None) };

        // ── GPU 骨骼蒙皮：为有动画的 mesh 创建 compute 资源（失败则回退 CPU 蒙皮）──
        let gpu_skins: Vec<Option<GpuSkin>> = if caps.gpu_driven && scene.gpu_skinning {
            meshes.iter().map(|mesh| match &mesh.anim {
                Some(a) => create_gpu_skin(&device, &queue, a, &mesh.vertex_buffer),
                None => None,
            }).collect()
        } else { (0..meshes.len()).map(|_| None).collect() };
        let gpu_skin_count = gpu_skins.iter().filter(|s| s.is_some()).count();
        if gpu_skin_count > 0 { println!("GPU_SKIN: {} 个 mesh 走 GPU 蒙皮", gpu_skin_count); }

        // ── GPU-driven：收集所有程序化 mesh（含 base-color 纹理），按几何内容分桶 ──
        // 同 shape 不同参数几何不同，必须用内容 hash 区分；纹理打包进 texture_2d_array（layer 0 = 白色）
        let mut gpu_mesh_indices: Vec<usize> = Vec::new();
        let mut gpu_bucket_of: Vec<u32> = Vec::new();
        let mut gpu_tex_layer: Vec<u32> = Vec::new();
        let mut bucket_hashes: Vec<u64> = Vec::new();
        let mut tex_paths: Vec<String> = vec![String::new()]; // layer 0 = 白色 dummy
        for (i, mesh) in meshes.iter().enumerate() {
            let e = &scene.entities[mesh.entity_index];
            if e.model.is_none() && mesh.anim.is_none() && gpu_mesh_indices.len() < GPU_BUCKET_CAP as usize {
                let b = match bucket_hashes.iter().position(|&h| h == mesh.geom_hash) {
                    Some(x) => x as u32,
                    None if bucket_hashes.len() < GPU_BUCKETS => {
                        bucket_hashes.push(mesh.geom_hash);
                        (bucket_hashes.len() - 1) as u32
                    }
                    None => continue, // bucket 用尽，留 CPU 路径
                };
                // 纹理 layer：同一路径复用 layer
                let layer = if let Some(path) = &e.texture {
                    match tex_paths.iter().position(|p| p == path) {
                        Some(l) => l as u32,
                        None if tex_paths.len() < caps.texture_array_layers as usize => { tex_paths.push(path.clone()); (tex_paths.len()-1) as u32 }
                        None => continue, // texture layer 用尽，留 CPU 路径
                    }
                } else { 0 };
                gpu_mesh_indices.push(i);
                gpu_bucket_of.push(b);
                gpu_tex_layer.push(layer);
            }
        }
        let gpu_enabled = scene.gpu_driven && caps.gpu_driven && !gpu_mesh_indices.is_empty();
        let inst_count = gpu_mesh_indices.len().max(1);

        let gpu_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("GPU Driven Shader"), source: wgpu::ShaderSource::Wgsl(GPU_DRIVEN_SHADER.into()),
        });
        // compute BGL：uniform + instances(read) + draw_args(atomic rw) + visible(rw)
        let gpu_cull_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("GPU Cull BGL"),
            entries: &[
                wgpu::BindGroupLayoutEntry { binding: 0, visibility: wgpu::ShaderStages::COMPUTE,
                    ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false, min_binding_size: None }, count: None },
                wgpu::BindGroupLayoutEntry { binding: 1, visibility: wgpu::ShaderStages::COMPUTE,
                    ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Storage { read_only: true },
                        has_dynamic_offset: false, min_binding_size: None }, count: None },
                wgpu::BindGroupLayoutEntry { binding: 2, visibility: wgpu::ShaderStages::COMPUTE,
                    ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Storage { read_only: false },
                        has_dynamic_offset: false, min_binding_size: None }, count: None },
                wgpu::BindGroupLayoutEntry { binding: 3, visibility: wgpu::ShaderStages::COMPUTE,
                    ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Storage { read_only: false },
                        has_dynamic_offset: false, min_binding_size: None }, count: None },
                wgpu::BindGroupLayoutEntry { binding: 4, visibility: wgpu::ShaderStages::COMPUTE,
                    ty: wgpu::BindingType::Texture { sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false }, count: None },
            ],
        });
        // render BGL：uniform(dynamic offset，每 bucket 一个 256B slot) + instances(read) + visible(read)
        let gpu_render_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("GPU Render BGL"),
            entries: &[
                wgpu::BindGroupLayoutEntry { binding: 0, visibility: wgpu::ShaderStages::VERTEX | wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: true,
                        min_binding_size: Some(std::num::NonZeroU64::new(std::mem::size_of::<RenderParams>() as u64).unwrap()) }, count: None },
                wgpu::BindGroupLayoutEntry { binding: 1, visibility: wgpu::ShaderStages::VERTEX | wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Storage { read_only: true },
                        has_dynamic_offset: false, min_binding_size: None }, count: None },
                wgpu::BindGroupLayoutEntry { binding: 2, visibility: wgpu::ShaderStages::VERTEX | wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Storage { read_only: true },
                        has_dynamic_offset: false, min_binding_size: None }, count: None },
                wgpu::BindGroupLayoutEntry { binding: 3, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture { sample_type: wgpu::TextureSampleType::Float { filterable: true },
                        view_dimension: wgpu::TextureViewDimension::D2Array, multisampled: false }, count: None },
                wgpu::BindGroupLayoutEntry { binding: 4, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering), count: None },
            ],
        });
        let gpu_instance_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("GPU Instances"), size: (inst_count * std::mem::size_of::<GpuInstance>()) as u64,
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST, mapped_at_creation: false,
        });
        let gpu_visible_buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("GPU Visible"), size: (GPU_BUCKETS as u32 * GPU_BUCKET_CAP * 4) as u64,
            usage: wgpu::BufferUsages::STORAGE, mapped_at_creation: false,
        });
        // indirect args：每 bucket 5 个 u32，CPU 初始化 index_count/first_index/base_vertex/first_instance，
        // instance_count 由 compute atomicAdd 填充
        let mut args_init = vec![0u32; GPU_BUCKETS * 5];
        for b in 0..GPU_BUCKETS {
            args_init[b * 5] = 0;       // index_count 稍后按 bucket 几何填
            args_init[b * 5 + 1] = 0;   // instance_count: GPU 写
        }
        let gpu_args_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("GPU Draw Args"), contents: bytemuck::cast_slice(&args_init),
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::INDIRECT | wgpu::BufferUsages::COPY_DST,
        });
        let gpu_cull_uniform = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("GPU Cull Uniform"),
            contents: bytemuck::bytes_of(&CullParams {
                planes: [[0.0; 4]; 6], meta: [0.0; 4],
                view_proj: Mat4::identity().cols, screen: [0.0; 4],
            }),
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
        });
        let gpu_base_array = create_gpu_texture_array(&device, &queue, &tex_paths, caps.gpu_texture_size);
        let gpu_base_array_view = gpu_base_array.create_view(&wgpu::TextureViewDescriptor {
            dimension: Some(wgpu::TextureViewDimension::D2Array), ..Default::default()
        });
        let gpu_sampler = device.create_sampler(&wgpu::SamplerDescriptor {
            label: Some("GPU Array Sampler"),
            mag_filter: wgpu::FilterMode::Linear, min_filter: wgpu::FilterMode::Linear,
            address_mode_u: wgpu::AddressMode::Repeat, address_mode_v: wgpu::AddressMode::Repeat,
            ..Default::default()
        });
        // 每 bucket 一个 256B 对齐 slot（dynamic uniform offset）
        let mut render_uniform_init = vec![0u8; GPU_BUCKETS * 256];
        for b in 0..GPU_BUCKETS {
            let p = RenderParams { view_proj: Mat4::identity().cols, bucket: [b as f32, GPU_BUCKET_CAP as f32, 0.0, 0.0] };
            render_uniform_init[b*256..b*256+std::mem::size_of::<RenderParams>()]
                .copy_from_slice(bytemuck::bytes_of(&p));
        }
        let gpu_render_uniform = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("GPU Render Uniform"), contents: &render_uniform_init,
            usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
        });
        // GPU Cull BG 延后到 HZB 纹理创建后（cull shader 要绑上一帧 HZB 做遮挡剔除）
        let gpu_render_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("GPU Render BG"), layout: &gpu_render_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: wgpu::BindingResource::Buffer(wgpu::BufferBinding {
                    buffer: &gpu_render_uniform, offset: 0,
                    size: Some(std::num::NonZeroU64::new(std::mem::size_of::<RenderParams>() as u64).unwrap()),
                }) },
                wgpu::BindGroupEntry { binding: 1, resource: gpu_instance_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 2, resource: gpu_visible_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::TextureView(&gpu_base_array_view) },
                wgpu::BindGroupEntry { binding: 4, resource: wgpu::BindingResource::Sampler(&gpu_sampler) },
            ],
        });
        let gpu_cull_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("GPU Cull Layout"), bind_group_layouts: &[Some(&gpu_cull_bgl)], immediate_size: 0,
        });
        let gpu_cull_pipeline = device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
            label: Some("GPU Cull Pipeline"), layout: Some(&gpu_cull_layout),
            module: &gpu_module, entry_point: Some("cs_cull"),
            compilation_options: Default::default(), cache: None,
        });
        // render pipeline 用 gpu_render_bgl + texture bindings（dummy）以复用 vertex 格式
        let gpu_render_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("GPU Render Layout"), bind_group_layouts: &[Some(&gpu_render_bgl)], immediate_size: 0,
        });
        let gpu_render_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("GPU Render Pipeline"), layout: Some(&gpu_render_layout),
            vertex: wgpu::VertexState { module: &gpu_module, entry_point: Some("vs_instanced"),
                buffers: &[Some(wgpu::VertexBufferLayout {
                    array_stride: std::mem::size_of::<Vertex>() as u64,
                    step_mode: wgpu::VertexStepMode::Vertex,
                    attributes: &[
                        wgpu::VertexAttribute { format: wgpu::VertexFormat::Float32x3, offset: 0, shader_location: 0 },
                        wgpu::VertexAttribute { format: wgpu::VertexFormat::Float32x3, offset: 12, shader_location: 1 },
                        wgpu::VertexAttribute { format: wgpu::VertexFormat::Float32x2, offset: 24, shader_location: 2 },
                    ],
                })], compilation_options: Default::default() },
            fragment: Some(wgpu::FragmentState { module: &gpu_module, entry_point: Some("fs_instanced"),
                targets: &[
                    Some(wgpu::ColorTargetState { format: wgpu::TextureFormat::Rgba16Float, blend: None, write_mask: wgpu::ColorWrites::ALL }),
                    Some(wgpu::ColorTargetState { format: wgpu::TextureFormat::Rgba16Float, blend: None, write_mask: wgpu::ColorWrites::ALL }),
                    Some(wgpu::ColorTargetState { format: wgpu::TextureFormat::Rgba16Float, blend: None, write_mask: wgpu::ColorWrites::ALL }),
                ], compilation_options: Default::default() }),
            primitive: wgpu::PrimitiveState { topology: wgpu::PrimitiveTopology::TriangleList,
                cull_mode: Some(wgpu::Face::Back), ..Default::default() },
            depth_stencil: Some(wgpu::DepthStencilState {
                format: wgpu::TextureFormat::Depth24Plus, depth_write_enabled: Some(true),
                depth_compare: Some(wgpu::CompareFunction::Less), stencil: Default::default(), bias: Default::default(),
            }),
            multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
            multiview_mask: None, cache: None,
        });
        // 每 bucket 共享几何：取该 shape 第一个 mesh 的 vertex/index buffer
        let mut gpu_shape_geometry: Vec<Option<(wgpu::Buffer, wgpu::Buffer, u32)>> = (0..GPU_BUCKETS).map(|_| None).collect();
        for (k, &mi) in gpu_mesh_indices.iter().enumerate() {
            let b = gpu_bucket_of[k] as usize;
            if gpu_shape_geometry[b].is_none() {
                let m = &meshes[mi];
                gpu_shape_geometry[b] = Some((m.vertex_buffer.clone(), m.index_buffer.clone(), m.index_count));
            }
        }
        // 填 indirect args 的 index_count
        let mut args_fill = vec![0u32; GPU_BUCKETS * 5];
        for b in 0..GPU_BUCKETS {
            if let Some((_, _, ic)) = &gpu_shape_geometry[b] { args_fill[b * 5] = *ic; }
        }
        queue.write_buffer(&gpu_args_buffer, 0, bytemuck::cast_slice(&args_fill));

        // sky / post uniform buffer（每帧更新相机，先创建占位）
        let post_uniforms = make_post_uniforms(&scene, width, height);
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

        // 3D LUT：场景显式指定 lut_file 才加载，否则用 1³ dummy（零开销）
        let lut_tex = if let Some(lut_path) = &scene.lut_file {
            match load_cube_lut(&device, &queue, Path::new(lut_path)) {
                Ok(t) => t,
                Err(e) => { eprintln!("LUT 加载失败 {}（忽略）: {}", lut_path, e); identity_lut_texture(&device, &queue) }
            }
        } else { identity_lut_texture(&device, &queue) };
        let lut_view = lut_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let identity_lut_tex = identity_lut_texture(&device, &queue);
        let identity_lut_view = identity_lut_tex.create_view(&wgpu::TextureViewDescriptor::default());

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
            &device, width, height, hdr_format, ldr_format,
            &post_bgl, &post_buffer, &fxaa_buffer, &linear_sampler, &lut_view, &identity_lut_view,
            &lighting_bgl, &light_buffer, &gpu_light_buffer, &cluster_texture, &csm_full_view, &ssao_bgl, &ao_buffer, &exposure_bgl, &exposure_buffer, &shadow_view, &shadow_sampler, &env_view,
            &decal_buffer, &decal_count_buffer,
        );

        // HZB 纹理：R32Float mip 链，每级 2×2 max 下采样
        let hzb_levels = ((width.max(height) as f32).log2().floor() as u32 + 1).max(1);
        let hzb_texture = device.create_texture(&wgpu::TextureDescriptor {
            label: Some("HZB Pyramid"),
            size: wgpu::Extent3d { width, height, depth_or_array_layers: 1 },
            mip_level_count: hzb_levels, sample_count: 1, dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::R32Float,
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::TEXTURE_BINDING,
            view_formats: &[],
        });
        let hzb_views: Vec<wgpu::TextureView> = (0..hzb_levels).map(|mip| {
            hzb_texture.create_view(&wgpu::TextureViewDescriptor {
                label: Some(&format!("HZB mip {}", mip)),
                dimension: Some(wgpu::TextureViewDimension::D2),
                base_mip_level: mip, mip_level_count: Some(1), ..Default::default()
            })
        }).collect();
        // from_depth 的 fs 只读 src_depth，src_tex 需绑一张与 mip0 无关的 dummy（避免读写冲突）
        let hzb_dummy_tex = device.create_texture(&wgpu::TextureDescriptor {
            label: Some("HZB Dummy Src"),
            size: wgpu::Extent3d { width: 1, height: 1, depth_or_array_layers: 1 },
            mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::R32Float,
            usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
            view_formats: &[],
        });
        let hzb_dummy_view = hzb_dummy_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let hzb_bg_depth = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("HZB BG From Depth"), layout: &hzb_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::TextureView(&hzb_dummy_view) },
                wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&targets.depth_view) },
            ],
        });
        let hzb_bg_down: Vec<wgpu::BindGroup> = (1..hzb_levels).map(|mip| {
            device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some("HZB BG Downsample"), layout: &hzb_bgl,
                entries: &[
                    wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::TextureView(&hzb_views[(mip - 1) as usize]) },
                    wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&shadow_view) },
                ],
            })
        }).collect();

        // HZB 调试可视化：mip2 灰度显示（R32Float 用 nearest sampler）
        let hzb_debug_module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("HZB Debug Shader"), source: wgpu::ShaderSource::Wgsl(HZB_DEBUG_SHADER.into()),
        });
        let hzb_debug_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("HZB Debug BGL"),
            entries: &[
                wgpu::BindGroupLayoutEntry { binding: 0, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Texture { sample_type: wgpu::TextureSampleType::Float { filterable: false },
                        view_dimension: wgpu::TextureViewDimension::D2, multisampled: false }, count: None },
                wgpu::BindGroupLayoutEntry { binding: 1, visibility: wgpu::ShaderStages::FRAGMENT,
                    ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::NonFiltering), count: None },
            ],
        });
        let hzb_debug_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some("HZB Debug Layout"), bind_group_layouts: &[Some(&hzb_debug_bgl)], immediate_size: 0,
        });
        let hzb_debug_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
            label: Some("HZB Debug Pipeline"), layout: Some(&hzb_debug_layout),
            vertex: wgpu::VertexState { module: &hzb_debug_module, entry_point: Some("vs_fullscreen"),
                buffers: &[], compilation_options: Default::default() },
            fragment: Some(wgpu::FragmentState { module: &hzb_debug_module, entry_point: Some("fs_hzb_debug"),
                targets: &[Some(wgpu::ColorTargetState { format: ldr_format, blend: None, write_mask: wgpu::ColorWrites::ALL })],
                compilation_options: Default::default() }),
            primitive: wgpu::PrimitiveState { topology: wgpu::PrimitiveTopology::TriangleList,
                cull_mode: None, ..Default::default() },
            depth_stencil: None,
            multisample: wgpu::MultisampleState { count: 1, ..Default::default() },
            multiview_mask: None, cache: None,
        });
        let hzb_nearest = device.create_sampler(&wgpu::SamplerDescriptor {
            label: Some("HZB Nearest Sampler"),
            mag_filter: wgpu::FilterMode::Nearest, min_filter: wgpu::FilterMode::Nearest,
            ..Default::default()
        });
        let hzb_debug_mip = 0; // mip0 保留最多结构（mip2 经两次 max 后天空主导）
        let hzb_debug_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("HZB Debug BG"), layout: &hzb_debug_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: wgpu::BindingResource::TextureView(&hzb_views[hzb_debug_mip]) },
                wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::Sampler(&hzb_nearest) },
            ],
        });

        let profiler = engine_profiler::GpuProfiler::new(&device, &queue);
        // HZB 全 mip 链 view：cull shader 用它读上一帧金字塔做遮挡剔除
        let hzb_full_view = hzb_texture.create_view(&wgpu::TextureViewDescriptor::default());
        let gpu_cull_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("GPU Cull BG"), layout: &gpu_cull_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: gpu_cull_uniform.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: gpu_instance_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 2, resource: gpu_args_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 3, resource: gpu_visible_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 4, resource: wgpu::BindingResource::TextureView(&hzb_full_view) },
            ],
        });
        let creation_ms = startup_t0.elapsed().as_secs_f64() * 1000.0;
        let mut r = Self {
            creation_ms,
            hud: None,
            hud_format: final_format,
            device, queue, scene, camera,
            uniform_buffer, light_buffer, ao_buffer, taa_buffer, exposure_buffer, ssr_buffer, ssgi_buffer, glass_buffer, fog_buffer, motion_blur_buffer, dof_buffer, post_buffer,
            gpu_light_buffer, cluster_texture,
            particle_buffer, particle_uniform_buffer, particle_bg, particle_pipeline, particle_count,
            shadow_view, shadow_sampler,
            csm_texture, csm_layer_views, csm_full_view, csm_uniform_buffer, csm_shadow_bg,
            csm_vp_near: Mat4::identity(),
            linear_sampler,
            _env_texture: env_tex, env_view: env_view.clone(),
            env_strength: env_intensity, use_env,
            meshes,
            ray_scene, rt_shadow_uniform, rt_shadow_pipeline, rt_shadow_bgl,
            decal_buffer, decal_count_buffer,
            shadow_pipeline, gbuffer_pipeline, ssao_pipeline, taa_pipeline, exposure_lum_pipeline,
            ssr_pipeline, ssgi_raw_pipeline, ssgi_atrous_pipeline, ssgi_composite_pipeline, glass_pipeline,
            fog_pipeline, motion_blur_pipeline, dof_pipeline, exposure_adapt_pipeline, lighting_pipeline,
            bright_pipeline, blur_v_pipeline, composite_pipeline, fxaa_pipeline, fxaa_buffer, lut_view, identity_lut_view,
            hzb_full_view, hzb_levels, hzb_views, hzb_bg_depth, hzb_bg_down, hzb_pipeline_depth, hzb_pipeline_down,
            hzb_debug_pipeline, hzb_debug_bg,
            cull_camera_vp: Mat4::identity(), cull_light_vp: Mat4::identity(),
            cull_visible: Vec::new(), cull_visible_shadow: Vec::new(), last_culled: 0,
            gpu_mesh_indices, gpu_bucket_of, gpu_tex_layer, gpu_instance_buffer, gpu_visible_buffer, gpu_args_buffer,
            gpu_cull_uniform, gpu_cull_bg, gpu_cull_pipeline,
            gpu_render_pipeline, gpu_render_uniform, gpu_render_bg,
            gpu_shape_geometry, gpu_enabled, gpu_skins,
            ssao_bgl, taa_bgl, exposure_bgl, ssr_bgl, ssgi_bgl, glass_bgl, fog_bgl, motion_blur_bgl, dof_bgl, lighting_bgl, post_bgl,
            shadow_bg,
            targets, frame_index: 0, prev_view_proj: None, taa_enabled, exposure_dt: 0.2, hdr_format, ldr_format, profiler,
        };
        r.update_uniforms(0.0, (0.0, 0.0));
        r
    }

    #[allow(clippy::too_many_arguments)]
    fn create_targets(
        device: &wgpu::Device, width: u32, height: u32,
        hdr_format: wgpu::TextureFormat, ldr_format: wgpu::TextureFormat,
        post_bgl: &wgpu::BindGroupLayout, post_buffer: &wgpu::Buffer, fxaa_buffer: &wgpu::Buffer, linear_sampler: &wgpu::Sampler,
        lut_view: &wgpu::TextureView, identity_lut_view: &wgpu::TextureView,
        lighting_bgl: &wgpu::BindGroupLayout, light_buffer: &wgpu::Buffer,
        gpu_light_buffer: &wgpu::Buffer, cluster_texture: &wgpu::Texture, csm_full_view: &wgpu::TextureView,
        ssao_bgl: &wgpu::BindGroupLayout, ao_buffer: &wgpu::Buffer,
        exposure_bgl: &wgpu::BindGroupLayout, exposure_buffer: &wgpu::Buffer,
        shadow_view: &wgpu::TextureView, shadow_sampler: &wgpu::Sampler,
        env_view: &wgpu::TextureView,
        decal_buffer: &wgpu::Buffer, decal_count_buffer: &wgpu::Buffer,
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
        // FXAA 用 LDR 中间目标：composite 写它，FXAA 读它输出到 final_view
        let ldr = ct("FXAA LDR Input", width, height, ldr_format, false);
        let bright = ct("Bright", width, height, hdr_format, false);
        let blur = ct("Blur Temp", width, height, hdr_format, false);
        // GBuffer 三张 MRT：法线 / 材质参数 / BaseColor
        let gbuffer_a = ct("GBufferA Normal", width, height, hdr_format, false);
        let gbuffer_b = ct("GBufferB Material", width, height, hdr_format, false);
        let gbuffer_c = ct("GBufferC Albedo", width, height, hdr_format, false);
        // SSAO 单通道 AO 纹理（R16Float，非过滤，textureLoad 读取）
        let ao_tex = ct("SSAO AO", width, height, wgpu::TextureFormat::R16Float, false);
        // v4.0 RT 阴影 visibility（R8Unorm：1=受光，0=阴影；textureLoad 读）
        let rt_shadow_tex = ct("RT Shadow Visibility", width, height, wgpu::TextureFormat::R8Unorm, false);
        // Transient chain：3 张轮换替代原 8 张全屏中间纹理（UE RDG transient aliasing）
        let chain_a = ct("PostChain A", width, height, hdr_format, false);
        let chain_b = ct("PostChain B", width, height, hdr_format, false);
        let chain_c = ct("PostChain C", width, height, hdr_format, false);
        // TAA：输出纹理 + 两张 ping-pong 历史（都需 filterable 供历史采样）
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
        let ldr_view = ldr.create_view(&wgpu::TextureViewDescriptor::default());
        let bright_view = bright.create_view(&wgpu::TextureViewDescriptor::default());
        let blur_view = blur.create_view(&wgpu::TextureViewDescriptor::default());
        let depth_view = depth.create_view(&wgpu::TextureViewDescriptor::default());
        let gbuffer_a_view = gbuffer_a.create_view(&wgpu::TextureViewDescriptor::default());
        let gbuffer_b_view = gbuffer_b.create_view(&wgpu::TextureViewDescriptor::default());
        let gbuffer_c_view = gbuffer_c.create_view(&wgpu::TextureViewDescriptor::default());
        let ao_view = ao_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let rt_shadow_view = rt_shadow_tex.create_view(&wgpu::TextureViewDescriptor::default());
        let chain_views = [
            chain_a.create_view(&wgpu::TextureViewDescriptor::default()),
            chain_b.create_view(&wgpu::TextureViewDescriptor::default()),
            chain_c.create_view(&wgpu::TextureViewDescriptor::default()),
        ];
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

        // 链式 pass 的 bind group 由 PostChain 运行时创建，不再预创建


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
                wgpu::BindGroupEntry { binding: 10, resource: gpu_light_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 11, resource: wgpu::BindingResource::TextureView(
                    &cluster_texture.create_view(&wgpu::TextureViewDescriptor {
                        dimension: Some(wgpu::TextureViewDimension::D3), ..Default::default()
                    })) },
                wgpu::BindGroupEntry { binding: 12, resource: wgpu::BindingResource::TextureView(csm_full_view) },
                wgpu::BindGroupEntry { binding: 13, resource: wgpu::BindingResource::TextureView(&rt_shadow_view) },
                wgpu::BindGroupEntry { binding: 14, resource: decal_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 15, resource: decal_count_buffer.as_entire_binding() },
            ],
        });

        let make_bg = |label: &str, src: &wgpu::TextureView, bloom: &wgpu::TextureView, exp: &wgpu::TextureView, lut: &wgpu::TextureView| {
            device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some(label), layout: post_bgl,
                entries: &[
                    wgpu::BindGroupEntry { binding: 0, resource: post_buffer.as_entire_binding() },
                    wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::Sampler(linear_sampler) },
                    wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(src) },
                    wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::TextureView(bloom) },
                    wgpu::BindGroupEntry { binding: 4, resource: wgpu::BindingResource::TextureView(exp) },
                    wgpu::BindGroupEntry { binding: 5, resource: wgpu::BindingResource::TextureView(lut) },
                ],
            })
        };
        let exposure_placeholder = &exposure_views[0]; // bright/blur 不读曝光
        let bright_bg = make_bg("Bright BG", &taa_view, &taa_view, exposure_placeholder, identity_lut_view);
        let blur_v_bg = make_bg("BlurV BG", &blur_view, &blur_view, exposure_placeholder, identity_lut_view);
        let composite_bg = make_bg("Composite BG", &taa_view, &bright_view, &exposure_current_view, lut_view);
        // FXAA bg：复用 post_bgl，uniform=fxaa_buffer，src=ldr_view（binding 3/4 随便绑，shader 不用）
        let fxaa_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("FXAA BG"), layout: post_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: fxaa_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::Sampler(linear_sampler) },
                wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&ldr_view) },
                wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::TextureView(&ldr_view) },
                wgpu::BindGroupEntry { binding: 4, resource: wgpu::BindingResource::TextureView(&exposure_current_view) },
                wgpu::BindGroupEntry { binding: 5, resource: wgpu::BindingResource::TextureView(identity_lut_view) },
            ],
        });

        Targets {
            width, height, hdr_view, bright_view, blur_view, depth_view,
            gbuffer_a_view, gbuffer_b_view, gbuffer_c_view, ao_view, rt_shadow_view,
            chain_views,
            taa_view, taa_texture: taa_tex,
            history_textures: [hist0, hist1], history_views,
            lum_view, exposure_views, exposure_textures: [exposure0, exposure1],
            exposure_current_texture: exposure_current,
            exposure_bg_lum, exposure_bg_adapt,
            ssao_bg, lighting_bg, bright_bg, blur_v_bg, composite_bg,
            ldr_view, fxaa_bg,
        }
    }

    pub fn resize(&mut self, width: u32, height: u32) {
        if width == 0 || height == 0 || (width == self.targets.width && height == self.targets.height) {
            return;
        }
        // 更新 post uniform 的 texel
        let pu = make_post_uniforms(&self.scene, width, height);
        self.queue.write_buffer(&self.post_buffer, 0, bytemuck::bytes_of(&pu));
        self.targets = Self::create_targets(
            &self.device, width, height, self.hdr_format, self.ldr_format,
            &self.post_bgl, &self.post_buffer, &self.fxaa_buffer, &self.linear_sampler, &self.lut_view, &self.identity_lut_view,
            &self.lighting_bgl, &self.light_buffer, &self.gpu_light_buffer, &self.cluster_texture, &self.csm_full_view, &self.ssao_bgl, &self.ao_buffer, &self.exposure_bgl, &self.exposure_buffer, &self.shadow_view, &self.shadow_sampler, &self.env_view,
            &self.decal_buffer, &self.decal_count_buffer,
        );
        // 历史纹理随 resize 重建：重置 TAA 历史，避免采样未初始化的旧纹理
        self.frame_index = 0;
        self.prev_view_proj = None;
        self.update_uniforms(0.0, (0.0, 0.0));
    }

    pub fn camera_mut(&mut self) -> &mut Camera { &mut self.camera }
    /// 运行时 VM 接入点：拿到可变 scene，每帧同步 _update 的输出后再 render。
    /// 只改值不改结构（实体数量/形状由编译期决定，GPU mesh 已烘好）。
    pub fn scene_mut(&mut self) -> &mut Scene { &mut self.scene }

    /// 更新所有 uniform（相机变化时每帧调用）
    fn update_uniforms(&mut self, time: f32, jitter: (f32, f32)) {
        // 骨骼蒙皮：GPU 路径只上传几十个 joint 矩阵（compute 在 render 里 dispatch）；
        // CPU 路径保留作为无 GPU skin 资源的回退（逐顶点变形 + write_buffer）。
        for (mi, mesh) in self.meshes.iter_mut().enumerate() {
            let (ai, si, spd, dur, last, blend_idx, blend_dur, last_blend) = match &mesh.anim {
                Some(a) => (a.anim_index, a.sub_index, a.speed, a.duration, a.last_time,
                            a.blend_index, a.blend_duration, a.last_blend),
                None => continue,
            };
            // v6.2：权重从 scene 每帧同步——AGX VM 可在 _update 里逐帧改 animation_blend
            // 实现速度驱动混合；仅当 blend_index 存在时生效。
            let w = if blend_idx.is_some() {
                self.scene.entities.get(mesh.entity_index)
                    .map(|e| e.animation_blend.clamp(0.0, 1.0)).unwrap_or(0.0)
            } else { 0.0 };
            let t = if dur > 0.0 { (time * spd) % dur } else { 0.0 };
            // 权重变化也要触发重采样（t 没变但 w 变了）
            if (t - last).abs() <= 1e-5 && (w - last_blend).abs() <= 1e-5 { continue; }
            if let Some(skin) = &self.gpu_skins[mi] {
                // GPU 蒙皮：CPU 只算 joint 矩阵（几十个 mat4 = 几 KB），顶点混合交给 compute
                let mats = {
                    let a = mesh.anim.as_ref().unwrap();
                    a.model.submeshes.get(si).and_then(|sub| {
                        if let Some(bi) = blend_idx {
                            // 两段各自按自身时长循环——Walk/Run 周期不同也不会错位
                            let tb = if blend_dur > 0.0 { (time * spd) % blend_dur } else { 0.0 };
                            engine_gltf::joint_matrices_blended(&a.model, sub, ai, t, bi, tb, w).ok()
                        } else {
                            engine_gltf::joint_matrices(&a.model, sub, ai, t).ok()
                        }
                    })
                };
                if let Some(mats) = mats {
                    let flat: Vec<f32> = mats.iter().flat_map(|m| m.cols.iter().flatten().copied()).collect();
                    self.queue.write_buffer(&skin.joint_mats_buffer, 0, bytemuck::cast_slice(&flat));
                    if let Some(a) = mesh.anim.as_mut() { a.last_time = t; a.last_blend = w; }
                }
            } else {
                // CPU 回退：逐顶点变形后写回（原有路径）
                let vertices = {
                    let a = mesh.anim.as_ref().unwrap();
                    a.model.submeshes.get(si)
                        .and_then(|sub| engine_gltf::skin_vertices(&a.model, sub, ai, t).ok())
                };
                if let Some(v) = vertices {
                    self.queue.write_buffer(&mesh.vertex_buffer, 0, bytemuck::cast_slice(&v));
                    if let Some(a) = mesh.anim.as_mut() { a.last_time = t; a.last_blend = w; }
                }
            }
        }

        let (eye, _forward, _right, _up) = self.camera.basis();
        let aspect = self.targets.width as f32 / self.targets.height as f32;
        let proj = Mat4::perspective(self.camera.fov.to_radians(), aspect, self.scene.camera_near, self.scene.camera_far);
        let view_mat = Mat4::look_at(eye, self.camera.target, Vec3::new(0.0, 1.0, 0.0));
        // 未 jittered 的 viewProj：TAA 重投影用稳定版本
        let stable_view_proj = proj.multiply(&view_mat);
        let prev_vp = self.prev_view_proj.unwrap_or(stable_view_proj);
        self.prev_view_proj = Some(stable_view_proj); // 留给下一帧
        let view_proj = proj.jittered(jitter.0, jitter.1).multiply(&view_mat);
        // 视锥剔除用未 jittered 的稳定矩阵（jitter 会让边缘实体闪烁）
        self.cull_camera_vp = stable_view_proj;

        // 运动模糊的"上一帧"矩阵：
        // 离屏视频每帧是独立进程且同一 time 内多次累积，真实 prev_vp 恒等于当前帧 → 速度为 0。
        // 所以有运镜轨道时用 time-dt 重建上一视频帧的相机；无轨道（交互窗口）用真实 prev_vp。
        let motion_prev_vp = if self.scene.motion_blur_enabled && !self.scene.camera_path.is_empty() {
            let pc = Camera::from_scene_at(&self.scene, (time - self.scene.motion_blur_dt).max(0.0));
            let (pe, _, _, _) = pc.basis();
            let pp = Mat4::perspective(pc.fov.to_radians(), aspect, self.scene.camera_near, self.scene.camera_far);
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
        extent = extent.clamp(10.0, self.scene.shadow_extent_max);
        let light_pos = light_dir * (extent * 2.0 + 10.0);
        let light_view = Mat4::look_at(light_pos, Vec3::new(0.0, 0.0, 0.0), Vec3::new(0.0, 1.0, 0.0));
        let light_proj = Mat4::orthographic(-extent, extent, -extent, extent, 0.1, extent * 4.0 + 40.0);
        let light_view_proj = light_proj.multiply(&light_view);
        self.cull_light_vp = light_view_proj;

        // CSM 近景级联：以相机 target 为中心、按相机距离定范围
        // 切换距离略大于相机到 target 的距离：让近处投射物走近景级联，远处地面走远景
        let csm_switch_dist = (self.scene.camera_distance * 1.2).clamp(4.0, 60.0);
        // 近景范围必须明显小于远景，否则两级等价、CSM 无意义
        let near_extent = (extent * 0.45).min(csm_switch_dist * 1.2).max(6.0);
        let near_center = self.camera.target;
        let near_light_pos = near_center + light_dir * (near_extent * 2.0 + 10.0);
        let near_light_view = Mat4::look_at(near_light_pos, near_center, Vec3::new(0.0, 1.0, 0.0));
        let near_light_proj = Mat4::orthographic(-near_extent, near_extent, -near_extent, near_extent,
                                                 0.1, near_extent * 4.0 + 40.0);
        let csm_vp_near = near_light_proj.multiply(&near_light_view);
        self.csm_vp_near = csm_vp_near;

        // 视锥剔除：预先提取相机/光源两个视锥，逐 mesh 用世界 AABB 测试
        let cam_frustum = Frustum::from_view_proj(&stable_view_proj);
        let light_frustum = Frustum::from_view_proj(&light_view_proj);
        let cull_on = self.scene.frustum_culling;
        let mut vis_cam = Vec::with_capacity(self.meshes.len());
        let mut vis_light = Vec::with_capacity(self.meshes.len());

        // 每个 GPU mesh（primitive）一个 uniform slot：变换来自所属实体，材质因子来自 primitive
        for (i, mesh) in self.meshes.iter().enumerate() {
            let e = &self.scene.entities[mesh.entity_index];
            // T * node * R * S：先缩放后旋转，斜梁方向才正确（见 entity_model_matrix 注释）
            let model = entity_model_matrix(e, &mesh.model_transform, time);
            // 视锥剔除：变换局部 AABB 到世界后对两个视锥测试
            let (wc, wh) = world_aabb(&model, mesh.local_aabb_center, mesh.local_aabb_half);
            vis_cam.push(!cull_on || cam_frustum.intersects_aabb(wc, wh));
            vis_light.push(!cull_on || light_frustum.intersects_aabb(wc, wh));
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
                // 程序化几何用世界三平面投影（每 4 米一次），glTF 模型用自己的 UV
                tex_params: [
                    if mesh.use_textures && e.model.is_none() { 1.0 } else { 0.0 },
                    0.5,
                    // z: 0=无 1..3=简单图案 4..7=语义材质(marble/brick/wood/terrazzo)
                    (if e.material > 0 { 3 + e.material } else { e.pattern }) as f32,
                    e.pattern_scale,           // w: 世界坐标重复密度
                ],
            };
            self.queue.write_buffer(&self.uniform_buffer, ((i * 2) * UNIFORM_STRIDE) as u64, bytemuck::bytes_of(&u));
            let mut shadow_u = u;
            shadow_u.view_proj = light_view_proj.cols;
            self.queue.write_buffer(&self.uniform_buffer, ((i * 2 + 1) * UNIFORM_STRIDE) as u64, bytemuck::bytes_of(&shadow_u));
            // CSM 近景 VP 单独写（不动原 slot 布局，保证关闭时零回归）
            if self.scene.csm_enabled {
                let mut csm_u = shadow_u;
                csm_u.view_proj = csm_vp_near.cols;
                self.queue.write_buffer(&self.csm_uniform_buffer, (i * UNIFORM_STRIDE) as u64, bytemuck::bytes_of(&csm_u));
            }
        }
        self.last_culled = vis_cam.iter().filter(|v| **v).count();
        self.cull_visible = vis_cam;
        self.cull_visible_shadow = vis_light;

        // GPU-driven：每帧写实例数据 + 视锥平面 + 重置 indirect args 的计数
        if self.gpu_enabled {
            let mut inst_data: Vec<GpuInstance> = Vec::with_capacity(self.gpu_mesh_indices.len());
            for (k, &mi) in self.gpu_mesh_indices.iter().enumerate() {
                let mesh = &self.meshes[mi];
                let e = &self.scene.entities[mesh.entity_index];
                let model = entity_model_matrix(e, &mesh.model_transform, time);
                let (wc, wh) = world_aabb(&model, mesh.local_aabb_center, mesh.local_aabb_half);
                let bcf = mesh.base_color_factor;
                inst_data.push(GpuInstance {
                    model: model.cols,
                    albedo: [e.color[0]*bcf[0], e.color[1]*bcf[1], e.color[2]*bcf[2], e.metallic*mesh.metallic_factor],
                    params: [e.roughness*mesh.roughness_factor, e.glass, e.emissive, if mesh.use_textures { 1.0 } else { 0.0 }],
                    aabb_center: [wc[0], wc[1], wc[2], self.gpu_bucket_of[k] as f32],
                    // w: v6.3 材质配方码（0=无）；原为保留位，不影响剔除
                    aabb_half: [wh[0], wh[1], wh[2], e.recipe as f32],
                    // y=1 表示程序化几何 → shader 用世界三平面投影避免贴图拉伸
                    tex_layer: [self.gpu_tex_layer[k] as f32,
                                if e.model.is_none() { 1.0 } else { 0.0 },
                                (if e.material > 0 { 3 + e.material } else { e.pattern }) as f32,
                                e.pattern_scale],
                });
            }
            self.queue.write_buffer(&self.gpu_instance_buffer, 0, bytemuck::cast_slice(&inst_data));
            let mut planes = [[0.0f32; 4]; 6];
            planes.copy_from_slice(&cam_frustum.planes);
            self.queue.write_buffer(&self.gpu_cull_uniform, 0, bytemuck::bytes_of(&CullParams {
                planes,
                meta: [
                    inst_data.len() as f32, GPU_BUCKET_CAP as f32,
                    if self.scene.occlusion_culling { 1.0 } else { 0.0 },
                    (self.hzb_levels - 1) as f32,
                ],
                // 用未 jittered 的稳定 VP 投影 AABB，与 HZB（上一帧 depth）对齐
                view_proj: stable_view_proj.cols,
                screen: [
                    self.targets.width as f32, self.targets.height as f32,
                    0.05, // 保守深度 bias：temporal HZB 误差约 0.2%~5%，0.05 可零误剔
                    if self.frame_index > 0 { 1.0 } else { 0.0 }, // 首帧 HZB 未初始化，禁用遮挡
                ],
            }));
            // 每帧重置 indirect args：index_count 保留，instance_count 清零让 compute atomicAdd
            let mut args = vec![0u32; GPU_BUCKETS * 5];
            for b in 0..GPU_BUCKETS {
                if let Some((_, _, ic)) = &self.gpu_shape_geometry[b] { args[b*5] = *ic; }
            }
            self.queue.write_buffer(&self.gpu_args_buffer, 0, bytemuck::cast_slice(&args));
            // 每 bucket 写一份 RenderParams（dynamic offset 在 draw 时按 bucket 切换）
            let mut render_uniform = vec![0u8; GPU_BUCKETS * 256];
            for b in 0..GPU_BUCKETS {
                let p = RenderParams { view_proj: view_proj.cols,
                    bucket: [b as f32, GPU_BUCKET_CAP as f32, 0.0, 0.0] };
                render_uniform[b*256..b*256+std::mem::size_of::<RenderParams>()]
                    .copy_from_slice(bytemuck::bytes_of(&p));
            }
            self.queue.write_buffer(&self.gpu_render_uniform, 0, &render_uniform);
        }

        // Clustered Lighting：按光源球投影范围填充 3D 簇索引表 + 写光源 storage buffer
        let light_inputs: Vec<engine_clusters::LightInput> = self.scene.point_lights.iter().map(|pl| engine_clusters::LightInput {
            position: pl.position, radius: pl.radius, color: pl.color, intensity: pl.intensity,
        }).collect();
        let light_count = light_inputs.len().min(engine_clusters::MAX_LIGHTS as usize);
        let (gpu_lights, cluster_table) = engine_clusters::build_clusters(
            &light_inputs, &self.cull_camera_vp, self.targets.width, self.targets.height);
        if light_count > 0 {
            self.queue.write_buffer(&self.gpu_light_buffer, 0, bytemuck::cast_slice(&gpu_lights));
            let tex_w = engine_clusters::CLUSTER_X * engine_clusters::MAX_PER_CLUSTER;
            self.queue.write_texture(
                wgpu::TexelCopyTextureInfo { texture: &self.cluster_texture, mip_level: 0,
                    origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All },
                bytemuck::cast_slice(&cluster_table),
                wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(tex_w * 4),
                    rows_per_image: Some(engine_clusters::CLUSTER_Y) },
                wgpu::Extent3d { width: tex_w, height: engine_clusters::CLUSTER_Y,
                    depth_or_array_layers: engine_clusters::CLUSTER_Z },
            );
        }

        // 延迟光照 uniform：每帧一次，与物体数无关
        let light_u = LightUniforms {
            inv_view_proj: view_proj.inverse().cols,
            light_view_proj: light_view_proj.cols,
            camera_pos: [eye.x, eye.y, eye.z, 1.0],
            light_dir: [light_dir.x, light_dir.y, light_dir.z, 0.0],
            light_color: [light_color_v[0], light_color_v[1], light_color_v[2], light_intensity_v],
            fog_params: [fog_color_v[0], fog_color_v[1], fog_color_v[2], self.scene.fog_density],
            sun_params: [light_dir.x, light_dir.y, light_dir.z, sun_disc_v],
            post_params: [self.scene.exposure, 0.6, 0.8, light_count as f32],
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
            view_proj: view_proj.cols,
            contact_params: [
                self.scene.contact_shadow_length,
                self.scene.contact_shadow_strength,
                self.scene.contact_shadow_steps as f32,
                if self.scene.contact_shadow_enabled { 1.0 } else { 0.0 },
            ],
            soft_shadow_params: [
                if self.scene.soft_shadow { 1.0 } else { 0.0 },
                6.0,  // 最大半影半径 6 texel
                8.0,  // blocker 搜索半径 8 texel
                0.0,
            ],
            csm_params: [
                if self.scene.csm_enabled { 1.0 } else { 0.0 },
                csm_switch_dist, CSM_LAYERS as f32,
                // v4.1: w = RT 阴影开关，仅当诊断开启且 ray_scene 存在时生效。
                if self.scene.rt_shadow_debug && self.ray_scene.is_some() { 1.0 } else { 0.0 },
            ],
            csm_vp_near: csm_vp_near.cols,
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

        // v4.0 RT 阴影诊断 uniform（只有开启时才写，零开销）
        if self.ray_scene.is_some() {
            let rt_u = RtShadowUniforms {
                inv_view_proj: stable_view_proj.inverse().cols,
                light_dir: [light_dir.x, light_dir.y, light_dir.z, 0.0],
                camera_pos: [self.camera.eye().x, self.camera.eye().y, self.camera.eye().z, 0.0],
                params: [self.scene.shadow_extent_max * 2.0, 0.0, 0.0, 0.0],
            };
            self.queue.write_buffer(&self.rt_shadow_uniform, 0, bytemuck::bytes_of(&rt_u));
        }

        // v4.5 贴花：填充 storage buffer + 数量。无贴花时只写 count=0（零画面影响）。
        let n = self.scene.decals.len().min(32);
        if n > 0 {
            let mut gpu = Vec::with_capacity(n);
            for d in self.scene.decals.iter().take(n) {
                gpu.push(DecalGpu {
                    center: [d.center[0], d.center[1], d.center[2], d.intensity],
                    half: [d.half[0], d.half[1], d.half[2], d.fade],
                    normal: [d.normal[0], d.normal[1], d.normal[2], 0.0],
                    color: [d.color[0], d.color[1], d.color[2], 0.0],
                });
            }
            self.queue.write_buffer(&self.decal_buffer, 0, bytemuck::cast_slice(&gpu));
        }
        self.queue.write_buffer(&self.decal_count_buffer, 0, &(n as u32).to_le_bytes());
    }

    /// 渲染所有 pass。final_view 是最终 LDR 输出目标（surface texture 或离屏纹理）。
    pub fn render(&mut self, final_view: &wgpu::TextureView, time: f32) {
        // 运镜优先级：VM 运行时自由相机 > 数据化关键帧轨道 > 自动环绕 > 静态相机
        // 有 path 或 VM 写了 camera.position 时每帧重建相机（电影回放，用户拖拽不参与）
        if self.scene.runtime_eye.is_some() || !self.scene.camera_path.is_empty() {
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
                timestamp_writes: self.pass_timestamps("Shadow Pass"), occlusion_query_set: None, multiview_mask: None,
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

        // CSM：每层一个独立 render pass（layer view 作 depth attachment）。
        // 原单张 shadow pass 保留不动——CSM 关闭时路径与以前完全一致。
        if self.scene.csm_enabled {
            for layer in 0..CSM_LAYERS as usize {
                let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                    label: Some(if layer == 0 { "CSM Near Pass" } else { "CSM Far Pass" }),
                    color_attachments: &[],
                    depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                        view: &self.csm_layer_views[layer],
                        depth_ops: Some(wgpu::Operations { load: wgpu::LoadOp::Clear(1.0), store: wgpu::StoreOp::Store }),
                        stencil_ops: None,
                    }),
                    timestamp_writes: None, occlusion_query_set: None, multiview_mask: None,
                });
                pass.set_pipeline(&self.shadow_pipeline);
                for (i, mesh) in self.meshes.iter().enumerate() {
                    // layer0 用 CSM near VP buffer；layer1 复用原 uniform 的 far VP slot
                    if layer == 0 {
                        pass.set_bind_group(0, &self.csm_shadow_bg, &[(i * UNIFORM_STRIDE) as u32]);
                    } else {
                        pass.set_bind_group(0, &self.shadow_bg, &[((i * 2 + 1) * UNIFORM_STRIDE) as u32]);
                    }
                    pass.set_vertex_buffer(0, mesh.vertex_buffer.slice(..));
                    pass.set_index_buffer(mesh.index_buffer.slice(..), wgpu::IndexFormat::Uint32);
                    pass.draw_indexed(0..mesh.index_count, 0, 0..1);
                }
            }
        }

        // GPU compute：先蒙皮（写回 vertex_buffer），再剔除实例生成 indirect args。
        // 合并在一个 compute pass 里，零 CPU 往返。
        let has_skin = self.gpu_skins.iter().any(|s| s.is_some());
        if has_skin || self.gpu_enabled {
            let mut cpass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor {
                label: Some("GPU Compute (Skin + Cull)"), timestamp_writes: None,
            });
            // GPU 蒙皮：每个动画 mesh 一次 dispatch
            if has_skin {
                cpass.set_pipeline(&self.gpu_skins.iter().find_map(|s| s.as_ref()).unwrap().pipeline);
                for skin in self.gpu_skins.iter().flatten() {
                    cpass.set_bind_group(0, &skin.bind_group, &[]);
                    let groups = (skin.vertex_count + 63) / 64;
                    cpass.dispatch_workgroups(groups, 1, 1);
                }
            }
            // GPU-driven cull：direct atomicAdd 到 indirect args 的 instance_count
            if self.gpu_enabled {
                cpass.set_pipeline(&self.gpu_cull_pipeline);
                cpass.set_bind_group(0, &self.gpu_cull_bg, &[]);
                let groups = (self.gpu_mesh_indices.len() as u32 + 63) / 64;
                cpass.dispatch_workgroups(groups, 1, 1);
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
                timestamp_writes: self.pass_timestamps("GBuffer Pass"), occlusion_query_set: None, multiview_mask: None,
            });
            // GPU-driven draw：每个几何 bucket 一次 indirect draw，instance_count 来自 compute。
            // 用 dynamic uniform offset 逐 bucket 切换 RenderParams（把 bucket id 传给 shader）。
            if self.gpu_enabled {
                pass.set_pipeline(&self.gpu_render_pipeline);
                for b in 0..GPU_BUCKETS {
                    if let Some((vb, ib, _)) = &self.gpu_shape_geometry[b] {
                        pass.set_bind_group(0, &self.gpu_render_bg, &[(b * 256) as u32]);
                        pass.set_vertex_buffer(0, vb.slice(..));
                        pass.set_index_buffer(ib.slice(..), wgpu::IndexFormat::Uint32);
                        pass.draw_indexed_indirect(&self.gpu_args_buffer, (b * 5 * 4) as u64);
                    }
                }
            }

            pass.set_pipeline(&self.gbuffer_pipeline);
            // 视锥剔除：跳过相机视锥外的 mesh（不改变可见像素，只减少 draw call）
            let cull_visible = &self.cull_visible;
            let gpu_meshes = &self.gpu_mesh_indices;
            for i in 0..self.meshes.len() {
                if !cull_visible.get(i).copied().unwrap_or(true) { continue; }
                // GPU-driven 接管的 mesh 不再由 CPU 提交（避免重复绘制）
                if self.gpu_enabled && gpu_meshes.binary_search(&i).is_ok() { continue; }
                let offset = ((i * 2) * UNIFORM_STRIDE) as u32;
                pass.set_bind_group(0, &self.meshes[i].pbr_bind_group, &[offset]);
                pass.set_vertex_buffer(0, self.meshes[i].vertex_buffer.slice(..));
                pass.set_index_buffer(self.meshes[i].index_buffer.slice(..), wgpu::IndexFormat::Uint32);
                pass.draw_indexed(0..self.meshes[i].index_count, 0, 0..1);
            }
        }

        // HZB 深度金字塔：调试模式 或 遮挡剔除开启时生成。
        // 注意：此时生成的 HZB 供【下一帧】的 cull compute 读（temporal HZB，避免读写同一帧 depth）。
        if self.scene.hzb_debug || self.scene.occlusion_culling {
            for mip in 0..self.hzb_views.len() {
                let (pipeline, bg) = if mip == 0 {
                    (&self.hzb_pipeline_depth, &self.hzb_bg_depth)
                } else {
                    (&self.hzb_pipeline_down, &self.hzb_bg_down[mip - 1])
                };
                let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                    label: Some("HZB Pass"),
                    color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                        view: &self.hzb_views[mip], depth_slice: None, resolve_target: None,
                        // clear=1.0（最远）：未覆盖区域视为不遮挡，保守
                        ops: wgpu::Operations { load: wgpu::LoadOp::Clear(wgpu::Color::WHITE), store: wgpu::StoreOp::Store },
                    })],
                    depth_stencil_attachment: None,
                    timestamp_writes: None, occlusion_query_set: None, multiview_mask: None,
                });
                pass.set_pipeline(pipeline);
                pass.set_bind_group(0, bg, &[]);
                pass.draw(0..3, 0..1);
            }
        }

        // Pass 3: SSAO — 从 GBuffer+深度算接触阴影（单通道 AO 纹理）
        // ao_intensity=0 时 SSAO shader 的 mix(1.0, ao, 0) 恒输出 1.0（无遮挡），
        // 此时整条地平线搜索白跑。跳过并清成 1.0 即可，画面完全等价。
        if self.scene.ao_intensity > 0.0 {
            self.fullscreen_pass(&mut encoder, "SSAO Pass", &self.ssao_pipeline, &self.targets.ssao_bg, &self.targets.ao_view);
        } else {
            let pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                label: Some("AO Clear (disabled)"),
                color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                    view: &self.targets.ao_view, depth_slice: None, resolve_target: None,
                    ops: wgpu::Operations {
                        load: wgpu::LoadOp::Clear(wgpu::Color { r: 1.0, g: 0.0, b: 0.0, a: 1.0 }),
                        store: wgpu::StoreOp::Store,
                    },
                })],
                depth_stencil_attachment: None,
                timestamp_writes: None, occlusion_query_set: None, multiview_mask: None,
            });
            drop(pass); // 空 pass 只做 clear，无需 draw
        }
        // v4.0 RT 阴影诊断：ray query 查 TLAS，输出逐像素 visibility（默认关闭）。
        // Lighting pass 通过 binding 13 采样，真正参与 BRDF 阴影合成。
        if self.scene.rt_shadow_debug {
            if let (Some(rs), Some(pipe), Some(bgl)) = (
                &self.ray_scene, &self.rt_shadow_pipeline, &self.rt_shadow_bgl) {
                let bg = self.device.create_bind_group(&wgpu::BindGroupDescriptor {
                    label: Some("RT Shadow BG"),
                    layout: bgl,
                    entries: &[
                        wgpu::BindGroupEntry { binding: 0, resource: self.rt_shadow_uniform.as_entire_binding() },
                        wgpu::BindGroupEntry { binding: 1,
                            resource: wgpu::BindingResource::TextureView(&self.targets.depth_view) },
                        wgpu::BindGroupEntry { binding: 2,
                            resource: wgpu::BindingResource::Sampler(&self.linear_sampler) },
                    ],
                });
                let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
                    label: Some("RT Shadow Pass"),
                    color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                        // v4.1：输出到独立 R8 visibility 纹理，不再覆盖 HDR 画面。
                        // Lighting pass 通过 binding 13 采样，真正参与 BRDF 阴影合成。
                        view: &self.targets.rt_shadow_view, depth_slice: None, resolve_target: None,
                        ops: wgpu::Operations { load: wgpu::LoadOp::Clear(wgpu::Color { r: 1.0, g: 0.0, b: 0.0, a: 1.0 }),
                            store: wgpu::StoreOp::Store },
                    })],
                    depth_stencil_attachment: None,
                    timestamp_writes: self.pass_timestamps("RT Shadow Debug Pass"),
                    occlusion_query_set: None, multiview_mask: None,
                });
                pass.set_pipeline(pipe);
                pass.set_bind_group(0, &bg, &[]);
                pass.set_bind_group(1, rs.bind_group(), &[]);
                pass.draw(0..3, 0..1);
            }
        }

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
                timestamp_writes: self.pass_timestamps("Particle Pass"), occlusion_query_set: None, multiview_mask: None,
            });
            pass.set_pipeline(&self.particle_pipeline);
            pass.set_bind_group(0, &self.particle_bg, &[]);
            pass.draw(0..6, 0..self.particle_count);
        }

        // ── 链式后处理（PostChain + transient 纹理池）──
        // current = 当前有效场景色；slot = 它在池中的索引（None 表示 hdr_view）。
        // 每个 pass 输出到 (slot+1)%3，保证读写不是同一张；禁用的 pass 整段跳过，current 不变。
        // 3 张池替代原 8 张独立纹理（UE RDG transient aliasing 缩小版）。
        let t = &self.targets;
        let mut current: &wgpu::TextureView = &t.hdr_view;
        let mut slot: Option<usize> = None;
        let next_slot = |s: Option<usize>| (s.unwrap_or(2) + 1) % 3;
        let glass_enabled = self.scene.entities.iter().any(|e| e.glass > 0.0);

        // 后处理链（SRP 缩小版）：按 post.pass_order 顺序执行。
        // 默认顺序与旧版逐字一致（零回归）；AI 可在场景 JSON 里重排/删项编排管线。
        const DEFAULT_ORDER: [&str; 6] = ["ssr", "ssgi", "glass", "fog", "motion_blur", "dof"];
        let order: Vec<&str> = if self.scene.pass_order.is_empty() {
            DEFAULT_ORDER.to_vec()
        } else {
            self.scene.pass_order.iter().map(String::as_str).collect()
        };
        let mut executed: Vec<&str> = Vec::new();
        for name in order {
            match name {
                // SSR：屏幕空间反射
                "ssr" if self.scene.ssr_intensity > 0.0 => {
                    let out = next_slot(slot);
                    let bg = self.make_chain_bg(ChainPass::Ssr, current, None);
                    self.fullscreen_pass(&mut encoder, "SSR Pass", &self.ssr_pipeline, &bg, &t.chain_views[out]);
                    current = &t.chain_views[out]; slot = Some(out);
                    executed.push(name);
                }
                // SSGI：raw → à-trous 降噪 → composite。三步读写均不同纹理。
                "ssgi" if self.scene.ssgi_intensity > 0.0 => {
                    let n1 = next_slot(slot);
                    let n2 = next_slot(Some(n1));
                    let bg = self.make_chain_bg(ChainPass::SsgiRaw, current, None);
                    self.fullscreen_pass(&mut encoder, "SSGI Raw Pass", &self.ssgi_raw_pipeline, &bg, &t.chain_views[n1]);
                    let bg = self.make_chain_bg(ChainPass::SsgiAtrous, &t.chain_views[n1], None);
                    self.fullscreen_pass(&mut encoder, "SSGI Atrous Pass", &self.ssgi_atrous_pipeline, &bg, &t.chain_views[n2]);
                    let bg = self.make_chain_bg(ChainPass::SsgiComposite, current, Some(&t.chain_views[n2]));
                    self.fullscreen_pass(&mut encoder, "SSGI Composite Pass", &self.ssgi_composite_pipeline, &bg, &t.chain_views[n1]);
                    current = &t.chain_views[n1]; slot = Some(n1);
                    executed.push(name);
                }
                // Glass：屏幕空间折射（无玻璃实体时跳过，shader 本就直通）
                "glass" if glass_enabled => {
                    let out = next_slot(slot);
                    let bg = self.make_chain_bg(ChainPass::Glass, current, None);
                    self.fullscreen_pass(&mut encoder, "Glass Pass", &self.glass_pipeline, &bg, &t.chain_views[out]);
                    current = &t.chain_views[out]; slot = Some(out);
                    executed.push(name);
                }
                // Volumetric Fog：ray marching + 方向光散射
                "fog" if self.scene.fog_density > 0.0 => {
                    let out = next_slot(slot);
                    let bg = self.make_chain_bg(ChainPass::Fog, current, None);
                    self.fullscreen_pass(&mut encoder, "Volumetric Fog Pass", &self.fog_pipeline, &bg, &t.chain_views[out]);
                    current = &t.chain_views[out]; slot = Some(out);
                    executed.push(name);
                }
                // Motion Blur：深度重投影（默认关闭）
                "motion_blur" if self.scene.motion_blur_enabled => {
                    let out = next_slot(slot);
                    let bg = self.make_chain_bg(ChainPass::MotionBlur, current, None);
                    self.fullscreen_pass(&mut encoder, "Motion Blur Pass", &self.motion_blur_pipeline, &bg, &t.chain_views[out]);
                    current = &t.chain_views[out]; slot = Some(out);
                    executed.push(name);
                }
                // DOF：带符号 CoC 景深（默认关闭）
                "dof" if self.scene.dof_enabled => {
                    let out = next_slot(slot);
                    let bg = self.make_chain_bg(ChainPass::Dof, current, None);
                    self.fullscreen_pass(&mut encoder, "DOF Pass", &self.dof_pipeline, &bg, &t.chain_views[out]);
                    current = &t.chain_views[out];
                    executed.push(name);
                }
                // 名字不认识或前置条件不满足：跳过（不静默报错，trace 里能看到）
                _ => {}
            }
        }
        let _ = executed; // trace 用：实际执行的 pass 序列

        // TAA：当前帧 + 历史 → taa_view。source 用 current（链末端）。
        // taa_enabled=false 时 TAA shader 只是直通拷 current（params.y=0 早退），
        // 但这个全屏 pass 实测要 3.8ms。现在直接跳过：下游 bg 改绑 current，
        // 无需 taa_view 这个中间站。
        let post_bgs: Option<(wgpu::BindGroup, wgpu::BindGroup, wgpu::BindGroup)>;
        if self.taa_enabled {
            let hist_slot = (self.frame_index % 2) as usize;
            let bg = self.make_chain_bg(ChainPass::Taa, current, Some(&t.history_views[1 - hist_slot]));
            self.fullscreen_pass(&mut encoder, "TAA Pass", &self.taa_pipeline, &bg, &t.taa_view);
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
            post_bgs = None; // 用 Targets 里预建的 bg（绑 taa_view）
        } else {
            // 跳过 TAA：下游三个 bg 按运行时 current 重建。
            post_bgs = Some(self.make_post_input_bgs(current));
        }
        let (exp_lum_bg, bright_bg, composite_bg) = match &post_bgs {
            Some((e, b, c)) => (e, b, c),
            None => (&self.targets.exposure_bg_lum, &self.targets.bright_bg, &self.targets.composite_bg),
        };
        // Pass 4d-4e: Eye Adaptation — 亮度降采样 → 对数域自适应 → 1x1 曝光
        // auto_exposure=false 时 fs_adapt 直接返回固定曝光、不读 luminance，
        // 这个 pass 的输出完全没用——实测占 demo 场景 ~15% GPU 时间，跳过。
        if self.scene.auto_exposure {
            self.fullscreen_pass(&mut encoder, "Luminance Pass", &self.exposure_lum_pipeline,
                                 exp_lum_bg, &self.targets.lum_view);
        }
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

        // Bloom：Bright+BlurH 合并为单 pass（读 taa → 写 blur_view），再 BlurV → bright_view。
        // bloom_intensity=0 时 composite 的 bloom 采样已在 shader 里短路，
        // 这两个 pass 的输出乘 0 丢弃——实测占 demo 场景 ~26% GPU 时间，跳过。
        if self.scene.bloom_intensity > 0.0 {
            self.fullscreen_pass(&mut encoder, "Bright+BlurH Pass", &self.bright_pipeline, bright_bg, &self.targets.blur_view);
            self.fullscreen_pass(&mut encoder, "Blur V Pass", &self.blur_v_pipeline, &self.targets.blur_v_bg, &self.targets.bright_view);
        }
        // Composite → (FXAA) → final_view。FXAA 关闭时直出 final_view，零额外开销。
        // FXAA 开启时先写 LDR 中间纹理，再 FXAA 输出到 final_view（对标 UE：tonemap 后做 AA）。
        let t = &self.targets;
        if self.scene.fxaa_enabled {
            self.fullscreen_pass(&mut encoder, "Composite Pass", &self.composite_pipeline, composite_bg, &t.ldr_view);
            self.fullscreen_pass(&mut encoder, "FXAA Pass", &self.fxaa_pipeline, &t.fxaa_bg, final_view);
        } else {
            self.fullscreen_pass(&mut encoder, "Composite Pass", &self.composite_pipeline, composite_bg, final_view);
        }

        // HZB 调试可视化：直接覆盖 final_view 显示金字塔 mip2
        if self.scene.hzb_debug {
            self.fullscreen_pass(&mut encoder, "HZB Debug Pass", &self.hzb_debug_pipeline, &self.hzb_debug_bg, final_view);
        }

        // v8.0 HUD overlay（可选）：scene 有 hud 条目才画，否则零开销
        self.draw_hud(&mut encoder, final_view);

        // GPU profiling：把 timestamp query resolve 到 readback buffer（异步 map 在 render_to_png 里）
        if let Some(p) = &self.profiler { p.resolve(&mut encoder); }
        self.queue.submit(std::iter::once(encoder.finish()));
    }

    /// v8.0：把 scene.hud 合成到 RGBA 纹理，在 composite 之后以 LoadOp::Load 叠加。
    /// 没有任何 hud 条目时直接返回——不创建资源、不占 GPU 时间。
    fn draw_hud(&mut self, encoder: &mut wgpu::CommandEncoder, final_view: &wgpu::TextureView) {
        if self.scene.hud.is_empty() { return; }
        let (w, h) = (self.targets.width.max(1), self.targets.height.max(1));
        // 尺寸变化或首次使用 → 重建资源
        let need_rebuild = self.hud.as_ref().map(|r| r.width != w || r.height != h).unwrap_or(true);
        if need_rebuild {
            let texture = self.device.create_texture(&wgpu::TextureDescriptor {
                label: Some("HUD Overlay Texture"),
                size: wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
                mip_level_count: 1, sample_count: 1,
                dimension: wgpu::TextureDimension::D2,
                format: wgpu::TextureFormat::Rgba8Unorm,
                usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
                view_formats: &[],
            });
            let view = texture.create_view(&wgpu::TextureViewDescriptor::default());
            let sampler = self.device.create_sampler(&wgpu::SamplerDescriptor {
                label: Some("HUD Sampler"), mag_filter: wgpu::FilterMode::Nearest,
                min_filter: wgpu::FilterMode::Nearest, ..Default::default()
            });
            let bgl = self.device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
                label: Some("HUD BGL"),
                entries: &[
                    wgpu::BindGroupLayoutEntry { binding: 0, visibility: wgpu::ShaderStages::FRAGMENT,
                        ty: wgpu::BindingType::Texture { sample_type: wgpu::TextureSampleType::Float { filterable: true },
                            view_dimension: wgpu::TextureViewDimension::D2, multisampled: false }, count: None },
                    wgpu::BindGroupLayoutEntry { binding: 1, visibility: wgpu::ShaderStages::FRAGMENT,
                        ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering), count: None },
                ],
            });
            let bind_group = self.device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some("HUD BG"), layout: &bgl,
                entries: &[wgpu::BindGroupEntry { binding: 0, resource: wgpu::BindingResource::TextureView(&view) },
                           wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::Sampler(&sampler) }],
            });
            let module = self.device.create_shader_module(wgpu::ShaderModuleDescriptor {
                label: Some("HUD Shader"), source: wgpu::ShaderSource::Wgsl(HUD_SHADER.into()),
            });
            let layout = self.device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
                label: Some("HUD Layout"), bind_group_layouts: &[Some(&bgl)], immediate_size: 0,
            });
            let pipeline = self.device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
                label: Some("HUD Pipeline"), layout: Some(&layout),
                vertex: wgpu::VertexState { module: &module, entry_point: Some("vs_fullscreen"),
                                            buffers: &[], compilation_options: Default::default() },
                fragment: Some(wgpu::FragmentState {
                    module: &module, entry_point: Some("fs_hud"), compilation_options: Default::default(),
                    targets: &[Some(wgpu::ColorTargetState {
                        format: self.hud_format,
                        blend: Some(wgpu::BlendState::ALPHA_BLENDING),
                        write_mask: wgpu::ColorWrites::ALL,
                    })],
                }),
                primitive: wgpu::PrimitiveState::default(),
                depth_stencil: None, multisample: wgpu::MultisampleState::default(),
                multiview_mask: None, cache: None,
            });
            self.hud = Some(HudRes { texture, view, bind_group, pipeline, width: w, height: h });
        }
        // CPU 合成文字并上传
        let texts: Vec<engine_hud::HudText> = self.scene.hud.iter().map(|h| engine_hud::HudText {
            id: h.id.clone(), text: h.text.clone(), x: h.x, y: h.y,
            scale: h.scale.max(1.0), color: h.color, bg: h.bg,
        }).collect();
        let px = engine_hud::compose_canvas(&texts, w as usize, h as usize, 2);
        let res = self.hud.as_ref().unwrap();
        self.queue.write_texture(
            wgpu::TexelCopyTextureInfo { texture: &res.texture, mip_level: 0, origin: wgpu::Origin3d::ZERO,
                                     aspect: wgpu::TextureAspect::All },
            &px,
            wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(w * 4), rows_per_image: Some(h) },
            wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
        );
        // LoadOp::Load：保留底图，alpha blend 叠加文字
        let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
            label: Some("HUD Pass"),
            color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                view: final_view, depth_slice: None, resolve_target: None,
                ops: wgpu::Operations { load: wgpu::LoadOp::Load, store: wgpu::StoreOp::Store },
            })],
            depth_stencil_attachment: None, timestamp_writes: None,
            occlusion_query_set: None, multiview_mask: None,
        });
        pass.set_pipeline(&res.pipeline);
        pass.set_bind_group(0, &res.bind_group, &[]);
        pass.draw(0..3, 0..1);
    }

    /// 输出 GPU pass 耗时（离屏渲染后调用）
    pub fn report_gpu_stats(&self) {
        if let Some(p) = &self.profiler { p.report(&self.device); }
    }

    /// v9.1: 渲染器构造耗时（ms）。启动预算的硬数据来源，
    /// 调用方配合 adapter/device/首帧打点可拼出完整启动画像。
    pub fn creation_ms(&self) -> f64 { self.creation_ms }

    /// 为链式 pass 运行时创建 bind group：source 是当前有效上游，其余固定资源取 self/targets。
    /// 这是 UE RDG "pass 声明输入 + 依赖重连" 的缩小版——不再预创建 N 个 source 变体。
    /// second 参数：TAA 时是 history view，SSGI composite 时是降噪间接光 view（互斥复用）
    /// TAA 关闭时，下游曝光/bloom/composite 要直接读 chain 末端（而非固定的 taa_view）。
    /// 这些 bind group 在 create_targets 时硬绑了 taa_view，这里按运行时 source 重建。
    /// 沿用 make_chain_bg 的运行时创建模式（每帧 3 个 bg，开销可忽略）。
    fn make_post_input_bgs(&self, source: &wgpu::TextureView) -> (wgpu::BindGroup, wgpu::BindGroup, wgpu::BindGroup) {
        let t = &self.targets;
        fn tv<'a>(v: &'a wgpu::TextureView) -> wgpu::BindingResource<'a> { wgpu::BindingResource::TextureView(v) }
        let exposure_lum = self.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("Exposure Lum BG (dynamic source)"), layout: &self.exposure_bgl,
            entries: &[
                wgpu::BindGroupEntry { binding: 0, resource: self.exposure_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::Sampler(&self.linear_sampler) },
                wgpu::BindGroupEntry { binding: 2, resource: tv(source) },
                wgpu::BindGroupEntry { binding: 3, resource: tv(&t.exposure_views[0]) },
            ],
        });
        let make_post = |label: &str, src: &wgpu::TextureView, bloom: &wgpu::TextureView,
                         exp: &wgpu::TextureView| {
            self.device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some(label), layout: &self.post_bgl,
                entries: &[
                    wgpu::BindGroupEntry { binding: 0, resource: self.post_buffer.as_entire_binding() },
                    wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::Sampler(&self.linear_sampler) },
                    wgpu::BindGroupEntry { binding: 2, resource: tv(src) },
                    wgpu::BindGroupEntry { binding: 3, resource: tv(bloom) },
                    wgpu::BindGroupEntry { binding: 4, resource: tv(exp) },
                    wgpu::BindGroupEntry { binding: 5, resource: tv(&self.lut_view) },
                ],
            })
        };
        let bright = make_post("Bright BG (dynamic source)", source, source, &t.exposure_views[0]);
        let exposure_current_view = t.exposure_current_texture.create_view(&wgpu::TextureViewDescriptor::default());
        let composite = make_post("Composite BG (dynamic source)", source, &t.bright_view, &exposure_current_view);
        (exposure_lum, bright, composite)
    }

    fn make_chain_bg(&self, pass: ChainPass, source: &wgpu::TextureView,
                     second: Option<&wgpu::TextureView>) -> wgpu::BindGroup {
        let t = &self.targets;
        fn tv<'a>(v: &'a wgpu::TextureView) -> wgpu::BindingResource<'a> { wgpu::BindingResource::TextureView(v) }
        let (label, layout, entries): (&str, &wgpu::BindGroupLayout, Vec<wgpu::BindGroupEntry>) = match pass {
            ChainPass::Ssr => ("SSR BG", &self.ssr_bgl, vec![
                wgpu::BindGroupEntry { binding: 0, resource: self.ssr_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: tv(source) },
                wgpu::BindGroupEntry { binding: 2, resource: tv(&t.gbuffer_a_view) },
                wgpu::BindGroupEntry { binding: 3, resource: tv(&t.gbuffer_b_view) },
                wgpu::BindGroupEntry { binding: 4, resource: tv(&t.depth_view) },
                wgpu::BindGroupEntry { binding: 5, resource: wgpu::BindingResource::Sampler(&self.linear_sampler) },
            ]),
            ChainPass::SsgiRaw | ChainPass::SsgiAtrous | ChainPass::SsgiComposite => {
                let indirect = if pass == ChainPass::SsgiComposite {
                    second.expect("SSGI composite 需要降噪间接光 view")
                } else { &t.gbuffer_b_view };
                ("SSGI BG", &self.ssgi_bgl, vec![
                    wgpu::BindGroupEntry { binding: 0, resource: self.ssgi_buffer.as_entire_binding() },
                    wgpu::BindGroupEntry { binding: 1, resource: tv(source) },
                    wgpu::BindGroupEntry { binding: 2, resource: tv(indirect) },
                    wgpu::BindGroupEntry { binding: 3, resource: tv(&t.gbuffer_a_view) },
                    wgpu::BindGroupEntry { binding: 4, resource: tv(&t.gbuffer_c_view) },
                    wgpu::BindGroupEntry { binding: 5, resource: tv(&t.depth_view) },
                    wgpu::BindGroupEntry { binding: 6, resource: wgpu::BindingResource::Sampler(&self.linear_sampler) },
                ])
            }
            ChainPass::Glass => ("Glass BG", &self.glass_bgl, vec![
                wgpu::BindGroupEntry { binding: 0, resource: self.glass_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: tv(source) },
                wgpu::BindGroupEntry { binding: 2, resource: tv(&t.gbuffer_a_view) },
                wgpu::BindGroupEntry { binding: 3, resource: tv(&t.gbuffer_c_view) },
                wgpu::BindGroupEntry { binding: 4, resource: tv(&t.depth_view) },
                wgpu::BindGroupEntry { binding: 5, resource: wgpu::BindingResource::Sampler(&self.linear_sampler) },
            ]),
            ChainPass::Fog => ("Fog BG", &self.fog_bgl, vec![
                wgpu::BindGroupEntry { binding: 0, resource: self.fog_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: tv(source) },
                wgpu::BindGroupEntry { binding: 2, resource: tv(&t.depth_view) },
                wgpu::BindGroupEntry { binding: 3, resource: tv(&self.shadow_view) },
                wgpu::BindGroupEntry { binding: 4, resource: wgpu::BindingResource::Sampler(&self.shadow_sampler) },
            ]),
            ChainPass::MotionBlur => ("Motion Blur BG", &self.motion_blur_bgl, vec![
                wgpu::BindGroupEntry { binding: 0, resource: self.motion_blur_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: tv(source) },
                wgpu::BindGroupEntry { binding: 2, resource: tv(&t.depth_view) },
                wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::Sampler(&self.linear_sampler) },
            ]),
            ChainPass::Dof => ("DOF BG", &self.dof_bgl, vec![
                wgpu::BindGroupEntry { binding: 0, resource: self.dof_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: tv(source) },
                wgpu::BindGroupEntry { binding: 2, resource: tv(&t.depth_view) },
                wgpu::BindGroupEntry { binding: 3, resource: wgpu::BindingResource::Sampler(&self.linear_sampler) },
            ]),
            ChainPass::Taa => ("TAA BG", &self.taa_bgl, vec![
                wgpu::BindGroupEntry { binding: 0, resource: self.taa_buffer.as_entire_binding() },
                wgpu::BindGroupEntry { binding: 1, resource: tv(source) },
                wgpu::BindGroupEntry { binding: 2, resource: tv(second.expect("TAA 需要 history view")) },
                wgpu::BindGroupEntry { binding: 3, resource: tv(&t.depth_view) },
                wgpu::BindGroupEntry { binding: 4, resource: wgpu::BindingResource::Sampler(&self.linear_sampler) },
            ]),
        };
        self.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some(label), layout, entries: &entries,
        })
    }

    /// GPU profiling：pass 的 begin/end timestamp 描述符（无 profiler 时 None）
    fn pass_timestamps(&self, label: &str) -> Option<wgpu::RenderPassTimestampWrites<'_>> {
        self.profiler.as_ref().map(|p| {
            p.register(label);
            wgpu::RenderPassTimestampWrites {
                query_set: &p.query_set,
                beginning_of_pass_write_index: p.query_begin(label),
                end_of_pass_write_index: p.query_end(label),
            }
        })
    }

    fn fullscreen_pass(&self, encoder: &mut wgpu::CommandEncoder, label: &str, pipeline: &wgpu::RenderPipeline, bg: &wgpu::BindGroup, view: &wgpu::TextureView) {
        let timestamp_writes = self.pass_timestamps(label);
        let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
            label: Some(label),
            color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                view, depth_slice: None, resolve_target: None,
                ops: wgpu::Operations { load: wgpu::LoadOp::Clear(wgpu::Color::BLACK), store: wgpu::StoreOp::Store },
            })],
            depth_stencil_attachment: None,
            timestamp_writes, occlusion_query_set: None, multiview_mask: None,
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
        // 视锥剔除诊断：AI 可据此判断场景规模是否触及 CPU 提交上限
        let total_meshes = self.cull_visible.len();
        if total_meshes > 0 {
            let visible = self.last_culled;
            println!("CULL_JSON:{{\"total\":{},\"visible\":{},\"culled\":{},\"ratio\":{:.4},\"enabled\":{},\"gpu_driven\":{},\"gpu_instanced\":{}}}",
                     total_meshes, visible, total_meshes - visible,
                     visible as f64 / total_meshes as f64, self.scene.frustum_culling,
                     self.gpu_enabled, if self.gpu_enabled { self.gpu_mesh_indices.len() } else { 0 });
        }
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
        let mut e = engine_scene::Scene::load(&std::path::Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap().join("scenes/demo.json"))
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
            free_eye: None,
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
        let scene = engine_scene::Scene {
            name: "test".into(),
            camera_distance: 20.0, camera_height: 8.0, camera_target_y: 3.0, camera_yaw: 0.0,
            camera_path: vec![], camera_path_duration: 3.0, camera_path_loop: false,
            runtime_eye: None, runtime_target: None,
            camera_far: 100.0, camera_near: 0.1, shadow_extent_max: 120.0,
            fov: 60.0, orbit_speed: 0.0,
            light_dir: [0.5, 0.85, 0.3], light_color: [1.0; 3], light_intensity: 4.0,
            sun_disc: 1.0, fog_color: [0.7; 3], fog_density: 0.02,
            bloom_threshold: 0.7, bloom_intensity: 1.0, exposure: 1.0,
            color_slope: [1.0, 1.0, 1.0], color_offset: [0.0, 0.0, 0.0], color_power: [1.0, 1.0, 1.0],
            color_saturation: 1.0, color_contrast: 1.0, color_temperature: 0.0, fxaa_enabled: false,
            tone_mapper: 0, agx_look: 0,
            contact_shadow_enabled: false, contact_shadow_length: 0.5, contact_shadow_steps: 12, contact_shadow_strength: 0.8,
            lut_file: None, lut_intensity: 1.0, hzb_debug: false, rt_shadow_debug: false, frustum_culling: true, gpu_driven: true, gpu_skinning: true, merge_submeshes: true, occlusion_culling: true, soft_shadow: false, csm_enabled: false,
            ao_intensity: 0.8, ao_radius: 2.0, ao_fade: 0.01, taa_enabled: true,
            auto_exposure: true, exposure_min: 0.01, exposure_max: 8.0,
            exposure_speed_up: 3.0, exposure_speed_down: 1.0, exposure_key: 0.4,
            ssr_intensity: 0.0, ssr_max_roughness: 0.5, ssr_step: 0.35,
            ssr_thickness: 0.3, ssr_max_distance: 30.0,
            ssgi_intensity: 0.0, ssgi_distance: 14.0, ssgi_step: 0.35, ssgi_thickness: 0.55, ssgi_denoise: 2,
            glass_ior: 1.45, glass_dispersion: 0.06, glass_blur: 3.0, glass_thickness: 0.55,
            sky: engine_scene::SkyConfig {
                procedural: false, time_of_day: 12.0, cycle_speed: 0.0,
                cloud_cover: 0.35, cloud_speed: 0.4, star_intensity: 1.0, turbidity: 1.0,
            },
            particles: vec![], particle_intensity: 1.0,
            hud: vec![],  // P1b Scene.hud 字段补齐（历史测试构造漏更新）
            pass_order: vec![],
            motion_blur_enabled: false, motion_blur_intensity: 0.55,
            motion_blur_samples: 12, motion_blur_dt: 1.0 / 24.0,
            fog_height_falloff: 0.08, fog_scatter_g: 0.4, fog_inscatter: 1.0,
            fog_start: 1.0, fog_max_distance: 60.0, fog_steps: 16,
            env_map: None, env_intensity: 1.0,
            dof_enabled: false, dof_focus_distance: 12.0, dof_aperture: 8.0, dof_max_coc: 12.0,
            sky_horizon: [0.72,0.80,0.86], sky_zenith: [0.16,0.34,0.60],
            ambient_sky: [0.45,0.58,0.72], ambient_ground: [0.18,0.15,0.12],
            point_lights: vec![],
            decals: vec![],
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
