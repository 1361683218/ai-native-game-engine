// Particle Pass —— GPU billboard 粒子
// 粒子位置由 CPU 按 time 确定性求值（见 src/particles.rs），GPU 只负责面向相机的
// 四边形展开与径向衰减。加法混合写进 HDR 场景色，随后走 bloom / DOF / TAA。

struct ParticleUniforms {
    view_proj: mat4x4<f32>,
    camera_right: vec4<f32>,
    camera_up: vec4<f32>,
    params: vec4<f32>, // x=time, y=全局强度, z/w=unused
};

struct Particle {
    pos_size: vec4<f32>, // xyz=世界坐标, w=billboard 半径
    color: vec4<f32>,    // rgb=HDR 颜色, a=生命周期 alpha
    misc: vec4<f32>,     // x=kind, y=seed
};

@group(0) @binding(0) var<uniform> u: ParticleUniforms;
@group(0) @binding(1) var<storage, read> particles: array<Particle>;

const QUAD = array<vec2<f32>, 6>(
    vec2<f32>(-1.0, -1.0), vec2<f32>(1.0, -1.0), vec2<f32>(-1.0, 1.0),
    vec2<f32>(-1.0, 1.0),  vec2<f32>(1.0, -1.0), vec2<f32>(1.0, 1.0),
);

struct VsOut {
    @builtin(position) pos: vec4<f32>,
    @location(0) uv: vec2<f32>,
    @location(1) color: vec4<f32>,
    @location(2) misc: vec2<f32>,
};

@vertex
fn vs_main(@builtin(vertex_index) vi: u32, @builtin(instance_index) ii: u32) -> VsOut {
    let p = particles[ii];
    let q = QUAD[vi];
    let world = p.pos_size.xyz
        + u.camera_right.xyz * q.x * p.pos_size.w
        + u.camera_up.xyz * q.y * p.pos_size.w;
    var out: VsOut;
    out.pos = u.view_proj * vec4<f32>(world, 1.0);
    out.uv = q * 0.5 + vec2<f32>(0.5, 0.5);
    out.color = p.color;
    out.misc = vec2<f32>(p.misc.x, p.misc.y);
    return out;
}

@fragment
fn fs_main(in: VsOut) -> @location(0) vec4<f32> {
    let d = in.uv - vec2<f32>(0.5, 0.5);
    let r2 = dot(d, d) * 4.0;
    if (r2 > 1.0) {
        return vec4<f32>(0.0, 0.0, 0.0, 0.0);
    }
    let kind = u32(in.misc.x + 0.5);
    var a: f32;
    if (kind == 1u) {
        // ember：火星闪烁
        let flick = 0.75 + 0.25 * sin(u.params.x * 13.0 + in.misc.y * 30.0);
        a = exp(-r2 * 5.0) * flick;
    } else if (kind == 2u) {
        // smoke：宽软团
        a = exp(-r2 * 2.2) * 0.35;
    } else if (kind == 3u) {
        // star：十字星芒 + 亮核
        let core = exp(-r2 * 18.0);
        let cx = exp(-abs(d.y) * 45.0) * exp(-abs(d.x) * 2.5);
        let cy = exp(-abs(d.x) * 45.0) * exp(-abs(d.y) * 2.5);
        a = core + (cx + cy) * 0.55;
    } else {
        // soft：萤火/尘埃
        a = exp(-r2 * 3.5);
    }
    let alpha = clamp(a * in.color.a, 0.0, 1.0);
    return vec4<f32>(in.color.rgb * alpha * u.params.y, alpha);
}
