// HZB（Hierarchical Z-Buffer）金字塔生成 —— 对标 UE FHZBOcclusionTester。
// mip0 从场景 depth 取 2×2 max（标准 depth：越大越近，取 max 作保守遮挡）；
// 后续 mip 从上一级 R32Float 取 2×2 max。
// 两个 entry point 共用一个全屏三角形。

@group(0) @binding(1) var src_tex: texture_2d<f32>;
@group(0) @binding(2) var src_depth: texture_depth_2d;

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

// 取 2×2 邻域最大深度（保守：远处的小物体不会错误遮挡）
fn max2x2_float(base: vec2<i32>) -> f32 {
    let s = vec2<i32>(textureDimensions(src_tex));
    var m = 0.0;
    for (var dy = 0; dy < 2; dy++) {
        for (var dx = 0; dx < 2; dx++) {
            let p = clamp(base * 2 + vec2<i32>(dx, dy), vec2<i32>(0), s - vec2<i32>(1));
            m = max(m, textureLoad(src_tex, p, 0).r);
        }
    }
    return m;
}
fn max2x2_depth(base: vec2<i32>) -> f32 {
    let s = vec2<i32>(textureDimensions(src_depth));
    var m = 0.0;
    for (var dy = 0; dy < 2; dy++) {
        for (var dx = 0; dx < 2; dx++) {
            let p = clamp(base * 2 + vec2<i32>(dx, dy), vec2<i32>(0), s - vec2<i32>(1));
            m = max(m, textureLoad(src_depth, p, 0));
        }
    }
    return m;
}

@fragment
fn fs_from_depth(in: VertexOut) -> @location(0) vec4<f32> {
    let base = vec2<i32>(in.clip.xy);
    return vec4<f32>(max2x2_depth(base), 0.0, 0.0, 1.0);
}

@fragment
fn fs_downsample(in: VertexOut) -> @location(0) vec4<f32> {
    let base = vec2<i32>(in.clip.xy);
    return vec4<f32>(max2x2_float(base), 0.0, 0.0, 1.0);
}
