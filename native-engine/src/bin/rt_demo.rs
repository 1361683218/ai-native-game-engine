//! 硬件光追演示：加载真实 glTF 场景，建 BLAS/TLAS，用 ray query 输出 RT 阴影图。
//! 与 rt_probe 不同：这里用真实资产（默认 Sponza），证明硬件 RT 能处理真实高模。
//!
//! 运行：cargo run --release --bin rt_demo -- <gltf路径> <输出png>
//! 例：  cargo run --release --bin rt_demo -- assets/models/sponza/Sponza.gltf /tmp/rt_sponza.png

use std::path::Path;
use wgpu::util::DeviceExt;

const SHADER: &str = include_str!("../shaders/rt_demo.wgsl");

#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct RtUniforms {
    camera_right: [f32; 4],   // xyz=right, w=tanHalfFov*aspect
    camera_up: [f32; 4],      // xyz=up, w=tanHalfFov
    camera_fwd: [f32; 4],     // xyz=forward, w=未用
    camera_pos: [f32; 4],
    light_dir: [f32; 4],      // 指向光源
    params: [f32; 4],         // x=阴影最大距离, y=场景缩放, z=frame, w=未用
}

fn cross(a: [f32; 3], b: [f32; 3]) -> [f32; 3] {
    [a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]]
}
fn normalize(v: [f32; 3]) -> [f32; 3] {
    let l = (v[0]*v[0]+v[1]*v[1]+v[2]*v[2]).sqrt().max(1e-6);
    [v[0]/l, v[1]/l, v[2]/l]
}
fn look_at(eye: [f32; 3], target: [f32; 3]) -> [[f32; 4]; 4] {
    let f = normalize([target[0]-eye[0], target[1]-eye[1], target[2]-eye[2]]);
    let s = normalize(cross(f, [0.0, 1.0, 0.0]));
    let u = cross(s, f);
    [
        [s[0], u[0], -f[0], 0.0],
        [s[1], u[1], -f[1], 0.0],
        [s[2], u[2], -f[2], 0.0],
        [-(s[0]*eye[0]+s[1]*eye[1]+s[2]*eye[2]),
         -(u[0]*eye[0]+u[1]*eye[1]+u[2]*eye[2]),
          f[0]*eye[0]+f[1]*eye[1]+f[2]*eye[2], 1.0],
    ]
}
fn perspective(fov: f32, aspect: f32, near: f32, far: f32) -> [[f32; 4]; 4] {
    let t = 1.0 / (fov * 0.5).tan();
    let mut m = [[0.0_f32; 4]; 4];
    m[0][0] = t / aspect; m[1][1] = t;
    m[2][2] = far / (far - near); m[2][3] = 1.0;
    m[3][2] = -far * near / (far - near);
    m
}
fn mul(a: &[[f32; 4]; 4], b: &[[f32; 4]; 4]) -> [[f32; 4]; 4] {
    let mut o = [[0.0_f32; 4]; 4];
    for c in 0..4 { for r in 0..4 { for k in 0..4 { o[c][r] += a[k][r] * b[c][k]; } } }
    o
}
fn invert(m: &[[f32; 4]; 4]) -> [[f32; 4]; 4] {
    let mut a = [[0.0_f32; 8]; 4];
    for r in 0..4 { for c in 0..4 { a[r][c] = m[c][r]; } a[r][4+r] = 1.0; }
    for i in 0..4 {
        let p = (i..4).max_by(|&x, &y| a[x][i].abs().partial_cmp(&a[y][i].abs()).unwrap()).unwrap();
        a.swap(i, p);
        let d = a[i][i];
        if d.abs() < 1e-9 { return [[0.0; 4]; 4]; }
        for c in 0..8 { a[i][c] /= d; }
        for r in 0..4 { if r != i { let f = a[r][i]; for c in 0..8 { a[r][c] -= f * a[i][c]; } } }
    }
    let mut o = [[0.0_f32; 4]; 4];
    for r in 0..4 { for c in 0..4 { o[c][r] = a[r][4+c]; } }
    o
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    // 位置参数：模型路径、输出路径；可选 --camera <name> --size WxH --t <0..1>
    let mut positional: Vec<&str> = Vec::new();
    let mut camera_name = "colonnade".to_string();
    let mut size = (1280u32, 720u32);
    let mut i = 1usize;
    while i < args.len() {
        match args[i].as_str() {
            "--camera" => { if let Some(v) = args.get(i+1) { camera_name = v.clone(); } i += 2; }
            "--size" => {
                if let Some(v) = args.get(i+1) {
                    let parts: Vec<&str> = v.split('x').collect();
                    if parts.len() == 2 {
                        size = (parts[0].parse().unwrap_or(1280), parts[1].parse().unwrap_or(720));
                    }
                }
                i += 2;
            }
            a if a.starts_with("--") => { i += 1; }
            a => { positional.push(a); i += 1; }
        }
    }
    let model_path = positional.get(0).copied().unwrap_or("assets/models/sponza/Sponza.gltf");
    let out_path = positional.get(1).copied().unwrap_or("/tmp/ue_review/rt_sponza.png");
    pollster::block_on(run(model_path, out_path, &camera_name, size));
}

async fn run(model_path: &str, out_path: &str, camera_name: &str, size: (u32, u32)) {
    // 直接解析 glTF JSON + bin（rt_demo 独立 bin，不依赖 main.rs 的模块）。
    // 支持 Sponza 这种单 node + 多 primitive 的静态场景。
    let base = Path::new(model_path).parent().unwrap_or(Path::new("."));
    let json: serde_json::Value = serde_json::from_str(
        &std::fs::read_to_string(model_path).expect("读 gltf 失败")).expect("解析 gltf 失败");
    let bin_uri = json["buffers"][0]["uri"].as_str().unwrap_or("");
    let bin = std::fs::read(base.join(bin_uri)).expect("读 bin 失败");
    println!("MODEL: {} meshes, {} accessors", json["meshes"].as_array().map_or(0, |a| a.len()),
             json["accessors"].as_array().map_or(0, |a| a.len()));

    let instance = wgpu::Instance::new(wgpu::InstanceDescriptor::new_without_display_handle());
    let adapter = instance.request_adapter(&wgpu::RequestAdapterOptions {
        power_preference: wgpu::PowerPreference::HighPerformance, ..Default::default()
    }).await.expect("no adapter");
    if !adapter.features().contains(wgpu::Features::EXPERIMENTAL_RAY_QUERY) {
        println!("SKIP: 不支持硬件光追"); return;
    }
    let al = adapter.limits();
    let mut limits = wgpu::Limits::default();
    limits.max_blas_geometry_count = al.max_blas_geometry_count;
    limits.max_blas_primitive_count = al.max_blas_primitive_count;
    limits.max_tlas_instance_count = al.max_tlas_instance_count;
    limits.max_acceleration_structures_per_shader_stage = al.max_acceleration_structures_per_shader_stage;
    let experimental = unsafe { wgpu::ExperimentalFeatures::enabled() };
    let (device, queue) = adapter.request_device(&wgpu::DeviceDescriptor {
        required_features: wgpu::Features::EXPERIMENTAL_RAY_QUERY,
        experimental_features: experimental,
        required_limits: limits,
        ..Default::default()
    }).await.expect("device failed");

    // 把所有 submesh 顶点应用节点变换后合并进一个大位置缓冲；每个 submesh 一个 BLAS geometry。
    let mut positions: Vec<[f32; 3]> = Vec::new();
    let mut indices: Vec<u32> = Vec::new();
    let mut ranges: Vec<(u32, u32, u32, u32)> = Vec::new();
    // glTF accessor → Vec<f32> / Vec<u32>（支持 Float32 位置 + Uint16/32 索引）
    fn read_f32(json: &serde_json::Value, bin: &[u8], idx: usize) -> Vec<f32> {
        let acc = &json["accessors"][idx];
        let count = acc["count"].as_u64().unwrap_or(0) as usize;
        let view = acc["bufferView"].as_u64().unwrap_or(0) as usize;
        let bv = &json["bufferViews"][view];
        let base = bv.get("byteOffset").and_then(|v| v.as_u64()).unwrap_or(0) as usize
                 + acc.get("byteOffset").and_then(|v| v.as_u64()).unwrap_or(0) as usize;
        let stride = bv.get("byteStride").and_then(|v| v.as_u64()).unwrap_or(12) as usize;
        (0..count * 3).map(|i| {
            let off = base + (i / 3) * stride + (i % 3) * 4;
            f32::from_le_bytes([bin[off], bin[off+1], bin[off+2], bin[off+3]])
        }).collect()
    }
    fn read_u32(json: &serde_json::Value, bin: &[u8], idx: usize) -> Vec<u32> {
        let acc = &json["accessors"][idx];
        let count = acc["count"].as_u64().unwrap_or(0) as usize;
        let ct = acc["componentType"].as_u64().unwrap_or(5123);
        let view = acc["bufferView"].as_u64().unwrap_or(0) as usize;
        let bv = &json["bufferViews"][view];
        let base = bv.get("byteOffset").and_then(|v| v.as_u64()).unwrap_or(0) as usize
                 + acc.get("byteOffset").and_then(|v| v.as_u64()).unwrap_or(0) as usize;
        (0..count).map(|i| if ct == 5125 {
            let o = base + i*4;
            u32::from_le_bytes([bin[o],bin[o+1],bin[o+2],bin[o+3]])
        } else {
            let o = base + i*2;
            u16::from_le_bytes([bin[o],bin[o+1]]) as u32
        }).collect()
    }
    // Sponza 根节点 scale=0.008（厘米→米）；场景再放大 12 倍
    let node_scale = json["nodes"][0]["scale"][0].as_f64().unwrap_or(1.0) as f32 * 12.0;
    for prim in json["meshes"][0]["primitives"].as_array().unwrap_or(&vec![]) {
        let pos_idx = prim["attributes"]["POSITION"].as_u64().unwrap_or(0) as usize;
        let flat = read_f32(&json, &bin, pos_idx);
        if flat.len() < 9 { continue; }
        let idx = prim.get("indices").and_then(|v| v.as_u64()).map(|i| read_u32(&json, &bin, i as usize));
        let n = flat.len() / 3;
        let vb = positions.len() as u32;
        let ib = indices.len() as u32;
        for i in 0..n {
            positions.push([flat[i*3]*node_scale, flat[i*3+1]*node_scale, flat[i*3+2]*node_scale]);
        }
        let ids = idx.unwrap_or_else(|| (0..n as u32).collect());
        indices.extend_from_slice(&ids);
        ranges.push((vb, n as u32, ib, ids.len() as u32));
    }
    println!("RT GEOMETRY: {} geometries, {} vertices, {} triangles",
             ranges.len(), positions.len(), indices.len() / 3);

    // 展开三角形顶点表：BLAS primitive_index 全局编号，按 indices 顺序展开一一对应。
    // 同时收集顶点法线（VEC3），shader 用 barycentrics 插值得到平滑法线。
    let mut tri_verts: Vec<[f32; 3]> = Vec::with_capacity(indices.len());
    let mut tri_normals: Vec<[f32; 3]> = Vec::with_capacity(indices.len());
    // 每个 primitive 的顶点法线（按合并后的顶点顺序）
    let mut all_normals: Vec<[f32; 3]> = Vec::new();
    for prim in json["meshes"][0]["primitives"].as_array().unwrap_or(&vec![]) {
        let pos_idx = prim["attributes"]["POSITION"].as_u64().unwrap_or(0) as usize;
        let n = json["accessors"][pos_idx]["count"].as_u64().unwrap_or(0) as usize;
        if let Some(nrm_idx) = prim["attributes"].get("NORMAL").and_then(|v| v.as_u64()) {
            let flat = read_f32(&json, &bin, nrm_idx as usize);
            for i in 0..n.min(flat.len()/3) {
                all_normals.push([flat[i*3], flat[i*3+1], flat[i*3+2]]);
            }
            // 如果 NORMAL 数量不足，补齐
            while all_normals.len() < positions.len() { all_normals.push([0.0, 1.0, 0.0]); }
        } else {
            for _ in 0..n { all_normals.push([0.0, 1.0, 0.0]); }
        }
    }
    while all_normals.len() < positions.len() { all_normals.push([0.0, 1.0, 0.0]); }
    // BLAS 的 primitive_index 是 geometry 内局部编号；用 geometry_index 查这张表得全局三角形基址。
    let mut geo_tri_base: Vec<u32> = Vec::with_capacity(ranges.len());
    let mut running = 0u32;
    for &(_, _, _, ic) in &ranges { geo_tri_base.push(running); running += ic / 3; }
    for &i in &indices {
        tri_verts.push(positions[i as usize]);
        tri_normals.push(all_normals[i as usize]);
    }
    // 加载 Sponza 真实石材贴图（triplanar 采样，避开 barycentrics 顺序问题）
    let tex_path = "assets/models/sponza/7268504077753552595.jpg";
    let tex_img = image::open(tex_path).expect("加载石材贴图失败").to_rgba8();
    let (tw, th) = (tex_img.width(), tex_img.height());
    let albedo_texture = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("RT albedo"), size: wgpu::Extent3d { width: tw, height: th, depth_or_array_layers: 1 },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Rgba8UnormSrgb,
        usage: wgpu::TextureUsages::TEXTURE_BINDING | wgpu::TextureUsages::COPY_DST,
        view_formats: &[],
    });
    queue.write_texture(
        wgpu::TexelCopyTextureInfo { texture: &albedo_texture, mip_level: 0,
            origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All },
        &tex_img,
        wgpu::TexelCopyBufferLayout { offset: 0, bytes_per_row: Some(tw * 4), rows_per_image: Some(th) },
        wgpu::Extent3d { width: tw, height: th, depth_or_array_layers: 1 },
    );
    let albedo_view = albedo_texture.create_view(&Default::default());
    let tex_sampler = device.create_sampler(&wgpu::SamplerDescriptor {
        address_mode_u: wgpu::AddressMode::Repeat, address_mode_v: wgpu::AddressMode::Repeat,
        mag_filter: wgpu::FilterMode::Linear, min_filter: wgpu::FilterMode::Linear,
        ..Default::default()
    });

    let tri_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("RT triangle vertices"), contents: bytemuck::cast_slice(&tri_verts),
        usage: wgpu::BufferUsages::STORAGE,
    });
    let nrm_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("RT triangle normals"), contents: bytemuck::cast_slice(&tri_normals),
        usage: wgpu::BufferUsages::STORAGE,
    });
    let geo_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("RT geometry tri base"), contents: bytemuck::cast_slice(&geo_tri_base),
        usage: wgpu::BufferUsages::STORAGE,
    });
    println!("TRIANGLE_BUFFER: {} triangles", tri_verts.len() / 3);

    let vb = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("RT positions"), contents: bytemuck::cast_slice(&positions),
        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::BLAS_INPUT,
    });
    let ib = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("RT indices"), contents: bytemuck::cast_slice(&indices),
        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::BLAS_INPUT,
    });
    let sizes: Vec<wgpu::BlasTriangleGeometrySizeDescriptor> = ranges.iter()
        .map(|&(_, vc, _, ic)| wgpu::BlasTriangleGeometrySizeDescriptor {
            vertex_format: wgpu::VertexFormat::Float32x3,
            vertex_count: vc,
            index_format: Some(wgpu::IndexFormat::Uint32),
            index_count: Some(ic),
            flags: wgpu::AccelerationStructureGeometryFlags::OPAQUE,
        }).collect();
    let blas = device.create_blas(
        &wgpu::CreateBlasDescriptor {
            label: Some("Scene BLAS"),
            flags: wgpu::AccelerationStructureFlags::PREFER_FAST_TRACE,
            update_mode: wgpu::AccelerationStructureUpdateMode::Build,
        },
        wgpu::BlasGeometrySizeDescriptors::Triangles { descriptors: sizes.clone() },
    );
    let mut tlas = device.create_tlas(&wgpu::CreateTlasDescriptor {
        label: Some("Scene TLAS"), max_instances: 1,
        flags: wgpu::AccelerationStructureFlags::PREFER_FAST_TRACE,
        update_mode: wgpu::AccelerationStructureUpdateMode::Build,
    });
    *tlas.get_mut_single(0).unwrap() = Some(wgpu::TlasInstance::new(
        &blas, [1.0,0.0,0.0,0.0, 0.0,1.0,0.0,0.0, 0.0,0.0,1.0,0.0], 0, 0xFF,
    ));
    let mut enc = device.create_command_encoder(&wgpu::CommandEncoderDescriptor { label: Some("build AS") });
    let geos: Vec<wgpu::BlasTriangleGeometry<'_>> = ranges.iter().zip(sizes.iter())
        .map(|(&(vbase, _, ibase, _), size)| wgpu::BlasTriangleGeometry {
            size, vertex_buffer: &vb, first_vertex: vbase, vertex_stride: 12,
            index_buffer: Some(&ib), first_index: Some(ibase),
            transform_buffer: None, transform_buffer_offset: None,
        }).collect();
    enc.build_acceleration_structures(
        std::iter::once(&wgpu::BlasBuildEntry { blas: &blas, geometry: wgpu::BlasGeometries::TriangleGeometries(geos) }),
        std::iter::once(&tlas),
    );
    queue.submit(std::iter::once(enc.finish()));
    println!("ACCELERATION_STRUCTURES: BUILT");

    let module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("rt demo"), source: wgpu::ShaderSource::Wgsl(SHADER.into()),
    });
    println!("SHADER: COMPILED");

    // Sponza 放大 12 倍：相机在柱廊内，看向拱顶
    let scale = 12.0f32;
    // 机位预设（Sponza 放大 12 倍后的柱廊内部）
    let (eye, target): ([f32; 3], [f32; 3]) = match camera_name {
        "wide"    => ([90.0, 45.0, 90.0], [-60.0, 30.0, -40.0]),
        "arch"    => ([20.0, 14.0, 30.0], [-80.0, 20.0, -40.0]),
        "vault"   => ([-30.0, 10.0, 10.0], [20.0, 95.0, -30.0]),
        "tapestry"=> ([35.0, 16.0, -25.0], [-45.0, 22.0, 30.0]),
        _         => ([60.0, 20.0, 40.0], [-60.0, 30.0, -40.0]), // colonnade
    };
    let (w, h) = size;
    // 相机基向量：避开自写矩阵逆的转置问题，直接给 shader 构造射线。
    let fwd = normalize([target[0]-eye[0], target[1]-eye[1], target[2]-eye[2]]);
    let right = normalize(cross(fwd, [0.0, 1.0, 0.0]));
    let up = cross(right, fwd);
    let tan_half: f32 = (0.5_f32).tan(); // fov=1.0 rad 的半角
    let aspect = w as f32 / h as f32;
    let ld = normalize([0.72, 0.34, -0.30]);
    let uniform = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("rt uniforms"),
        contents: bytemuck::cast_slice(&[RtUniforms {
            camera_right: [right[0], right[1], right[2], tan_half * aspect],
            camera_up: [up[0], up[1], up[2], tan_half],
            camera_fwd: [fwd[0], fwd[1], fwd[2], 0.0],
            camera_pos: [eye[0], eye[1], eye[2], 0.0],
            light_dir: [ld[0], ld[1], ld[2], 0.0],
            params: [2000.0, scale, 0.0, 0.0],
        }]),
        usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
    });

    let bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: None, entries: &[
            wgpu::BindGroupLayoutEntry {
                binding: 0, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Uniform, has_dynamic_offset: false, min_binding_size: None },
                count: None,
            },
            wgpu::BindGroupLayoutEntry {
                binding: 1, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::AccelerationStructure { vertex_return: false }, count: None,
            },
            wgpu::BindGroupLayoutEntry {
                binding: 2, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::StorageTexture {
                    access: wgpu::StorageTextureAccess::WriteOnly,
                    format: wgpu::TextureFormat::Rgba8Unorm,
                    view_dimension: wgpu::TextureViewDimension::D2,
                }, count: None,
            },
            wgpu::BindGroupLayoutEntry {
                binding: 3, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Storage { read_only: true },
                    has_dynamic_offset: false, min_binding_size: None },
                count: None,
            },
            wgpu::BindGroupLayoutEntry {
                binding: 4, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Storage { read_only: true },
                    has_dynamic_offset: false, min_binding_size: None },
                count: None,
            },
            wgpu::BindGroupLayoutEntry {
                binding: 5, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Storage { read_only: true },
                    has_dynamic_offset: false, min_binding_size: None },
                count: None,
            },
            wgpu::BindGroupLayoutEntry {
                binding: 6, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Texture { sample_type: wgpu::TextureSampleType::Float { filterable: true },
                    view_dimension: wgpu::TextureViewDimension::D2, multisampled: false },
                count: None,
            },
            wgpu::BindGroupLayoutEntry {
                binding: 7, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Sampler(wgpu::SamplerBindingType::Filtering), count: None,
            },
        ],
    });

    let texture = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("RT output"), size: wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Rgba8Unorm,
        usage: wgpu::TextureUsages::STORAGE_BINDING | wgpu::TextureUsages::COPY_SRC, view_formats: &[],
    });
    let out_view = texture.create_view(&Default::default());
    let bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: None, layout: &bgl,
        entries: &[
            wgpu::BindGroupEntry { binding: 0, resource: uniform.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::AccelerationStructure(&tlas) },
            wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&out_view) },
            wgpu::BindGroupEntry { binding: 3, resource: tri_buffer.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 4, resource: nrm_buffer.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 5, resource: geo_buffer.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 6, resource: wgpu::BindingResource::TextureView(&albedo_view) },
            wgpu::BindGroupEntry { binding: 7, resource: wgpu::BindingResource::Sampler(&tex_sampler) },
        ],
    });
    let layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: None, bind_group_layouts: &[Some(&bgl)], immediate_size: 0,
    });
    let pipeline = device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
        label: Some("RT demo pipeline"), layout: Some(&layout), module: &module,
        entry_point: Some("cs_main"), compilation_options: Default::default(), cache: None,
    });
    println!("PIPELINE: CREATED");

    let bytes_per_row = (w * 4 + 255) & !255;
    let readback = device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("readback"), size: (bytes_per_row * h) as u64,
        usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ, mapped_at_creation: false,
    });
    let mut enc = device.create_command_encoder(&wgpu::CommandEncoderDescriptor { label: Some("render") });
    {
        let mut pass = enc.begin_compute_pass(&wgpu::ComputePassDescriptor { label: None, timestamp_writes: None });
        pass.set_pipeline(&pipeline);
        pass.set_bind_group(0, &bg, &[]);
        pass.dispatch_workgroups(w / 8, h / 8, 1);
    }
    enc.copy_texture_to_buffer(
        wgpu::TexelCopyTextureInfo { texture: &texture, mip_level: 0, origin: wgpu::Origin3d::ZERO, aspect: wgpu::TextureAspect::All },
        wgpu::TexelCopyBufferInfo { buffer: &readback, layout: wgpu::TexelCopyBufferLayout {
            offset: 0, bytes_per_row: Some(bytes_per_row), rows_per_image: Some(h),
        }},
        wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
    );
    queue.submit(std::iter::once(enc.finish()));

    let slice = readback.slice(..);
    slice.map_async(wgpu::MapMode::Read, |r| r.unwrap());
    device.poll(wgpu::PollType::Wait { submission_index: None, timeout: None }).unwrap();
    let data = slice.get_mapped_range().unwrap();
    let mut img = image::RgbaImage::new(w, h);
    for y in 0..h { for x in 0..w {
        let off = (y * bytes_per_row + x * 4) as usize;
        img.put_pixel(x, y, image::Rgba([data[off], data[off+1], data[off+2], 255]));
    }}
    drop(data); readback.unmap();
    std::fs::create_dir_all(Path::new(out_path).parent().unwrap()).ok();
    img.save(out_path).unwrap();
    println!("OUTPUT: {}", out_path);
}
