// Volumetric Fog Pass —— 体积雾 + 体积光（提炼自 UE5.6 HeightFogCommon.ush / VolumetricFog.usf）
// 屏幕空间 ray marching：相机 → 像素世界坐标，每步采样高度衰减密度 + 阳光散射(shadow + HG 相位)
// 放在 SSR 之后、TAA 之前，让雾的步进噪点被时序平滑

struct FogUniforms {
    inv_view_proj: mat4x4<f32>,   // 深度重建世界坐标
    light_view_proj: mat4x4<f32>, // 世界坐标 → 光源投影空间（采样阴影图）
    camera_pos: vec4<f32>,        // xyz=相机位置, w=fog_start（起雾距离）
    fog_color: vec4<f32>,         // rgb=雾色, a=density
    params: vec4<f32>,            // x=height_falloff, y=scatter_g, z=inscatter_intensity, w=max_distance
    sun: vec4<f32>,               // xyz=太阳方向, w=sun_intensity
    texel: vec4<f32>,             // xy=1/wh, z=步数, w=shadow_bias
};

@group(0) @binding(0) var<uniform> u: FogUniforms;
@group(0) @binding(1) var scene_color: texture_2d<f32>;
@group(0) @binding(2) var scene_depth: texture_depth_2d;
@group(0) @binding(3) var shadow_map: texture_depth_2d;
@group(0) @binding(4) var shadow_sampler: sampler_comparison;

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

// Henyey-Greenstein 相位函数（UE ParticipatingMediaCommon.ush:91，精确版非 Schlick）
fn hg_phase(g: f32, cos_theta: f32) -> f32 {
    let numer = 1.0 - g * g;
    let denom = 1.0 + g * g + 2.0 * g * cos_theta;
    return numer / (12.5663706 * denom * sqrt(max(denom, 1e-4))); // 4π
}

// 阴影图采样（与 lighting.wgsl 的 PCF 一致思路，简化 3x3）
fn shadow_visibility(world_pos: vec3<f32>, n_dot_l: f32) -> f32 {
    let clip = u.light_view_proj * vec4<f32>(world_pos, 1.0);
    let proj = clip.xyz / clip.w;
    let uv = vec2<f32>(proj.x * 0.5 + 0.5, 1.0 - (proj.y * 0.5 + 0.5));
    if (uv.x < 0.0 || uv.x > 1.0 || uv.y < 0.0 || uv.y > 1.0 || proj.z > 1.0) { return 1.0; }
    let bias = max(u.texel.w * (1.0 - n_dot_l), u.texel.w * 0.1);
    let texel_size = 1.0 / 2048.0;
    var vis = 0.0;
    for (var dy = -1; dy <= 1; dy++) {
        for (var dx = -1; dx <= 1; dx++) {
            let o = vec2<f32>(f32(dx), f32(dy)) * texel_size;
            vis += textureSampleCompare(shadow_map, shadow_sampler, uv + o, proj.z - bias);
        }
    }
    return vis / 9.0;
}

@fragment
fn fs_volumetric_fog(in: FullscreenOut) -> @location(0) vec4<f32> {
    let pixel = vec2<i32>(in.pos.xy);
    let scene = textureLoad(scene_color, pixel, 0).rgb;
    let depth = textureLoad(scene_depth, pixel, 0);
    if (u.fog_color.a <= 0.0) { return vec4<f32>(scene, 1.0); }

    // 天空像素不参与雾积分（保持 sky_color 原色）；地平线衔接由场景侧
    // 让 fog.color == sky_horizon 实现，避免 inscatter 把天空整体洗灰。
    if (depth >= 1.0) { return vec4<f32>(scene, 1.0); }

    let world_pos = world_from_depth(in.uv, depth);
    let ray = world_pos - u.camera_pos.xyz;
    let dist = length(ray);
    let ray_dir = ray / max(dist, 1e-4);
    // StartDistance：起点距离内的雾不计（UE HeightFogCommon.ush:267）
    let start = u.camera_pos.w;
    if (dist <= start) { return vec4<f32>(scene, 1.0); }

    // Ray marching：步数由 uniform 传（默认 16），步长随距离均匀
    let steps = u32(u.texel.z);
    let march_dist = min(dist - start, u.params.w);
    let step_len = march_dist / f32(steps);
    let sun_dir = normalize(u.sun.xyz);
    let cos_theta = dot(ray_dir, sun_dir);
    // HG 前向散射：g>0 时朝向太阳方向散射强（体积光光晕）
    let phase = hg_phase(u.params.y, cos_theta);

    var transmittance = 1.0;
    var inscatter = vec3<f32>(0.0);
    // 抖动起点（UE 的 interleaved gradient noise），掩蔽步进 banding
    let jitter = fract(52.9829189 * fract(dot(in.pos.xy, vec2<f32>(0.06711056, 0.00583715))));
    var t = start + step_len * jitter;

    for (var i = 0u; i < steps; i++) {
        let sample_pos = u.camera_pos.xyz + ray_dir * t;
        // 高度衰减密度：density(h) = density0 × 2^(-falloff × (h - fog_height))
        // 本引擎 fog_height=0（地面），falloff 越大雾越贴地
        let height = sample_pos.y;
        let height_factor = exp(-max(height, 0.0) * u.params.x);
        let sigma = u.fog_color.a * height_factor; // 消光系数

        // 方向光 inscattering：阳光 × shadow × HG 相位（UE :305）
        let shadow = shadow_visibility(sample_pos, max(dot(vec3<f32>(0.0, 1.0, 0.0), sun_dir), 0.0));
        let solar = u.sun.w * shadow * phase * u.params.z;
        let sample_light = u.fog_color.rgb + vec3<f32>(1.0, 0.93, 0.84) * solar;

        // 步进积分（Beer-Lambert）
        let step_transmit = exp(-sigma * step_len);
        // 散射贡献 ≈ (1 - step_transmit) × 光色（解析近似，避免积分误差）
        inscatter += transmittance * (1.0 - step_transmit) * sample_light;
        transmittance *= step_transmit;
        t += step_len;
    }

    // final = scene × transmittance + inscatter
    let fogged = scene * transmittance + inscatter;
    return vec4<f32>(fogged, 1.0);
}
