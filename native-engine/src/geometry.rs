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
    // 单位立方体每面跨 2 个世界单位；按每 1 单位 = 0.5 UV 重复，
    // 配合缩放后由 shader 的 model 矩阵放大，UV 仍保持 0..1 —— 故实体缩放越大，
    // 贴图被拉伸越严重。这里给每面铺 1 个 tile；世界尺度 tiling 由 u.uv_scale 处理。
    let face_uv: [[f32; 2]; 4] = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]];
    for (a, b, c, d, n) in faces {
        let base = vertices.len() as u16;
        for (p, uv) in [a, b, c, d].iter().zip(face_uv.iter()) {
            let mut v = Vertex::new(*p, n);
            v.uv = *uv;
            vertices.push(v);
        }
        indices.extend_from_slice(&[base, base + 1, base + 2, base, base + 2, base + 3]);
    }
    (vertices, indices)
}

/// 平面（地面），法线 +Y
pub fn plane(size: f32) -> (Vec<Vertex>, Vec<u16>) {
    let s = size;
    // UV 按 10m 一块重复：程序化地面贴纹理时不会把整张图拉伸到 110m
    let r = size / 10.0;
    let mut verts = vec![
        Vertex::new([-s, 0.0, -s], [0.0, 1.0, 0.0]),
        Vertex::new([s, 0.0, -s], [0.0, 1.0, 0.0]),
        Vertex::new([s, 0.0, s], [0.0, 1.0, 0.0]),
        Vertex::new([-s, 0.0, s], [0.0, 1.0, 0.0]),
    ];
    for (v, uv) in verts.iter_mut().zip([[0.0, 0.0], [r, 0.0], [r, r], [0.0, r]]) {
        v.uv = uv;
    }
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

/// 圆柱（半径 1，高 2，含上下盖）——柱子/底座/道具
pub fn cylinder(radius: f32, height: f32, segments: u32) -> (Vec<Vertex>, Vec<u16>) {
    let mut vertices = Vec::new();
    let mut indices = Vec::new();
    for i in 0..=segments {
        let a = i as f32 / segments as f32 * std::f32::consts::PI * 2.0;
        let (c, s) = (a.cos(), a.sin());
        for y in [-height * 0.5, height * 0.5] {
            vertices.push(Vertex::new([c * radius, y, s * radius], [c, 0.0, s]));
        }
    }
    for i in 0..segments {
        let b = (i * 2) as u16; // bottom_i
        let t = b + 1;         // top_i
        indices.extend_from_slice(&[b, t, b + 2, t, t + 2, b + 2]);
    }
    // 上盖（+Y）与下盖（-Y）
    for (y, ny, flip) in [(height * 0.5, 1.0, true), (-height * 0.5, -1.0, false)] {
        let center = vertices.len() as u16;
        vertices.push(Vertex::new([0.0, y, 0.0], [0.0, ny, 0.0]));
        for i in 0..=segments {
            let a = i as f32 / segments as f32 * std::f32::consts::PI * 2.0;
            vertices.push(Vertex::new([a.cos() * radius, y, a.sin() * radius], [0.0, ny, 0.0]));
        }
        for i in 0..segments {
            let r0 = center + 1 + i as u16;
            let r1 = r0 + 1;
            if flip { indices.extend_from_slice(&[center, r1, r0]); }
            else { indices.extend_from_slice(&[center, r0, r1]); }
        }
    }
    (vertices, indices)
}

/// 圆锥（底半径 1，高 2，含底盖）——尖顶/水晶/塔尖
pub fn cone(radius: f32, height: f32, segments: u32) -> (Vec<Vertex>, Vec<u16>) {
    let mut vertices = Vec::new();
    let mut indices = Vec::new();
    let slope = radius / height;
    let apex = height * 0.5;
    let base = -height * 0.5;
    for i in 0..=segments {
        let a = i as f32 / segments as f32 * std::f32::consts::PI * 2.0;
        let (c, s) = (a.cos(), a.sin());
        let n = Vec3::new(c, slope, s).normalize();
        vertices.push(Vertex::new([c * radius, base, s * radius], n.as_array()));
    }
    let apex_idx = vertices.len() as u16;
    vertices.push(Vertex::new([0.0, apex, 0.0], [0.0, 1.0, 0.0]));
    for i in 0..segments {
        indices.extend_from_slice(&[i as u16, apex_idx, i as u16 + 1]);
    }
    let center = vertices.len() as u16;
    vertices.push(Vertex::new([0.0, base, 0.0], [0.0, -1.0, 0.0]));
    for i in 0..=segments {
        let a = i as f32 / segments as f32 * std::f32::consts::PI * 2.0;
        vertices.push(Vertex::new([a.cos() * radius, base, a.sin() * radius], [0.0, -1.0, 0.0]));
    }
    for i in 0..segments {
        indices.extend_from_slice(&[center, center + 1 + i as u16, center + 2 + i as u16]);
    }
    (vertices, indices)
}

/// 圆环（主轴半径 1，管半径 0.3）——拱门/光环/装饰
pub fn torus(major: f32, minor: f32, major_segments: u32, minor_segments: u32) -> (Vec<Vertex>, Vec<u16>) {
    let mut vertices = Vec::new();
    let mut indices = Vec::new();
    for i in 0..=major_segments {
        let a = i as f32 / major_segments as f32 * std::f32::consts::PI * 2.0;
        let (ca, sa) = (a.cos(), a.sin());
        for j in 0..=minor_segments {
            let b = j as f32 / minor_segments as f32 * std::f32::consts::PI * 2.0;
            let (cb, sb) = (b.cos(), b.sin());
            let n = Vec3::new(cb * ca, sb, cb * sa);
            let p = Vec3::new((major + minor * cb) * ca, minor * sb, (major + minor * cb) * sa);
            vertices.push(Vertex::new(p.as_array(), n.as_array()));
        }
    }
    let stride = minor_segments + 1;
    for i in 0..major_segments {
        for j in 0..minor_segments {
            let a = (i * stride + j) as u16;
            let b = a + stride as u16;
            let c = a + 1;
            let d = b + 1;
            indices.extend_from_slice(&[a, c, b, b, c, d]);
        }
    }
    (vertices, indices)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn procedural_shapes_have_valid_topology() {
        for (v, i) in [
            cylinder(1.0, 2.0, 32),
            cone(1.0, 2.0, 32),
            torus(1.0, 0.3, 40, 12),
        ] {
            assert!(!v.is_empty() && !i.is_empty());
            assert!(i.len() % 3 == 0);
            assert!(i.iter().all(|&x| (x as usize) < v.len()));
            assert!(v.iter().all(|p| p.position.iter().all(|x| x.is_finite())));
            assert!(v.iter().all(|p| p.normal.iter().all(|x| x.is_finite())));
        }
    }
}
