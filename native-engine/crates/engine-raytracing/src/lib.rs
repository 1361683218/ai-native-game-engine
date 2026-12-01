//! 硬件光追（ray query）加速结构构建。
//!
//! 只做 ray query（不做 ray tracing pipeline）：M4 Pro / Metal 支持
//! `Features::EXPERIMENTAL_RAY_QUERY`，用 BLAS/TLAS + WGSL `rayQuery*` 做阴影/反射查询。
//!
//! 设计：把场景所有 mesh 的位置/索引合并进一个大顶点缓冲 + 大索引缓冲，
//! 建一个 BLAS（每个 mesh 一个 geometry），TLAS 只放一个单位变换实例。
//! 静态场景足够；带骨骼动画的 mesh 暂不进 AS（动画顶点每帧变，重建代价高）。

use wgpu::util::DeviceExt;

/// 加速结构 + 供 shader 用的 bind group。
pub struct RayScene {
    /// 保活：BLAS 构建源数据
    _vertex_buffer: wgpu::Buffer,
    _index_buffer: wgpu::Buffer,
    _blas: wgpu::Blas,
    tlas: wgpu::Tlas,
    tlas_bind_group_layout: wgpu::BindGroupLayout,
    tlas_bind_group: wgpu::BindGroup,
    pub instance_count: u32,
}

impl RayScene {
    /// 从 mesh 列表构建 BLAS/TLAS。
    /// `meshes`: 每项 (顶点位置 f32x3 列表, 索引列表, 世界变换 3x4, 自定义 id)。
    pub fn build(
        device: &wgpu::Device,
        queue: &wgpu::Queue,
        meshes: &[(Vec<[f32; 3]>, Vec<u32>, [f32; 12], u32)],
    ) -> Result<Self, String> {
        if meshes.is_empty() {
            return Err("RT: 没有可用于加速结构的网格".to_string());
        }

        // 合并所有 mesh 到单一 position / index 缓冲；记录每个 geometry 的范围。
        let mut positions: Vec<[f32; 3]> = Vec::new();
        let mut indices: Vec<u32> = Vec::new();
        let mut ranges: Vec<(u32, u32, u32, u32)> = Vec::new(); // vert_base, vert_count, idx_base, idx_count
        for (pos, idx, _, _) in meshes {
            if pos.is_empty() || idx.len() < 3 { continue; }
            let vb = positions.len() as u32;
            let ib = indices.len() as u32;
            positions.extend_from_slice(pos);
            indices.extend_from_slice(idx);
            ranges.push((vb, pos.len() as u32, ib, idx.len() as u32));
        }
        if ranges.is_empty() {
            return Err("RT: 合并后没有有效三角形".to_string());
        }
        let instance_count = ranges.len() as u32;

        let vertex_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("RT Vertex Positions"),
            contents: bytemuck::cast_slice(&positions),
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::BLAS_INPUT,
        });
        let index_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("RT Indices"),
            contents: bytemuck::cast_slice(&indices),
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::BLAS_INPUT,
        });

        // BLAS：每个 range 一个 triangle geometry，顶点格式 Float32x3（EXPERIMENTAL_RAY_QUERY 支持）。
        let sizes: Vec<wgpu::BlasTriangleGeometrySizeDescriptor> = ranges.iter()
            .map(|&(_, vc, _, ic)| wgpu::BlasTriangleGeometrySizeDescriptor {
                vertex_format: wgpu::VertexFormat::Float32x3,
                vertex_count: vc,
                index_format: Some(wgpu::IndexFormat::Uint32),
                index_count: Some(ic),
                flags: wgpu::AccelerationStructureGeometryFlags::OPAQUE,
            })
            .collect();
        let blas = device.create_blas(
            &wgpu::CreateBlasDescriptor {
                label: Some("Scene BLAS"),
                flags: wgpu::AccelerationStructureFlags::PREFER_FAST_TRACE,
                update_mode: wgpu::AccelerationStructureUpdateMode::Build,
            },
            wgpu::BlasGeometrySizeDescriptors::Triangles { descriptors: sizes.clone() },
        );

        // TLAS：一个实例覆盖整个 BLAS（几何体已经在顶点里带世界变换）。
        let tlas = device.create_tlas(&wgpu::CreateTlasDescriptor {
            label: Some("Scene TLAS"),
            max_instances: 1,
            flags: wgpu::AccelerationStructureFlags::PREFER_FAST_TRACE,
            update_mode: wgpu::AccelerationStructureUpdateMode::Build,
        });

        let mut encoder = device.create_command_encoder(&wgpu::CommandEncoderDescriptor {
            label: Some("RT Build Encoder"),
        });
        {
            let geometries: Vec<wgpu::BlasTriangleGeometry<'_>> = ranges.iter()
                .zip(sizes.iter())
                .map(|(&(vb, _, ib, _), size)| wgpu::BlasTriangleGeometry {
                    size,
                    vertex_buffer: &vertex_buffer,
                    first_vertex: vb,
                    vertex_stride: 12, // Float32x3
                    index_buffer: Some(&index_buffer),
                    first_index: Some(ib),
                    transform_buffer: None,
                    transform_buffer_offset: None,
                })
                .collect();
            encoder.build_acceleration_structures(
                std::iter::once(&wgpu::BlasBuildEntry { blas: &blas, geometry: wgpu::BlasGeometries::TriangleGeometries(geometries) }),
                std::iter::once(&tlas),
            );
        }
        queue.submit(std::iter::once(encoder.finish()));

        let tlas_bind_group_layout = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some("TLAS BindGroup Layout"),
            entries: &[wgpu::BindGroupLayoutEntry {
                binding: 0,
                visibility: wgpu::ShaderStages::FRAGMENT | wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::AccelerationStructure { vertex_return: false },
                count: None,
            }],
        });
        let tlas_bind_group = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("TLAS BindGroup"),
            layout: &tlas_bind_group_layout,
            entries: &[wgpu::BindGroupEntry {
                binding: 0,
                resource: wgpu::BindingResource::AccelerationStructure(&tlas),
            }],
        });

        println!("RT_BLAS_JSON:{{\"instances\":{},\"vertices\":{},\"triangles\":{}}}",
                 instance_count, positions.len(), indices.len() / 3);

        Ok(Self {
            _vertex_buffer: vertex_buffer,
            _index_buffer: index_buffer,
            _blas: blas,
            tlas,
            tlas_bind_group_layout,
            tlas_bind_group,
            instance_count,
        })
    }

    pub fn bind_group_layout(&self) -> &wgpu::BindGroupLayout { &self.tlas_bind_group_layout }
    pub fn bind_group(&self) -> &wgpu::BindGroup { &self.tlas_bind_group }
}
