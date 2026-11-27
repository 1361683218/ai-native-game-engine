// 天空 Pass —— 全屏三角形，按射线方向渲染程序化天空。
// 对应 UE 的 SkyAtmosphere pass（源码 :1530 注释要求大气最先算）。
// 无顶点缓冲：用 vertex_index 生成覆盖屏幕的大三角形。
// 射线用相机基向量直接构造，不做矩阵求逆（更稳）。

struct SkyUniforms {
    cam_right: vec4<f32>,    // xyz = right,   w = tan(fov/2)
    cam_up: vec4<f32>,       // xyz = up,      w = aspect
    cam_forward: vec4<f32>,  // xyz = forward, w = 0
    camera_pos: vec4<f32>,
    sun_dir: vec4<f32>,      // xyz = 指向太阳方向, w = 太阳盘强度
    params: vec4<f32>,       // x = exposure
};

@group(0) @binding(0) var<uniform> u: SkyUniforms;

struct VertexOut {
    @builtin(position) clip: vec4<f32>,
    @location(0) ndc: vec2<f32>,
};

@vertex
fn vs_main(@builtin(vertex_index) vi: u32) -> VertexOut {
    let positions = array<vec2<f32>, 3>(
        vec2<f32>(-1.0, -1.0),
        vec2<f32>( 3.0, -1.0),
        vec2<f32>(-1.0,  3.0),
    );
    let p = positions[vi];
    var out: VertexOut;
    out.clip = vec4<f32>(p, 0.9999, 1.0); // 深度贴近远平面，让物体覆盖
    out.ndc = p;
    return out;
}

// 输出线性 HDR；tone mapping 留到后处理链。

@fragment
fn fs_main(in: VertexOut) -> @location(0) vec4<f32> {
    let tan_half = u.cam_right.w;
    let aspect = u.cam_up.w;
    let dir = normalize(
        u.cam_forward.xyz
        + u.cam_right.xyz * in.ndc.x * tan_half * aspect
        + u.cam_up.xyz * in.ndc.y * tan_half
    );

    let h = clamp(dir.y * 0.5 + 0.5, 0.0, 1.0);
    let horizon = vec3<f32>(0.72, 0.80, 0.86);
    let zenith = vec3<f32>(0.16, 0.34, 0.60);
    var col = mix(horizon, zenith, pow(h, 0.7));

    let sunDot = max(dot(dir, normalize(u.sun_dir.xyz)), 0.0);
    let disc = pow(sunDot, 2048.0) * u.sun_dir.w;
    let glow = pow(sunDot, 24.0) * 0.3;
    col += vec3<f32>(1.0, 0.86, 0.66) * (disc + glow);

    return vec4<f32>(col, 1.0);
}
