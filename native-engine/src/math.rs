//! 最小数学库 —— 从零实现，不依赖外部 crate。
//! 列主序矩阵（wgpu/WGSL 约定）。

use std::ops::{Add, Mul, Sub};

#[repr(C)]
#[derive(Copy, Clone, Debug, Default, bytemuck::Pod, bytemuck::Zeroable)]
pub struct Vec3 {
    pub x: f32,
    pub y: f32,
    pub z: f32,
}

impl Vec3 {
    pub const fn new(x: f32, y: f32, z: f32) -> Self {
        Self { x, y, z }
    }
    pub fn normalize(self) -> Self {
        let len = (self.x * self.x + self.y * self.y + self.z * self.z).sqrt();
        Self::new(self.x / len, self.y / len, self.z / len)
    }
    pub fn dot(self, rhs: Self) -> f32 {
        self.x * rhs.x + self.y * rhs.y + self.z * rhs.z
    }
    pub fn cross(self, rhs: Self) -> Self {
        Self::new(
            self.y * rhs.z - self.z * rhs.y,
            self.z * rhs.x - self.x * rhs.z,
            self.x * rhs.y - self.y * rhs.x,
        )
    }
    pub fn as_array(self) -> [f32; 3] {
        [self.x, self.y, self.z]
    }
}

impl Add for Vec3 {
    type Output = Self;
    fn add(self, rhs: Self) -> Self {
        Self::new(self.x + rhs.x, self.y + rhs.y, self.z + rhs.z)
    }
}
impl Sub for Vec3 {
    type Output = Self;
    fn sub(self, rhs: Self) -> Self {
        Self::new(self.x - rhs.x, self.y - rhs.y, self.z - rhs.z)
    }
}
impl Mul<f32> for Vec3 {
    type Output = Self;
    fn mul(self, s: f32) -> Self {
        Self::new(self.x * s, self.y * s, self.z * s)
    }
}

#[repr(C)]
#[derive(Copy, Clone, Debug, bytemuck::Pod, bytemuck::Zeroable)]
pub struct Mat4 {
    pub cols: [[f32; 4]; 4],
}

impl Mat4 {
    pub fn identity() -> Self {
        Self {
            cols: [
                [1.0, 0.0, 0.0, 0.0],
                [0.0, 1.0, 0.0, 0.0],
                [0.0, 0.0, 1.0, 0.0],
                [0.0, 0.0, 0.0, 1.0],
            ],
        }
    }

    /// 透视投影，列主序，深度 0..1（wgpu 约定）
    pub fn perspective(fovy: f32, aspect: f32, near: f32, far: f32) -> Self {
        let f = 1.0 / (fovy * 0.5).tan();
        let nf = 1.0 / (near - far);
        Self {
            cols: [
                [f / aspect, 0.0, 0.0, 0.0],
                [0.0, f, 0.0, 0.0],
                [0.0, 0.0, far * nf, -1.0],
                [0.0, 0.0, near * far * nf, 0.0],
            ],
        }
    }

    /// 正交投影（阴影贴图的光源视角用），深度 0..1（wgpu 约定）
    pub fn orthographic(left: f32, right: f32, bottom: f32, top: f32, near: f32, far: f32) -> Self {
        Self {
            cols: [
                [2.0 / (right - left), 0.0, 0.0, 0.0],
                [0.0, 2.0 / (top - bottom), 0.0, 0.0],
                [0.0, 0.0, 1.0 / (near - far), 0.0],
                [-(right + left) / (right - left), -(top + bottom) / (top - bottom), near / (near - far), 1.0],
            ],
        }
    }

    /// 观察矩阵（look-at）
    pub fn look_at(eye: Vec3, target: Vec3, up: Vec3) -> Self {
        let z = (eye - target).normalize();
        let x = up.cross(z).normalize();
        let y = z.cross(x);
        Self {
            cols: [
                [x.x, y.x, z.x, 0.0],
                [x.y, y.y, z.y, 0.0],
                [x.z, y.z, z.z, 0.0],
                [-(x.dot(eye)), -(y.dot(eye)), -(z.dot(eye)), 1.0],
            ],
        }
    }

    /// 绕 X 轴旋转（弧度）
    pub fn rotate_x(angle: f32) -> Self {
        let c = angle.cos(); let s = angle.sin();
        Self { cols: [
            [1.0, 0.0, 0.0, 0.0],
            [0.0, c, s, 0.0],
            [0.0, -s, c, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ]}
    }

    /// 绕 Y 轴旋转（弧度）
    pub fn rotate_y(angle: f32) -> Self {
        let c = angle.cos(); let s = angle.sin();
        Self { cols: [
            [c, 0.0, -s, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [s, 0.0, c, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ]}
    }

    pub fn multiply(self, rhs: &Self) -> Self {
        let mut out = Self::identity();
        for c in 0..4 {
            for r in 0..4 {
                let mut sum = 0.0;
                for k in 0..4 {
                    sum += self.cols[k][r] * rhs.cols[c][k];
                }
                out.cols[c][r] = sum;
            }
        }
        out
    }

    /// 给投影矩阵加子像素 jitter（TAA 用）。列主序：cols[2][0/1] 是 NDC x/y 的偏移项。
    pub fn jittered(mut self, x: f32, y: f32) -> Self {
        self.cols[2][0] += x;
        self.cols[2][1] += y;
        self
    }

    /// 4x4 逆矩阵（Gauss-Jordan 消元，列主序）。
    /// Lighting pass 用它从深度重建世界坐标：world = inv(viewProj) * (uv, depth, 1)。
    pub fn inverse(&self) -> Self {
        // 展开成 [行][列] 的增广矩阵 [A | I]
        let mut m = [[0.0f64; 8]; 4];
        for r in 0..4 {
            for c in 0..4 {
                m[r][c] = self.cols[c][r] as f64;
            }
            m[r][4 + r] = 1.0;
        }
        for col in 0..4 {
            // 选主元
            let mut pivot = col;
            for r in (col + 1)..4 {
                if m[r][col].abs() > m[pivot][col].abs() { pivot = r; }
            }
            if m[pivot][col].abs() < 1e-12 { return Self::identity(); }
            m.swap(col, pivot);
            let inv_p = 1.0 / m[col][col];
            for c in 0..8 { m[col][c] *= inv_p; }
            for r in 0..4 {
                if r == col { continue; }
                let factor = m[r][col];
                if factor.abs() < 1e-12 { continue; }
                for c in 0..8 { m[r][c] -= factor * m[col][c]; }
            }
        }
        let mut out = Self::identity();
        for r in 0..4 {
            for c in 0..4 {
                out.cols[c][r] = m[r][4 + c] as f32;
            }
        }
        out
    }
}
