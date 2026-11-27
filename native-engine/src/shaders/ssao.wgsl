// SSAO Pass —— 简化版 GTAO（提炼自 UE5.6 PostProcessAmbientOcclusion.usf）
// 核心思路对齐 UE：随机方向 + 多步地平线搜索 + 距离衰减，但不做 HZB/mip。
// 输出：R16Float 单通道 AO（1 = 无遮挡，0 = 全遮挡）

struct AOUniforms {
    inv_view_proj: mat4x4<f32>,
    view_proj: mat4x4<f32>,
    camera_pos: vec4<f32>,
    // x=world_radius, y=fov_scale(高度×invTanHalfFov), z=fade_mul, w=fade_add
    params: vec4<f32>,
    texel: vec4<f32>, // xy = 1/width,1/height
};

@group(0) @binding(0) var<uniform> u: AOUniforms;
@group(0) @binding(1) var gbuffer_a: texture_2d<f32>;
@group(0) @binding(2) var scene_depth: texture_depth_2d;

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

fn reconstruct_world(uv: vec2<f32>, depth: f32) -> vec3<f32> {
    let ndc = vec4<f32>(uv.x * 2.0 - 1.0, uv.y * 2.0 - 1.0, depth, 1.0);
    let world = u.inv_view_proj * ndc;
    return world.xyz / world.w;
}

// Interleaved gradient noise（UE GetRandomVector 用同一个函数）
fn ign(p: vec2<f32>) -> f32 {
    return fract(52.9829189 * fract(dot(p, vec2<f32>(0.06711056, 0.00583715))));
}

fn hash_angle(p: vec2<f32>, dir_idx: f32) -> f32 {
    return fract(ign(p) + dir_idx * 0.617); // golden ratio 旋转（UE :904）
}

@fragment
fn fs_ssao(in: FullscreenOut) -> @location(0) vec4<f32> {
    let pixel = vec2<i32>(in.pos.xy);
    let ga = textureLoad(gbuffer_a, pixel, 0);
    // 天空/无几何体：AO = 1
    if (ga.a < 0.5) { return vec4<f32>(1.0, 0.0, 0.0, 1.0); }

    let depth = textureLoad(scene_depth, pixel, 0);
    if (depth >= 1.0) { return vec4<f32>(1.0, 0.0, 0.0, 1.0); }

    let world_pos = reconstruct_world(in.uv, depth);
    let N = normalize(ga.xyz * 2.0 - 1.0);
    let V = normalize(u.camera_pos.xyz - world_pos);
    let view_dist = length(u.camera_pos.xyz - world_pos);

    // UE :872 — 世界半径换算成屏幕像素半径
    let radius_px = clamp(u.params.x * u.params.y / max(view_dist, 0.1), 4.0, 96.0);
    let step = radius_px / 5.0;
    let atten = 2.0 / (u.params.x * u.params.x); // UE :874

    let noise = ign(in.pos.xy) * 6.2831853;
    var sum = 0.0;
    let num_dirs = 8;
    let num_steps = 4;

    for (var d = 0; d < num_dirs; d++) {
        // 屏幕空间的随机方向（golden ratio 旋转）
        let angle = noise + f32(d) * 0.785398163; // 8 方向均分 π/4
        let dir = vec2<f32>(cos(angle), sin(angle));
        let jitter = hash_angle(in.pos.xy, f32(d));

        var max_cos = -1.0; // 最大地平线余弦（最陡遮挡）
        for (var s = 1; s <= num_steps; s++) {
            let dist = (f32(s) + jitter) * step;
            let sample_uv = in.uv + dir * dist * u.texel.xy;
            if (sample_uv.x < 0.0 || sample_uv.x > 1.0 || sample_uv.y < 0.0 || sample_uv.y > 1.0) { break; }

            let sample_pixel = vec2<i32>(sample_uv * vec2<f32>(textureDimensions(gbuffer_a)));
            let sample_ga = textureLoad(gbuffer_a, sample_pixel, 0);
            if (sample_ga.a < 0.5) { continue; } // 天空不遮挡

            let sample_depth = textureLoad(scene_depth, sample_pixel, 0);
            let sample_world = reconstruct_world(sample_uv, sample_depth);
            let delta = sample_world - world_pos;
            let dist_len = length(delta);
            if (dist_len < 1e-4) { continue; }

            // 地平线角：采样点相对法线的仰角
            let cos_horizon = dot(delta / dist_len, N);
            // 距离衰减（UE AttenFactor * d²）
            let falloff = 1.0 - min(dist_len * dist_len * atten, 1.0);
            if (falloff > 0.0) {
                max_cos = max(max_cos, cos_horizon * falloff);
            }
        }
        // 可见性积分：地平线越高（cos 越大）遮挡越强
        sum += 1.0 - max(max_cos, 0.0);
    }

    var ao = sum / f32(num_dirs);
    ao = clamp(ao, 0.0, 1.0);

    // UE :916 — 距离淡出，远处 AO 趋近 1
    ao = mix(ao, 1.0, clamp(view_dist * u.params.z, 0.0, 1.0));

    // 强度混合：params.w=0 时 AO=1（关闭），1 时全强度
    ao = mix(1.0, ao, clamp(u.params.w, 0.0, 1.0));
    return vec4<f32>(ao, 0.0, 0.0, 1.0);
}
