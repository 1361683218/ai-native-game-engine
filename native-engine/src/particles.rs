//! 粒子 CPU 模拟 —— 按 time 直接求值，不保留跨帧状态。
//! 这一点对离屏逐帧视频至关重要：每帧是独立进程，不能有"上一帧"依赖。
//! 粒子相位由 emitter 序号 + 粒子序号 hash 决定，因此同一 time 永远得到同一画面。

use crate::scene::ParticleEmitter;
use bytemuck::{Pod, Zeroable};

/// 单个粒子提交给 GPU 的数据（3 × vec4 = 48 字节）
#[repr(C)]
#[derive(Copy, Clone, Debug, Pod, Zeroable)]
pub struct ParticleGpu {
    pub pos_size: [f32; 4],
    pub color: [f32; 4],
    pub meta: [f32; 4],
}

pub const MAX_PARTICLES: usize = 4096;

/// PCG 风格整数 hash：同一 seed 永远给同一 [0,1) 随机数。
fn rand01(x: u32) -> f32 {
    let mut h = x.wrapping_add(0x9E37_79B9);
    h = (h ^ (h >> 16)).wrapping_mul(0x85EB_CA6B);
    h = (h ^ (h >> 13)).wrapping_mul(0xC2B2_AE35);
    h ^= h >> 16;
    (h as f64 / u32::MAX as f64) as f32
}

fn smoothstep(a: f32, b: f32, x: f32) -> f32 {
    let t = ((x - a) / (b - a).max(1e-6)).clamp(0.0, 1.0);
    t * t * (3.0 - 2.0 * t)
}

fn normalize(v: [f32; 3]) -> [f32; 3] {
    let len = (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt();
    if len < 1e-6 { return [0.0, 1.0, 0.0]; }
    [v[0] / len, v[1] / len, v[2] / len]
}

fn cross(a: [f32; 3], b: [f32; 3]) -> [f32; 3] {
    [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
}

/// 模拟所有发射器。返回实际粒子数（超出 MAX_PARTICLES 的截断）。
pub fn simulate(emitters: &[ParticleEmitter], time: f32) -> (Vec<ParticleGpu>, u32) {
    let mut out = Vec::with_capacity(MAX_PARTICLES.min(emitters.iter().map(|e| e.count as usize).sum()));
    let tau = std::f32::consts::TAU;
    for (ei, e) in emitters.iter().enumerate() {
        let axis = normalize(e.direction);
        let helper = if axis[1].abs() < 0.9 { [0.0, 1.0, 0.0] } else { [1.0, 0.0, 0.0] };
        let tangent = normalize(cross(helper, axis));
        let bitangent = cross(axis, tangent);
        let spread = e.spread.max(0.0).to_radians();
        // 必须用 wrapping_mul：第三个发射器起普通乘法会溢出（debug 模式直接 panic）
        let seed_base = (ei as u32).wrapping_mul(0x9E37_79B9);
        for i in 0..e.count {
            if out.len() >= MAX_PARTICLES { break; }
            let h1 = rand01(seed_base ^ i.wrapping_mul(3));
            let h2 = rand01(seed_base ^ i.wrapping_mul(5) ^ 0x1234_5678);
            let h3 = rand01(seed_base ^ i.wrapping_mul(7) ^ 0x89AB_CDEF);
            let h4 = rand01(seed_base ^ i.wrapping_mul(11) ^ 0x1357_9BDF);
            // 相位错开：粒子 i 的寿命进度由 h1 固定，循环播放，永远有粒子处于各阶段
            let age = (time + h1 * e.lifetime).rem_euclid(e.lifetime);
            let u = (age / e.lifetime).clamp(0.0, 1.0);
            let fade = smoothstep(0.0, 0.12, u) * (1.0 - smoothstep(0.62, 1.0, u));
            if fade <= 0.001 { continue; }

            let angle = spread * h2.sqrt();
            let phi = tau * h3;
            let dir = [
                axis[0] * angle.cos() + (tangent[0] * phi.cos() + bitangent[0] * phi.sin()) * angle.sin(),
                axis[1] * angle.cos() + (tangent[1] * phi.cos() + bitangent[1] * phi.sin()) * angle.sin(),
                axis[2] * angle.cos() + (tangent[2] * phi.cos() + bitangent[2] * phi.sin()) * angle.sin(),
            ];
            let speed = e.speed * (1.0 - e.speed_var + 2.0 * e.speed_var * h4);
            let t = age;
            let mut pos = [
                e.position[0] + dir[0] * speed * t + e.wind[0] * t,
                e.position[1] + dir[1] * speed * t + e.wind[1] * t + 0.5 * e.gravity * t * t,
                e.position[2] + dir[2] * speed * t + e.wind[2] * t,
            ];
            if e.turbulence > 0.0 {
                let f = 2.3;
                pos[0] += (t * f + h1 * tau + time * 0.7).sin() * e.turbulence;
                pos[2] += (t * f * 0.8 + h2 * tau + time * 0.5).cos() * e.turbulence;
                pos[1] += (t * f * 1.3 + h3 * tau).sin() * e.turbulence * 0.4;
            }
            let size = e.size + (e.size_end - e.size) * u;
            let color = [
                e.color[0] + (e.color_end[0] - e.color[0]) * u,
                e.color[1] + (e.color_end[1] - e.color[1]) * u,
                e.color[2] + (e.color_end[2] - e.color[2]) * u,
            ];
            out.push(ParticleGpu {
                pos_size: [pos[0], pos[1], pos[2], size],
                color: [color[0], color[1], color[2], fade * e.intensity],
                meta: [e.kind as f32, h1 * tau, 0.0, 0.0],
            });
        }
    }
    let count = out.len() as u32;
    (out, count)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::scene::ParticleEmitter;

    fn emitter() -> ParticleEmitter {
        ParticleEmitter {
            id: "e".into(), position: [0.0, 0.0, 0.0], count: 64, lifetime: 2.0,
            speed: 1.5, speed_var: 0.3, direction: [0.0, 1.0, 0.0], spread: 20.0,
            gravity: -0.5, wind: [0.0, 0.0, 0.0], size: 0.1, size_end: 0.02,
            color: [1.0, 0.5, 0.2], color_end: [0.2, 0.0, 0.0], intensity: 1.0,
            kind: 0, turbulence: 0.1,
        }
    }

    #[test]
    fn deterministic_for_same_time() {
        let e = vec![emitter()];
        let (a, _) = simulate(&e, 1.25);
        let (b, _) = simulate(&e, 1.25);
        assert_eq!(a.len(), b.len());
        for (x, y) in a.iter().zip(b.iter()) {
            assert_eq!(x.pos_size, y.pos_size);
            assert_eq!(x.color, y.color);
        }
    }

    #[test]
    fn particles_move_with_time() {
        let e = vec![emitter()];
        let (a, _) = simulate(&e, 0.2);
        let (b, _) = simulate(&e, 0.9);
        let moved = a.iter().zip(b.iter())
            .filter(|(x, y)| (x.pos_size[1] - y.pos_size[1]).abs() > 0.01)
            .count();
        assert!(moved > 10, "粒子应随时间移动，实际 {moved}");
    }

    #[test]
    fn multiple_emitters_do_not_overflow_seed() {
        let emitters: Vec<_> = (0..8).map(|i| {
            let mut e = emitter();
            e.id = format!("e{i}");
            e.count = 32;
            e
        }).collect();
        let (v, n) = simulate(&emitters, 1.0);
        assert_eq!(n, v.len() as u32);
        assert!(n > 0, "8 个发射器都应产生粒子");
    }

    #[test]
    fn respects_particle_cap() {
        let mut e = emitter();
        e.count = MAX_PARTICLES as u32 * 2;
        let (v, n) = simulate(&[e], 0.4);
        assert!(v.len() <= MAX_PARTICLES);
        assert_eq!(n, v.len() as u32);
    }
}
