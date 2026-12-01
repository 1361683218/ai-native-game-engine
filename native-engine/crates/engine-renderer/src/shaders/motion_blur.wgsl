// Motion Blur Pass —— 屏幕空间运动模糊（提炼自 UE5.6 MobileMotionBlur / PostProcessMotionBlur）
// 逐像素从深度重建世界坐标 → 投影到上一帧得到屏幕空间速度 → 沿速度方向 gather 采样。
// 不依赖 velocity buffer：TAA 已有的 stable/prev viewProj 就够用。
// 深度权重剔除前后景串色（前景 bleed），启用/强度由场景控制，默认直通。

struct MotionBlurUniforms {
    inv_view_proj: mat4x4<f32>,   // 当前帧稳定 invViewProj（无 jitter）
    prev_view_proj: mat4x4<f32>,  // 上一帧稳定 viewProj（视频模式用 time-dt 重建）
    params: vec4<f32>,            // x=intensity, y=samples, z=enabled, w=unused
    texel: vec4<f32>,             // xy=1/wh, z=near, w=far
};

@group(0) @binding(0) var<uniform> u: MotionBlurUniforms;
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

fn reconstruct_world(uv: vec2<f32>, depth: f32) -> vec3<f32> {
    let ndc = vec4<f32>(uv.x * 2.0 - 1.0, uv.y * 2.0 - 1.0, depth, 1.0);
    let world = u.inv_view_proj * ndc;
    return world.xyz / world.w;
}

fn linear_depth(depth: f32) -> f32 {
    let n = u.texel.z;
    let f = u.texel.w;
    return (n * f) / (f - depth * (f - n));
}

@fragment
fn fs_motion_blur(in: FullscreenOut) -> @location(0) vec4<f32> {
    let pixel = vec2<i32>(in.pos.xy);
    let center = textureLoad(scene_color, pixel, 0).rgb;
    if (u.params.z < 0.5 || u.params.x <= 0.0) {
        return vec4<f32>(center, 1.0);
    }
    let res = vec2<f32>(1.0 / u.texel.x, 1.0 / u.texel.y);
    let depth = textureLoad(scene_depth, pixel, 0);
    let world = reconstruct_world(in.uv, depth); // depth=1 时重建远平面，天空随相机旋转也会拖影
    let prev_clip = u.prev_view_proj * vec4<f32>(world, 1.0);
    if (prev_clip.w <= 1e-4) {
        return vec4<f32>(center, 1.0);
    }
    let prev_ndc = prev_clip.xyz / prev_clip.w;
    let prev_uv = vec2<f32>(prev_ndc.x * 0.5 + 0.5, prev_ndc.y * 0.5 + 0.5);
    // in.uv.y 向上（1=屏幕顶部），纹理 V 向下（0=顶部）。
    // 速度在 in.uv 空间求出，采样屏幕纹理前必须把 Y 反向，否则会取到关于水平中线对称的位置。
    let velocity = (in.uv - prev_uv) * u.params.x;
    let vel_tex = vec2<f32>(velocity.x, -velocity.y);
    let tex_uv = in.pos.xy / res; // 当前像素对应的纹理采样坐标（pos.y=0 是顶部）
    let speed_px = length(velocity * res);
    if (speed_px < 1.2) {
        return vec4<f32>(center, 1.0);
    }
    // 限幅避免极端速度把整帧糊掉（UE 的 MaxBlurRadius 思路）
    let scale = min(1.0, 40.0 / speed_px);

    let n = max(u32(u.params.y), 2u);
    let center_lin = linear_depth(depth);
    var sum = center;
    var total = 1.0;
    for (var i = 1u; i < n; i = i + 1u) {
        let t = (f32(i) / f32(n - 1u) - 0.5) * scale;
        let sample_uv = clamp(tex_uv + vel_tex * t, vec2<f32>(0.0), vec2<f32>(1.0));
        let sample_px = vec2<i32>(sample_uv * res);
        let sd = textureLoad(scene_depth, sample_px, 0);
        let dl = linear_depth(sd);
        // 深度权重：样本与中心距离差异大则排除，防前景色渗到背景（或反之）
        let dz = abs(dl - center_lin) / max(center_lin * 0.25, 0.5);
        let depth_w = clamp(1.0 - dz, 0.0, 1.0);
        let edge_w = 1.0 - 0.35 * abs(t) * 2.0;
        let wgt = depth_w * max(edge_w, 0.05);
        let sc = textureSampleLevel(scene_color, linear_sampler, sample_uv, 0.0);
        sum = sum + sc.rgb * wgt;
        total = total + wgt;
    }
    return vec4<f32>(sum / max(total, 1e-3), 1.0);
}
