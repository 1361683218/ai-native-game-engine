//! Clustered Lighting —— 屏幕分簇 + 光源索引表，解除 4 光源硬上限。
//!
//! 经典 Frostbite/UE 做法：把屏幕分成 tile×depth slice 的 3D 簇，
//! 每个光源按球投影范围填进覆盖的簇；lighting shader 按像素所属簇只遍历相关光源。
//! 光源数与物体数彻底解耦，且每像素不再遍历全部光源。

use engine_math::Mat4;

pub const CLUSTER_X: u32 = 16;
pub const CLUSTER_Y: u32 = 9;
pub const CLUSTER_Z: u32 = 16;
pub const MAX_PER_CLUSTER: u32 = 32; // 每簇最多光源数（slot0=计数，slot1..=索引）
pub const MAX_LIGHTS: u32 = 256;

/// 点乘 4x4 矩阵（列主序，与 Mat4.cols 一致）
fn transform4(m: &Mat4, p: [f32; 4]) -> [f32; 4] {
    let mut o = [0.0; 4];
    for r in 0..4 {
        o[r] = m.cols[0][r] * p[0] + m.cols[1][r] * p[1] + m.cols[2][r] * p[2] + m.cols[3][r] * p[3];
    }
    o
}

/// GPU 光源布局（32 bytes）：pos.xyz + radius, color.rgb + intensity
#[repr(C)]
#[derive(Copy, Clone, bytemuck::Pod, bytemuck::Zeroable)]
pub struct GpuLight {
    pub pos_radius: [f32; 4],
    pub color_intensity: [f32; 4],
}

/// 光源输入（与 scene::PointLight 同构，避免 clusters 依赖 scene）
#[derive(Copy, Clone)]
pub struct LightInput {
    pub position: [f32; 3],
    pub radius: f32,
    pub color: [f32; 3],
    pub intensity: f32,
}

/// 构建 GPU 光源数组 + 3D 簇索引表。
/// 簇表布局：texel(x = cluster_linear_x * MAX_PER_CLUSTER + slot, y, z)，
/// slot 0 = 该簇光源计数，slot 1.. = 光源索引。
pub fn build_clusters(
    lights: &[LightInput], view_proj: &Mat4, _width: u32, _height: u32,
) -> (Vec<GpuLight>, Vec<u32>) {
    let count = lights.len().min(MAX_LIGHTS as usize);
    let gpu_lights: Vec<GpuLight> = lights[..count].iter().map(|l| GpuLight {
        pos_radius: [l.position[0], l.position[1], l.position[2], l.radius],
        color_intensity: [l.color[0], l.color[1], l.color[2], l.intensity],
    }).collect();

    // 3D 纹理展平：(CLUSTER_X * MAX_PER_CLUSTER) * CLUSTER_Y * CLUSTER_Z 个 u32
    let tex_w = CLUSTER_X * MAX_PER_CLUSTER;
    let mut table = vec![0u32; (tex_w * CLUSTER_Y * CLUSTER_Z) as usize];

    for (li, light) in gpu_lights.iter().enumerate() {
        let p = light.pos_radius;
        let r = p[3].max(0.01);
        // 球心投影到 NDC
        let c = transform4(view_proj, [p[0], p[1], p[2], 1.0]);
        if c[3] <= 0.0 { continue; } // 光源在相机后
        let ndc_x = c[0] / c[3];
        let ndc_y = c[1] / c[3];
        let ndc_z = c[2] / c[3];
        if ndc_z < -0.1 || ndc_z > 1.1 { continue; } // 深度范围外

        // 屏幕半径：投影球心 ±radius 的 6 个世界轴向点，取 NDC 最大偏移。
        // 比从 view_proj 提取 focal 稳健（后者受相机旋转影响）。
        let mut ndc_r = 0.0f32;
        for axis in 0..3 {
            for sign in [-1.0f32, 1.0] {
                let mut q = [p[0], p[1], p[2], 1.0];
                q[axis] += sign * r;
                let t = transform4(view_proj, q);
                if t[3] > 0.0 {
                    let qx = t[0] / t[3];
                    let qy = t[1] / t[3];
                    ndc_r = ndc_r.max((qx - ndc_x).abs()).max((qy - ndc_y).abs());
                }
            }
        }
        ndc_r = ndc_r.min(2.0).max(0.01);
        let dist = c[3].max(0.01);
        // 深度范围（近似：按 radius 相对 dist 的比例扩张）
        let dz = (r / dist * 0.5).min(0.2);

        let cx0 = (((ndc_x - ndc_r) * 0.5 + 0.5) * CLUSTER_X as f32).floor().max(0.0) as u32;
        let cx1 = (((ndc_x + ndc_r) * 0.5 + 0.5) * CLUSTER_X as f32).floor().min((CLUSTER_X - 1) as f32) as u32;
        // NDC y 向上，屏幕/cluster y 向下（与 lighting shader 的 uv 一致）
        let cy0 = (((0.5 - (ndc_y + ndc_r) * 0.5) * CLUSTER_Y as f32)).floor().max(0.0) as u32;
        let cy1 = (((0.5 - (ndc_y - ndc_r) * 0.5) * CLUSTER_Y as f32)).floor().min((CLUSTER_Y - 1) as f32) as u32;
        let cz0 = ((ndc_z - dz) * CLUSTER_Z as f32).floor().max(0.0) as u32;
        let cz1 = ((ndc_z + dz) * CLUSTER_Z as f32).floor().min((CLUSTER_Z - 1) as f32) as u32;

        for cz in cz0..=cz1 {
            for cy in cy0..=cy1 {
                for cx in cx0..=cx1 {
                    let base = ((cz * CLUSTER_Y + cy) * tex_w + cx * MAX_PER_CLUSTER) as usize;
                    let n = table[base] as usize;
                    if n + 1 < MAX_PER_CLUSTER as usize {
                        table[base + 1 + n] = li as u32;
                        table[base] = (n + 1) as u32;
                    }
                }
            }
        }
    }
    (gpu_lights, table)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cluster_table_dimensions() {
        let lights = vec![LightInput {
            position: [0.0, 0.0, -5.0], radius: 2.0,
            color: [1.0, 1.0, 1.0], intensity: 1.0,
        }];
        let vp = Mat4::perspective(60.0, 16.0 / 9.0, 0.1, 100.0)
            .multiply(&Mat4::look_at(engine_math::Vec3::new(0.0, 0.0, 0.0), engine_math::Vec3::new(0.0, 0.0, -1.0), engine_math::Vec3::new(0.0, 1.0, 0.0)));
        let (gpu, table) = build_clusters(&lights, &vp, 1280, 720);
        assert_eq!(gpu.len(), 1);
        assert_eq!(table.len(), (CLUSTER_X * MAX_PER_CLUSTER * CLUSTER_Y * CLUSTER_Z) as usize);
        // 球在屏幕中央，中心簇应包含它
        let tex_w = CLUSTER_X * MAX_PER_CLUSTER;
        let cx = CLUSTER_X / 2;
        let cy = CLUSTER_Y / 2;
        let mut found = false;
        for cz in 0..CLUSTER_Z {
            let base = ((cz * CLUSTER_Y + cy) * tex_w + cx * MAX_PER_CLUSTER) as usize;
            if table[base] > 0 { found = true; }
        }
        assert!(found, "中心簇应包含光源");
    }

    #[test]
    fn all_twelve_lights_reach_some_cluster() {
        // 12 个光源分散在视野内，每个都应被至少一个簇收录（证明不受 4 上限截断）
        let lights: Vec<LightInput> = (0..12).map(|i| LightInput {
            position: [(i as f32 % 4.0 - 1.5) * 2.0, ((i / 4) as f32 - 1.0) * 2.0, -6.0],
            radius: 2.0, color: [1.0, 0.5, 0.2], intensity: 1.0,
        }).collect();
        let vp = Mat4::perspective(60.0, 16.0 / 9.0, 0.1, 100.0)
            .multiply(&Mat4::look_at(engine_math::Vec3::new(0.0, 0.0, 0.0), engine_math::Vec3::new(0.0, 0.0, -1.0), engine_math::Vec3::new(0.0, 1.0, 0.0)));
        let (_, table) = build_clusters(&lights, &vp, 1280, 720);
        let tex_w = CLUSTER_X * MAX_PER_CLUSTER;
        let mut found = vec![false; 12];
        for cz in 0..CLUSTER_Z {
            for cy in 0..CLUSTER_Y {
                for cx in 0..CLUSTER_X {
                    let base = ((cz * CLUSTER_Y + cy) * tex_w + cx * MAX_PER_CLUSTER) as usize;
                    for s in 0..table[base] as usize {
                        let li = table[base + 1 + s] as usize;
                        if li < found.len() { found[li] = true; }
                    }
                }
            }
        }
        assert!(found.iter().all(|f| *f), "所有 12 个光源都应进入某个簇: {:?}", found);
    }

    #[test]
    fn more_than_four_lights_supported() {
        let lights: Vec<LightInput> = (0..12).map(|i| LightInput {
            position: [(i as f32 - 6.0) * 0.5, 0.0, -5.0], radius: 1.0,
            color: [1.0, 0.5, 0.2], intensity: 1.0,
        }).collect();
        let vp = Mat4::perspective(60.0, 16.0 / 9.0, 0.1, 100.0)
            .multiply(&Mat4::look_at(engine_math::Vec3::new(0.0, 0.0, 0.0), engine_math::Vec3::new(0.0, 0.0, -1.0), engine_math::Vec3::new(0.0, 1.0, 0.0)));
        let (gpu, _) = build_clusters(&lights, &vp, 1280, 720);
        assert_eq!(gpu.len(), 12, "应支持超过 4 个光源");
    }
}
