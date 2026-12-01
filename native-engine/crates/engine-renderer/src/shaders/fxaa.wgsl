// FXAA 3.11 简化版（对标 UE FXAAShader.usf 的 FXAA_PRESET=3 / PC 路径）。
// 关键约束（来自 NVIDIA Fxaa3_11.usf 注释）：
//   - 必须在 tonemap 之后、LDR 非线性空间做
//   - 亮度用感知空间：sqrt(dot(rgb, [0.299, 0.587, 0.114]))
// 我们的 composite 已输出 gamma 2.2 空间，正好符合要求。

struct FxaaUniforms {
    rcp_frame: vec4<f32>,  // xy = 1/width, 1/height
    params: vec4<f32>,     // x=subpix(0.75), y=edgeThreshold(0.166), z=edgeThresholdMin(0.0833), w=unused
};

@group(0) @binding(0) var<uniform> u: FxaaUniforms;
@group(0) @binding(1) var linear_sampler: sampler;
@group(0) @binding(2) var src_tex: texture_2d<f32>;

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

fn luma(rgb: vec3<f32>) -> f32 {
    return sqrt(dot(rgb, vec3<f32>(0.299, 0.587, 0.114)));
}

@fragment
fn fs_fxaa(in: VertexOut) -> @location(0) vec4<f32> {
    let rcp = u.rcp_frame.xy;
    let subpix = u.params.x;
    let edge = u.params.y;
    let edge_min = u.params.z;

    let rgb_m = textureSample(src_tex, linear_sampler, in.uv).rgb;
    let l_m = luma(rgb_m);
    let l_nw = luma(textureSample(src_tex, linear_sampler, in.uv + vec2<f32>(-1.0, -1.0) * rcp).rgb);
    let l_ne = luma(textureSample(src_tex, linear_sampler, in.uv + vec2<f32>( 1.0, -1.0) * rcp).rgb);
    let l_sw = luma(textureSample(src_tex, linear_sampler, in.uv + vec2<f32>(-1.0,  1.0) * rcp).rgb);
    let l_se = luma(textureSample(src_tex, linear_sampler, in.uv + vec2<f32>( 1.0,  1.0) * rcp).rgb);
    let l_min = min(l_m, min(min(l_nw, l_ne), min(l_sw, l_se)));
    let l_max = max(l_m, max(max(l_nw, l_ne), max(l_sw, l_se)));
    let range = l_max - l_min;

    // 平坦区域直接返回，避免不必要的模糊
    if (range < max(edge_min, range * 0.5)) {
        return vec4<f32>(rgb_m, 1.0);
    }

    // 边缘方向：north/south 与 east/west 的对比
    let dir_n = abs(l_ne - l_nw);
    let dir_s = abs(l_se - l_sw);
    let dir_e = abs(l_ne - l_se);
    let dir_w = abs(l_nw - l_sw);
    let dir_reduce = max(dir_n + dir_s, dir_e + dir_w);
    let dir_min = min(dir_n + dir_s, dir_e + dir_w);

    // 决定是水平还是垂直模糊
    let horizontal = dir_reduce > dir_min;
    let dir_walk = select(
        vec2<f32>(dir_w + dir_e + 0.5 * (dir_n + dir_s), 0.0),
        vec2<f32>(0.0, dir_n + dir_s + 0.5 * (dir_w + dir_e)),
        horizontal
    );
    let rcp_dir = select(vec2<f32>(rcp.x, 0.0), vec2<f32>(0.0, rcp.y), horizontal);

    // 沿边缘方向寻找两端（FXAA 的 span 搜索，简化为固定 4 步）
    let pos_m = in.uv;
    var pos_a = pos_m + rcp_dir * -1.0;
    var pos_b = pos_m + rcp_dir *  1.0;
    let lum_a0 = luma(textureSample(src_tex, linear_sampler, pos_a).rgb);
    let lum_b0 = luma(textureSample(src_tex, linear_sampler, pos_b).rgb);
    let span_a = clamp(abs(lum_a0 - l_m) / max(range, 1e-4), 0.0, 1.0);
    let span_b = clamp(abs(lum_b0 - l_m) / max(range, 1e-4), 0.0, 1.0);
    pos_a = pos_a - rcp_dir * (1.0 + span_a * 3.0);
    pos_b = pos_b + rcp_dir * (1.0 + span_b * 3.0);

    let lum_a = luma(textureSample(src_tex, linear_sampler, pos_a).rgb);
    let lum_b = luma(textureSample(src_tex, linear_sampler, pos_b).rgb);
    let edge_a = clamp((abs(lum_a - l_m) / max(range, 1e-4) - 0.5) * 2.0, 0.0, 1.0);
    let edge_b = clamp((abs(lum_b - l_m) / max(range, 1e-4) - 0.5) * 2.0, 0.0, 1.0);
    let weight = clamp(1.0 - max(edge_a, edge_b), 0.0, 1.0);
    let final_pos = mix(pos_a, pos_b, 0.5);
    let rgb_a = textureSample(src_tex, linear_sampler, final_pos).rgb;

    // subpix 混合量：UE preset 3 用 0.75
    let blend = clamp(weight * subpix, 0.0, 1.0);
    return vec4<f32>(mix(rgb_m, rgb_a, blend), 1.0);
}
