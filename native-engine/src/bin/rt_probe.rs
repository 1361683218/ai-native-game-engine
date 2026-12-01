//! 硬件光追探针：最小场景验证 BLAS/TLAS + WGSL ray query 是否真能工作。
//! 独立于主渲染管线，不改动存量场景。运行：
//!   cargo run --release --bin rt_probe

use wgpu::util::DeviceExt;

const SHADER: &str = include_str!("../shaders/rt_probe.wgsl");

#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
struct RtUniforms {
    inv_view_proj: [[f32; 4]; 4],
    light_dir: [f32; 4],
    camera_pos: [f32; 4],
    params: [f32; 4],
}

// 极简 4x4 矩阵（列主序）：只够这个探针用
fn look_at(eye: [f32; 3], target: [f32; 3]) -> [[f32; 4]; 4] {
    let f = normalize([target[0]-eye[0], target[1]-eye[1], target[2]-eye[2]]);
    let up = [0.0_f32, 1.0, 0.0];
    let s = normalize(cross(f, up));
    let u = cross(s, f);
    // 视图矩阵（行主序写进列主序数组时注意转置）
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
    // 通用 4x4 求逆（Gauss-Jordan），够探针用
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
fn cross(a: [f32; 3], b: [f32; 3]) -> [f32; 3] {
    [a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]]
}
fn normalize(v: [f32; 3]) -> [f32; 3] {
    let l = (v[0]*v[0]+v[1]*v[1]+v[2]*v[2]).sqrt().max(1e-6);
    [v[0]/l, v[1]/l, v[2]/l]
}

// 两个三角形拼一个地板 + 一个立方体（简化：只做地面 + 一个方块）
fn geometry() -> (Vec<[f32; 3]>, Vec<u32>) {
    let mut v = vec![
        [-30.0, -1.0, -30.0], [30.0, -1.0, -30.0], [30.0, -1.0, 30.0], [-30.0, -1.0, 30.0],
    ];
    let mut i = vec![0, 2, 1, 0, 3, 2];
    // 方块（位于地面上方）
    let base = v.len() as u32;
    v.extend_from_slice(&[
        [-2.0, 0.0, -2.0], [2.0, 0.0, -2.0], [2.0, 0.0, 2.0], [-2.0, 0.0, 2.0],
        [-2.0, 4.0, -2.0], [2.0, 4.0, -2.0], [2.0, 4.0, 2.0], [-2.0, 4.0, 2.0],
    ]);
    i.extend_from_slice(&[
        base+0, base+2, base+1, base+0, base+3, base+2, // bottom
        base+4, base+5, base+6, base+4, base+6, base+7, // top
        base+0, base+1, base+5, base+0, base+5, base+4, // front
        base+2, base+3, base+7, base+2, base+7, base+6, // back
        base+0, base+4, base+7, base+0, base+7, base+3, // left
        base+1, base+2, base+6, base+1, base+6, base+5, // right
    ]);
    (v, i)
}

fn main() {
    pollster::block_on(run());
}

async fn run() {
    let instance = wgpu::Instance::new(wgpu::InstanceDescriptor::new_without_display_handle());
    let adapter = instance.request_adapter(&wgpu::RequestAdapterOptions {
        power_preference: wgpu::PowerPreference::HighPerformance,
        ..Default::default()
    }).await.expect("no adapter");
    println!("ADAPTER: {}", adapter.get_info().name);
    let has_rt = adapter.features().contains(wgpu::Features::EXPERIMENTAL_RAY_QUERY);
    println!("RAY_QUERY_SUPPORTED: {}", has_rt);
    if !has_rt { println!("SKIP: adapter 不支持硬件光追"); return; }

    let al = adapter.limits();
    println!("RT_LIMITS: blas_geo={} blas_prim={} tlas_inst={} as_per_stage={}",
             al.max_blas_geometry_count, al.max_blas_primitive_count,
             al.max_tlas_instance_count, al.max_acceleration_structures_per_shader_stage);
    let experimental = unsafe { wgpu::ExperimentalFeatures::enabled() };
    // 光追 limits 默认全是 0，必须显式请求（adapter 支持多少就用多少）。
    let mut required = wgpu::Limits::default();
    required.max_blas_geometry_count = al.max_blas_geometry_count;
    required.max_blas_primitive_count = al.max_blas_primitive_count;
    required.max_tlas_instance_count = al.max_tlas_instance_count;
    required.max_acceleration_structures_per_shader_stage = al.max_acceleration_structures_per_shader_stage;
    let (device, queue) = adapter.request_device(&wgpu::DeviceDescriptor {
        required_features: wgpu::Features::EXPERIMENTAL_RAY_QUERY,
        experimental_features: experimental,
        required_limits: required,
        ..Default::default()
    }).await.expect("device failed");
    println!("DEVICE_WITH_RT: OK");

    let (positions, indices) = geometry();
    let vb = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("RT vbuf"), contents: bytemuck::cast_slice(&positions),
        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::BLAS_INPUT,
    });
    let ib = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("RT ibuf"), contents: bytemuck::cast_slice(&indices),
        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::BLAS_INPUT,
    });
    let size = wgpu::BlasTriangleGeometrySizeDescriptor {
        vertex_format: wgpu::VertexFormat::Float32x3,
        vertex_count: positions.len() as u32,
        index_format: Some(wgpu::IndexFormat::Uint32),
        index_count: Some(indices.len() as u32),
        flags: wgpu::AccelerationStructureGeometryFlags::OPAQUE,
    };
    let blas = device.create_blas(
        &wgpu::CreateBlasDescriptor {
            label: Some("probe blas"),
            flags: wgpu::AccelerationStructureFlags::PREFER_FAST_TRACE,
            update_mode: wgpu::AccelerationStructureUpdateMode::Build,
        },
        wgpu::BlasGeometrySizeDescriptors::Triangles { descriptors: vec![size.clone()] },
    );
    let mut tlas = device.create_tlas(&wgpu::CreateTlasDescriptor {
        label: Some("probe tlas"), max_instances: 1,
        flags: wgpu::AccelerationStructureFlags::PREFER_FAST_TRACE,
        update_mode: wgpu::AccelerationStructureUpdateMode::Build,
    });
    // 关键：TLAS 必须填入实例，否则射线查不到任何几何体！
    // 单位变换矩阵（3x4 行主序）：[1,0,0,0, 0,1,0,0, 0,0,1,0]
    *tlas.get_mut_single(0).unwrap() = Some(wgpu::TlasInstance::new(
        &blas,
        [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0],
        0,   // custom index
        0xFF, // mask
    ));
    let mut enc = device.create_command_encoder(&wgpu::CommandEncoderDescriptor { label: Some("build as") });
    enc.build_acceleration_structures(
        std::iter::once(&wgpu::BlasBuildEntry {
            blas: &blas,
            geometry: wgpu::BlasGeometries::TriangleGeometries(vec![wgpu::BlasTriangleGeometry {
                size: &size, vertex_buffer: &vb, first_vertex: 0, vertex_stride: 12,
                index_buffer: Some(&ib), first_index: Some(0),
                transform_buffer: None, transform_buffer_offset: None,
            }]),
        }),
        std::iter::once(&tlas),
    );
    queue.submit(std::iter::once(enc.finish()));
    println!("ACCELERATION_STRUCTURES: BUILT");

    let module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: Some("rt probe shader"), source: wgpu::ShaderSource::Wgsl(SHADER.into()),
    });
    println!("SHADER: COMPILED");

    let tlas_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: None,
        entries: &[wgpu::BindGroupLayoutEntry {
            binding: 0, visibility: wgpu::ShaderStages::COMPUTE,
            ty: wgpu::BindingType::AccelerationStructure { vertex_return: false },
            count: None,
        }],
    });
    let tlas_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: None, layout: &tlas_bgl,
        entries: &[wgpu::BindGroupEntry { binding: 0, resource: wgpu::BindingResource::AccelerationStructure(&tlas) }],
    });

    let (w, h) = (640u32, 360u32);
    let uniform = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: Some("rt uniform"),
        contents: bytemuck::cast_slice(&[RtUniforms {
            inv_view_proj: invert(&mul(&perspective(0.9, w as f32 / h as f32, 0.1, 100.0),
                                        &look_at([0.0, 6.0, 14.0], [0.0, 1.5, 0.0]))),
            light_dir: [-0.6, 0.7, 0.4, 0.0],
            camera_pos: [0.0, 2.0, 12.0, 0.0],
            params: [40.0, 0.0, 0.0, 0.0],
        }]),
        usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
    });
    let uniform_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: None, entries: &[wgpu::BindGroupLayoutEntry {
            binding: 0, visibility: wgpu::ShaderStages::COMPUTE,
            ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Uniform, has_dynamic_offset: false, min_binding_size: None },
            count: None,
        }],
    });
    let uniform_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: None, layout: &uniform_bgl,
        entries: &[wgpu::BindGroupEntry { binding: 0, resource: uniform.as_entire_binding() }],
    });

    let texture = device.create_texture(&wgpu::TextureDescriptor {
        label: Some("rt out"), size: wgpu::Extent3d { width: w, height: h, depth_or_array_layers: 1 },
        mip_level_count: 1, sample_count: 1, dimension: wgpu::TextureDimension::D2,
        format: wgpu::TextureFormat::Rgba8Unorm,
        usage: wgpu::TextureUsages::STORAGE_BINDING | wgpu::TextureUsages::COPY_SRC,
        view_formats: &[],
    });
    let out_view = texture.create_view(&Default::default());
    let out_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: None, entries: &[wgpu::BindGroupLayoutEntry {
            binding: 2, visibility: wgpu::ShaderStages::COMPUTE,
            ty: wgpu::BindingType::StorageTexture {
                access: wgpu::StorageTextureAccess::WriteOnly,
                format: wgpu::TextureFormat::Rgba8Unorm,
                view_dimension: wgpu::TextureViewDimension::D2,
            },
            count: None,
        }],
    });
    let out_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: None, layout: &out_bgl,
        entries: &[wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&out_view) }],
    });
    // WGSL 里三个 binding 在同一 @group(0)，布局必须一次给齐
    // WGSL 三个 binding 都在 @group(0)，必须合并成一个 layout（binding 0/1/2）。
    let merged_bgl = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: None, entries: &[
            wgpu::BindGroupLayoutEntry {
                binding: 0, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer { ty: wgpu::BufferBindingType::Uniform, has_dynamic_offset: false, min_binding_size: None },
                count: None,
            },
            wgpu::BindGroupLayoutEntry {
                binding: 1, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::AccelerationStructure { vertex_return: false },
                count: None,
            },
            wgpu::BindGroupLayoutEntry {
                binding: 2, visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::StorageTexture {
                    access: wgpu::StorageTextureAccess::WriteOnly,
                    format: wgpu::TextureFormat::Rgba8Unorm,
                    view_dimension: wgpu::TextureViewDimension::D2,
                },
                count: None,
            },
        ],
    });
    let merged_bg = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: None, layout: &merged_bgl,
        entries: &[
            wgpu::BindGroupEntry { binding: 0, resource: uniform.as_entire_binding() },
            wgpu::BindGroupEntry { binding: 1, resource: wgpu::BindingResource::AccelerationStructure(&tlas) },
            wgpu::BindGroupEntry { binding: 2, resource: wgpu::BindingResource::TextureView(&out_view) },
        ],
    });
    let layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: None, bind_group_layouts: &[Some(&merged_bgl)], immediate_size: 0,
    });
    let pipeline = device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
        label: Some("rt probe pipeline"), layout: Some(&layout), module: &module,
        entry_point: Some("cs_main"), compilation_options: Default::default(), cache: None,
    });
    println!("PIPELINE: CREATED");
    let bytes_per_row = (w * 4 + 255) & !255;
    let readback = device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("readback"), size: (bytes_per_row * h) as u64,
        usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
        mapped_at_creation: false,
    });
    let mut enc = device.create_command_encoder(&wgpu::CommandEncoderDescriptor { label: Some("render") });
    {
        let mut pass = enc.begin_compute_pass(&wgpu::ComputePassDescriptor { label: None, timestamp_writes: None });
        pass.set_pipeline(&pipeline);
        pass.set_bind_group(0, &merged_bg, &[]);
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
    drop(data);
    readback.unmap();
    img.save("/tmp/ue_review/rt_probe_out.png").unwrap();
    println!("OUTPUT: /tmp/ue_review/rt_probe_out.png");
}
