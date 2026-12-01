// TAA Pass —— 时序抗锯齿（提炼自 UE5.6 TemporalAA.usf）
// 核心：jitter 采样 → 历史重投影 → 3x3 邻域 clamp（防 ghosting）→ 指数混合
// 输入是线性 HDR（在 bloom 之前），输出同样是线性 HDR

struct TAAUniforms {
    inv_view_proj: mat4x4<f32>,      // 当前帧 jittered 的逆矩阵（从深度重建世界坐标）
    prev_view_proj: mat4x4<f32>,     // 上一帧 viewProj（重投影历史 UV）
    texel: vec4<f32>,                // xy = 1/width,1/height
    params: vec4<f32>,               // x=当前帧权重(0.1), y=历史有效(0/1), z,w=unused
};

@group(0) @binding(0) var<uniform> u: TAAUniforms;
@group(0) @binding(1) var current_color: texture_2d<f32>;
@group(0) @binding(2) var history_color: texture_2d<f32>;
@group(0) @binding(3) var scene_depth: texture_depth_2d;
@group(0) @binding(4) var linear_sampler: sampler;

struct FullscreenOut {
    @builtin(position) pos: vec4<f32>,
    @location(0) uv: vec2<f32>,
};

@vertex
fn vs_fullscreen(@builtin(vertex_index) i: u32) -> FullscreenOut {
    let x = f32((i << 1u) & 2u);
    let y = f32(i & 2u);
    var out: FullscreenOut;
    out.pos = vec4<f32>(x * 2.0 - 1.0, 1.0 - y * 2.0, 0.0, 1.0);
    out.uv = vec2<f32>(x, 1.0 - y);
    return out;
}

fn luma(c: vec3<f32>) -> f32 {
    return dot(c, vec3<f32>(0.2126, 0.7152, 0.0722));
}

@fragment
fn fs_taa(in: FullscreenOut) -> @location(0) vec4<f32> {
    let pixel = vec2<i32>(in.pos.xy);
    let current = textureLoad(current_color, pixel, 0).rgb;

    // 第一帧或历史无效：直接输出当前帧（TAA 需要时间积累）
    if (u.params.y < 0.5) {
        return vec4<f32>(current, 1.0);
    }

    // 从深度重建世界坐标 → 上一帧 viewProj 投影回历史 UV
    let depth = textureLoad(scene_depth, pixel, 0);
    var history_uv = in.uv;
    if (depth < 1.0) {
        let ndc = vec4<f32>(in.uv.x * 2.0 - 1.0, in.uv.y * 2.0 - 1.0, depth, 1.0);
        let world = u.inv_view_proj * ndc;
        let world_pos = world.xyz / world.w;
        let prev_clip = u.prev_view_proj * vec4<f32>(world_pos, 1.0);
        if (prev_clip.w > 1e-5) {
            let prev_ndc = prev_clip.xyz / prev_clip.w;
            history_uv = vec2<f32>(prev_ndc.x * 0.5 + 0.5, prev_ndc.y * 0.5 + 0.5);
        }
    }
    // 防 view rect 外 NaN（UE :1846）
    history_uv = clamp(history_uv, vec2<f32>(0.0), vec2<f32>(1.0));

    let history = textureSampleLevel(history_color, linear_sampler, history_uv, 0.0).rgb;

    // 3x3 邻域 bbox（UE ComputeNeighborhoodBoundingbox :1696）
    var lo = current;
    var hi = current;
    for (var dy = -1; dy <= 1; dy++) {
        for (var dx = -1; dx <= 1; dx++) {
            let p = pixel + vec2<i32>(dx, dy);
            let c = textureLoad(current_color, p, 0).rgb;
            lo = min(lo, c);
            hi = max(hi, c);
        }
    }

    // 邻域裁剪：把历史色拉回当前邻域范围（UE ClampHistory :1933）
    let clamped_history = clamp(history, lo, hi);

    // 指数混合：当前帧权重小 → 时间平滑；大 → 响应快（UE BlendFinal :2227）
    let blend = clamp(u.params.x, 0.0, 1.0);
    let result = mix(clamped_history, current, blend);
    return vec4<f32>(result, 1.0);
}
