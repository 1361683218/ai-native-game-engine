// HZB 调试可视化：把 mip2 深度金字塔显示为灰度（近=亮，远=暗）。
@group(0) @binding(0) var hzb_tex: texture_2d<f32>;
@group(0) @binding(1) var linear_sampler: sampler;

struct VertexOut {
    @builtin(position) clip: vec4<f32>,
    @location(0) uv: vec2<f32>,
};

@vertex
fn vs_fullscreen(@builtin(vertex_index) vi: u32) -> VertexOut {
    let positions = array<vec2<f32>, 3>(
        vec2<f32>(-1.0, -1.0), vec2<f32>(3.0, -1.0), vec2<f32>(-1.0, 3.0),
    );
    let p = positions[vi];
    var out: VertexOut;
    out.clip = vec4<f32>(p, 0.0, 1.0);
    out.uv = vec2<f32>(p.x * 0.5 + 0.5, 1.0 - (p.y * 0.5 + 0.5));
    return out;
}

@fragment
fn fs_hzb_debug(in: VertexOut) -> @location(0) vec4<f32> {
    let d = textureSample(hzb_tex, linear_sampler, in.uv).r;
    // 标准 depth 非线性且场景多为远景(d≈1)，用 1-d 反转 + gamma 拉伸让近处结构可见
    let vis = pow(clamp(1.0 - d, 0.0, 1.0), 0.18);
    return vec4<f32>(vec3<f32>(vis), 1.0);
}
