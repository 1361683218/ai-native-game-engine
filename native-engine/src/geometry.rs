//! 程序化几何体 —— 从零生成，无外部模型文件。

use crate::math::Vec3;

#[repr(C)]
#[derive(Copy, Clone, Debug, bytemuck::Pod, bytemuck::Zeroable)]
pub struct Vertex {
    pub position: [f32; 3],
    pub normal: [f32; 3],
    pub uv: [f32; 2], // glTF TEXCOORD_0；程序化几何填 (0,0)
}

impl Vertex {
    /// 无纹理顶点（程序化几何用）
    pub fn new(position: [f32; 3], normal: [f32; 3]) -> Self {
        Self { position, normal, uv: [0.0, 0.0] }
    }
}

/// 单位立方体，每面独立顶点（正确法线）
pub fn cube() -> (Vec<Vertex>, Vec<u16>) {
    let faces: [([f32; 3], [f32; 3], [f32; 3], [f32; 3], [f32; 3]); 6] = [
        // 前 +Z
        ([1.0, 1.0, 1.0], [-1.0, 1.0, 1.0], [-1.0, -1.0, 1.0], [1.0, -1.0, 1.0], [0.0, 0.0, 1.0]),
        // 后 -Z
        ([-1.0, 1.0, -1.0], [1.0, 1.0, -1.0], [1.0, -1.0, -1.0], [-1.0, -1.0, -1.0], [0.0, 0.0, -1.0]),
        // 右 +X
        ([1.0, 1.0, -1.0], [1.0, 1.0, 1.0], [1.0, -1.0, 1.0], [1.0, -1.0, -1.0], [1.0, 0.0, 0.0]),
        // 左 -X
        ([-1.0, 1.0, 1.0], [-1.0, 1.0, -1.0], [-1.0, -1.0, -1.0], [-1.0, -1.0, 1.0], [-1.0, 0.0, 0.0]),
        // 上 +Y
        ([1.0, 1.0, -1.0], [-1.0, 1.0, -1.0], [-1.0, 1.0, 1.0], [1.0, 1.0, 1.0], [0.0, 1.0, 0.0]),
        // 下 -Y
        ([1.0, -1.0, 1.0], [-1.0, -1.0, 1.0], [-1.0, -1.0, -1.0], [1.0, -1.0, -1.0], [0.0, -1.0, 0.0]),
    ];

    let mut vertices = Vec::new();
    let mut indices = Vec::new();
    for (a, b, c, d, n) in faces {
        let base = vertices.len() as u16;
        for p in [a, b, c, d] {
            vertices.push(Vertex::new(p, n));
        }
        indices.extend_from_slice(&[base, base + 1, base + 2, base, base + 2, base + 3]);
    }
    (vertices, indices)
}

/// 平面（地面），法线 +Y
pub fn plane(size: f32) -> (Vec<Vertex>, Vec<u16>) {
    let s = size;
    let verts = vec![
        Vertex::new([-s, 0.0, -s], [0.0, 1.0, 0.0]),
        Vertex::new([s, 0.0, -s], [0.0, 1.0, 0.0]),
        Vertex::new([s, 0.0, s], [0.0, 1.0, 0.0]),
        Vertex::new([-s, 0.0, s], [0.0, 1.0, 0.0]),
    ];
    // 从上方(+Y)看逆时针 = 正面朝上；原顺序是顺时针会被背面剔除
    (verts, vec![0, 2, 1, 0, 3, 2])
}

/// UV 球（测试用）
pub fn sphere(radius: f32, segments: u32, rings: u32) -> (Vec<Vertex>, Vec<u16>) {
    let mut vertices = Vec::new();
    let mut indices = Vec::new();
    for y in 0..=rings {
        let v = y as f32 / rings as f32;
        let phi = v * std::f32::consts::PI;
        for x in 0..=segments {
            let u = x as f32 / segments as f32;
            let theta = u * std::f32::consts::PI * 2.0;
            let normal = Vec3::new(
                phi.sin() * theta.cos(),
                phi.cos(),
                phi.sin() * theta.sin(),
            );
            let p = normal * radius;
            vertices.push(Vertex::new(p.as_array(), normal.as_array()));
        }
    }
    let stride = segments + 1;
    for y in 0..rings {
        for x in 0..segments {
            let a = (y * stride + x) as u16;
            let b = a + stride as u16;
            indices.extend_from_slice(&[a, b, a + 1, a + 1, b, b + 1]);
        }
    }
    (vertices, indices)
}
