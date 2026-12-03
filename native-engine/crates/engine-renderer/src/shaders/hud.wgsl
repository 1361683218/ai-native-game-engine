// HUD overlay：全屏三角形采样 CPU 合成的 RGBA 文字层，在 composite 之后 LoadOp::Load 叠加。
@group(0) @binding(0) var hud_tex: texture_2d<f32>;
@group(0) @binding(1) var hud_sampler: sampler;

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
fn fs_hud(in: VertexOut) -> @location(0) vec4<f32> {
    let c = textureSample(hud_tex, hud_sampler, in.uv);
    // 文字像素不透明覆盖，其余透明显露底图（alpha blend 已在 pipeline 配置）
    return c;
}
