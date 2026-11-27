// SSR Pass —— 屏幕空间反射（提炼自 UE5.6 MobileSSR.ush / SSRT/SSRTRayCast.ush）
// 输入：场景 HDR 色 + GBufferA 法线 + GBufferB 材质(M/S/R) + 深度
// 输出：scene + reflection 的合成 HDR（放在 Lighting 后、TAA 前，反射参与时序平滑）

struct SSRUniforms {
    inv_view_proj: mat4x4<f32>,   // 从深度重建世界坐标（稳定矩阵）
    view_proj: mat4x4<f32>,       // 世界坐标 → 屏幕（射线步进投影）
    camera_pos: vec4<f32>,        // xyz = 相机世界位置, w = 最大反射距离
    params: vec4<f32>,            // x=intensity, y=max_roughness, z=step_len, w=thickness
    texel: vec4<f32>,             // xy = 1/width,1/height
};

@group(0) @binding(0) var<uniform> u: SSRUniforms;
@group(0) @binding(1) var scene_color: texture_2d<f32>;
@group(0) @binding(2) var gbuffer_normal: texture_2d<f32>;
@group(0) @binding(3) var gbuffer_material: texture_2d<f32>;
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

// 交错梯度噪声（UE InterleavedGradientNoise，抖动射线起点掩蔽 banding）
fn ign(pixel: vec2<f32>) -> f32 {
    return fract(52.9829189 * fract(dot(pixel, vec2<f32>(0.06711056, 0.00583715))));
}

@fragment
fn fs_ssr(in: FullscreenOut) -> @location(0) vec4<f32> {
    let pixel = vec2<i32>(in.pos.xy);
    let scene = textureLoad(scene_color, pixel, 0).rgb;

    let depth = textureLoad(scene_depth, pixel, 0);
    let ga = textureLoad(gbuffer_normal, pixel, 0);
    // 天空 / 无几何 / 自动曝光未就绪 → 无反射
    if (depth >= 1.0 || ga.a < 0.5 || u.params.x <= 0.0) {
        return vec4<f32>(scene, 1.0);
    }

    let gb = textureLoad(gbuffer_material, pixel, 0);
    let metallic = gb.r;
    let roughness = gb.b;
    // 粗糙度超阈值直接退回（UE MobileSSR:32）
    if (roughness > u.params.y) { return vec4<f32>(scene, 1.0); }

    let N = normalize(ga.xyz * 2.0 - 1.0);
    let world_pos = world_from_depth(in.uv, depth);
    // V = 从物体指向相机（与 lighting.wgsl 一致）；reflect(I, N) 的 I 是入射方向 = -V
    let V = normalize(u.camera_pos.xyz - world_pos);
    let R = reflect(-V, N);
    if (dot(R, -V) <= 0.0) { return vec4<f32>(scene, 1.0); }

    // 屏幕空间射线步进（UE CastScreenSpaceRay :255）：几何级数步长 + 抖动起点
    let dims = vec2<f32>(textureDimensions(scene_color));
    var reflection = vec3<f32>(0.0);
    var hit = false;
    var t = u.params.z * (0.5 + ign(in.pos.xy));
    let max_steps = 24;

    for (var i = 0; i < max_steps; i++) {
        let sample_pos = world_pos + R * t;
        let s = screen_from_world(sample_pos);
        if (s.x < 0.0 || s.x > 1.0 || s.y < 0.0 || s.y > 1.0) { break; }
        if (s.z < 0.0 || s.z > 1.0) { break; }

        let sp = vec2<i32>(s.xy * dims);
        let scene_depth_here = textureLoad(scene_depth, sp, 0);
        if (scene_depth_here < 1.0) {
            // 用世界空间距离比较（NDC depth 非线性，直接比较不合理）
            // 射线点 vs 该屏幕点的场景几何：场景在射线前方 → ray behind → 命中
            let hit_world = world_from_depth(s.xy, scene_depth_here);
            let to_scene = hit_world - world_pos;
            let ray_travel = dot(to_scene, R);   // 场景点沿射线方向的距离
            if (ray_travel > 0.0 && ray_travel < t) {
                // 场景点在射线当前位置之前：射线穿过了几何体 → 命中
                let perpendicular = length(to_scene - R * ray_travel);
                let tolerance = u.params.w * (1.0 + t * 0.08);
                if (perpendicular < tolerance) {
                    // 3x3 邻域平均：抑制单射线噪点（UE 用 HZB + 时域降噪，这里简化为空间平均）
                    reflection = vec3<f32>(0.0);
                    for (var dy = -1; dy <= 1; dy++) {
                        for (var dx = -1; dx <= 1; dx++) {
                            let np = clamp(sp + vec2<i32>(dx, dy), vec2<i32>(0),
                                           vec2<i32>(textureDimensions(scene_color)) - vec2<i32>(1));
                            reflection += textureLoad(scene_color, np, 0).rgb;
                        }
                    }
                    reflection /= 9.0;
                    hit = true;
                    break;
                }
            }
        }
        t *= 1.35;
        if (t > u.camera_pos.w) { break; }
    }

    if (hit) {
        // Vignette 边缘淡出（UE ReprojectHit :683）
        let edge = min(min(in.uv.x, 1.0 - in.uv.x), min(in.uv.y, 1.0 - in.uv.y));
        let vignette = smoothstep(0.0, 0.15, edge);
        // Fresnel Schlick（F0=0.04）
        let NoV = max(dot(N, -V), 0.0);
        let fresnel = 0.04 + 0.96 * pow(1.0 - NoV, 5.0);
        // 粗糙度淡出（UE RoughnessFade: saturate(2 - 2/maxRough * rough)）
        let rough_fade = clamp(2.0 - (2.0 / max(u.params.y, 0.01)) * roughness, 0.0, 1.0);
        // 金属全反射，非金属弱反射
        let reflectivity = mix(0.3, 1.0, metallic);
        let contribution = u.params.x * vignette * fresnel * rough_fade * reflectivity;
        return vec4<f32>(scene + reflection * contribution, 1.0);
    }
    return vec4<f32>(scene, 1.0);
}
