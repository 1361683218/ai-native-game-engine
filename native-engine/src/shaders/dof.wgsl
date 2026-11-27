// DOF Pass —— 景深（提炼自 UE5.6 CircleDOFCommon.ush / DiaphragmDOF）
// 单 pass 简化版：带符号 CoC + 16 点同心环 bokeh 采样 + 防前景 bleed
// 放在 TAA 之后（用平滑后的色算景深，避免噪点）

struct DOFUniforms {
    inv_view_proj: mat4x4<f32>,   // 深度重建世界坐标 → 视距
    params: vec4<f32>,            // x=focus_distance, y=aperture_radius(CoC 上限像素), z=max_coc, w=enabled
    texel: vec4<f32>,             // xy=1/wh, z=near, w=far
};

@group(0) @binding(0) var<uniform> u: DOFUniforms;
@group(0) @binding(1) var scene_color: texture_2d<f32>;
@group(0) @binding(2) var scene_depth: texture_depth_2d;
@group(0) @binding(3) var linear_sampler: sampler;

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

// 线性视距（透视深度 → 米）
fn linear_depth(depth: f32) -> f32 {
    let n = u.texel.z;
    let f = u.texel.w;
    return (n * f) / (f - depth * (f - n));
}

// 带符号 CoC（UE CircleDOFCommon.ush:10）：近景负、远景正
fn coc_radius(depth: f32) -> f32 {
    let scene_dist = linear_depth(depth);
    let focus = u.params.x;
    // ((d - focus) / d) × 光圈半径；近景为负
    let coc = ((scene_dist - focus) / max(scene_dist, 1e-3)) * u.params.y;
    return clamp(coc, -u.params.z, u.params.z);
}

// golden angle 同心环采样方向（UE DOFGatherKernel.ush 的简化）
fn disk_sample(i: u32, count: u32) -> vec2<f32> {
    // 两个环：内环半径 0.45、外环 1.0，每环 count/2 点
    let golden = 2.39996323; // π(3-√5)
    let angle = f32(i) * golden;
    let radius = select(0.45, 1.0, i >= count / 2u);
    return vec2<f32>(cos(angle), sin(angle)) * radius;
}

@fragment
fn fs_dof(in: FullscreenOut) -> @location(0) vec4<f32> {
    let pixel = vec2<i32>(in.pos.xy);
    let center = textureLoad(scene_color, pixel, 0).rgb;
    if (u.params.w < 0.5 || u.params.y <= 0.0) { return vec4<f32>(center, 1.0); }

    let depth = textureLoad(scene_depth, pixel, 0);
    if (depth >= 1.0) { return vec4<f32>(center, 1.0); }

    let coc_c = coc_radius(depth);
    let abs_coc = abs(coc_c);
    if (abs_coc < 0.75) { return vec4<f32>(center, 1.0); } // 对焦区域不模糊

    let dims = vec2<f32>(textureDimensions(scene_color));
    let count = 16u;
    var sum = center;
    var weight_sum = 1.0;

    for (var i = 0u; i < count; i++) {
        let dir = disk_sample(i, count);
        // 按当前像素 CoC 半径偏移采样（bokeh 大小由失焦程度决定）
        let offset = dir * abs_coc;
        let si = clamp(pixel + vec2<i32>(offset), vec2<i32>(0), vec2<i32>(dims) - vec2<i32>(1));
        let s_depth = textureLoad(scene_depth, si, 0);
        if (s_depth >= 1.0) { continue; }

        let s_coc = coc_radius(s_depth);
        // 防 bleed：只接受"样本失焦范围能覆盖到当前像素"的样本
        // UE 的核心：样本 CoC 半径 >= 采样距离 → 该样本的光确实扩散到了这里
        let sample_dist = length(offset);
        let s_abs = abs(s_coc);
        // 前景（s_coc<0）权重更高——前景虚化要盖住背景
        var w = 1.0;
        if (s_coc >= 0.0) {
            w = clamp((s_abs - sample_dist + 1.0) / 2.0, 0.0, 1.0);
        } else {
            w = clamp((-s_coc - sample_dist + 2.0) / 3.0, 0.0, 1.0) * 1.5;
        }
        sum += textureLoad(scene_color, si, 0).rgb * w;
        weight_sum += w;
    }

    let blurred = sum / weight_sum;
    // 前景模糊更强：当前像素是前景时直接接受更多样本色
    let blend = clamp(abs_coc / u.params.z, 0.0, 1.0);
    return vec4<f32>(mix(center, blurred, blend), 1.0);
}
