// Glass Pass —— 屏幕空间折射玻璃（提炼自 rust-glass 的 Liquid Glass 思路）
// 输入：SSR 之后的场景 HDR 色 + GBufferA 法线 + GBufferC(BaseColor.rgb / glass mask.a) + 深度
// 输出：scene 与折射玻璃的合成 HDR（插在 SSR 与 Fog 之间）
//
// 算法：每个 glass mask>0 的像素，用 GBuffer 法线把视线折射进物体，
// 把折射射线终点投影回屏幕采样背景；R/G/B 用不同 ior 产生色散；
// 9-tap 圆域模糊做磨砂质感；Fresnel 边缘混入反射。

struct GlassUniforms {
    inv_view_proj: mat4x4<f32>,   // 从深度重建世界坐标
    view_proj: mat4x4<f32>,       // 世界坐标 → 屏幕（折射终点投影）
    camera_pos: vec4<f32>,        // xyz=相机世界位置, w=启用标志
    params: vec4<f32>,            // x=ior, y=dispersion, z=blur_px, w=thickness
    texel: vec4<f32>,             // xy=1/w,1/h
};

@group(0) @binding(0) var<uniform> u: GlassUniforms;
@group(0) @binding(1) var scene_color: texture_2d<f32>;
@group(0) @binding(2) var gbuffer_normal: texture_2d<f32>;
@group(0) @binding(3) var gbuffer_cs: texture_2d<f32>;   // rgb=BaseColor, a=glass mask
@group(0) @binding(4) var scene_depth: texture_depth_2d;
@group(0) @binding(5) var linear_sampler: sampler;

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

fn world_from_depth(uv: vec2<f32>, depth: f32) -> vec3<f32> {
    let ndc = vec4<f32>(uv.x * 2.0 - 1.0, uv.y * 2.0 - 1.0, depth, 1.0);
    let world = u.inv_view_proj * ndc;
    return world.xyz / world.w;
}

fn screen_from_world(world_pos: vec3<f32>) -> vec3<f32> {
    let clip = u.view_proj * vec4<f32>(world_pos, 1.0);
    if (clip.w <= 1e-5) { return vec3<f32>(-1.0); }
    let ndc = clip.xyz / clip.w;
    return vec3<f32>(ndc.x * 0.5 + 0.5, ndc.y * 0.5 + 0.5, ndc.z);
}

// 9-tap 圆域模糊：磨砂玻璃的粗糙度近似（半径由 uniform 控制）
fn sample_blurred(uv: vec2<f32>, radius: f32) -> vec3<f32> {
    if (uv.x < 0.0 || uv.x > 1.0 || uv.y < 0.0 || uv.y > 1.0) { return vec3<f32>(0.0); }
    if (radius < 0.5) {
        return textureSampleLevel(scene_color, linear_sampler, uv, 0.0).rgb;
    }
    let dims = vec2<f32>(textureDimensions(scene_color));
    let step = radius / dims;
    var sum = textureSampleLevel(scene_color, linear_sampler, uv, 0.0).rgb;
    // 内圈 4 点（半径 0.6）+ 外圈 4 点（半径 1.0），等权 9-tap
    let ring = array<vec2<f32>, 8>(
        vec2<f32>( 0.6,  0.0), vec2<f32>(-0.6,  0.0), vec2<f32>( 0.0,  0.6), vec2<f32>( 0.0, -0.6),
        vec2<f32>( 0.7,  0.7), vec2<f32>(-0.7,  0.7), vec2<f32>( 0.7, -0.7), vec2<f32>(-0.7, -0.7),
    );
    for (var i = 0; i < 8; i++) {
        sum += textureSampleLevel(scene_color, linear_sampler, uv + ring[i] * step, 0.0).rgb;
    }
    return sum / 9.0;
}

// 把一个 ior 的折射方向投影成屏幕 UV
fn refract_uv(V: vec3<f32>, N: vec3<f32>, world_pos: vec3<f32>, ior: f32, thickness: f32) -> vec2<f32> {
    // 从空气进入介质：eta = 1/ior，入射方向 = -V
    let T = refract(-V, N, 1.0 / max(ior, 1.01));
    let hit = world_pos + T * thickness;
    return screen_from_world(hit).xy;
}

@fragment
fn fs_glass(in: FullscreenOut) -> @location(0) vec4<f32> {
    let pixel = vec2<i32>(in.pos.xy);
    let scene = textureLoad(scene_color, pixel, 0).rgb;
    let gc = textureLoad(gbuffer_cs, pixel, 0);
    let mask = gc.a;
    // 没有玻璃 / pass 关闭 → 直通
    if (mask <= 0.001 || u.camera_pos.w < 0.5) { return vec4<f32>(scene, 1.0); }
    let depth = textureLoad(scene_depth, pixel, 0);
    if (depth >= 1.0) { return vec4<f32>(scene, 1.0); }

    let ga = textureLoad(gbuffer_normal, pixel, 0);
    let N = normalize(ga.xyz * 2.0 - 1.0);
    let world_pos = world_from_depth(in.uv, depth);
    let V = normalize(u.camera_pos.xyz - world_pos);   // 表面 → 相机
    let NoV = max(dot(N, V), 0.0);
    let thickness = u.params.w * mask;
    let ior = u.params.x;
    let disp = u.params.y;
    let blur = u.params.z;

    // 色散：蓝光偏折更多（ior 更高），红光更少
    let ruv = refract_uv(V, N, world_pos, ior - disp, thickness);
    let guv = refract_uv(V, N, world_pos, ior, thickness);
    let buv = refract_uv(V, N, world_pos, ior + disp, thickness);
    var refracted = vec3<f32>(0.0);
    refracted.r = sample_blurred(ruv, blur).r;
    refracted.g = sample_blurred(guv, blur).g;
    refracted.b = sample_blurred(buv, blur).b;

    // Fresnel 边缘反射：掠射角反射增强，采样反射方向背景
    let fresnel = 0.04 + 0.96 * pow(1.0 - NoV, 5.0);
    let R = reflect(-V, N);
    let refl_uv = screen_from_world(world_pos + R * thickness).xy;
    let reflection = sample_blurred(refl_uv, blur * 0.5);

    // 全内反射近似：折射射线落在玻璃自身暗面时样本近黑，
    // 此时按亮度回退到反射方向（避免球内出现死黑穿孔）
    let lum = dot(refracted, vec3<f32>(0.2126, 0.7152, 0.0722));
    let fallback = smoothstep(0.008, 0.045, lum);
    refracted = mix(reflection * 0.9, refracted, fallback);

    // BaseColor 作为玻璃透射 tint（弱染色，避免吞光）
    let tint = mix(vec3<f32>(1.0), gc.rgb, 0.35);
    let transmitted = refracted * tint;
    let color = mix(transmitted, reflection, clamp(fresnel * 0.7, 0.0, 0.85));
    return vec4<f32>(color, 1.0);
}
