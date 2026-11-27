// PBR 着色器 —— Cook-Torrance BRDF（提炼自 Filament surface_brdf.fs）
// 多 pass 版：从 shadow map 采样阴影 + 大气雾 + 程序化天空背景。
// 按 UE DeferredShadingRenderer.cpp 的 pass 顺序：阴影 → BasePass → 天空/雾。

const PI: f32 = 3.14159265359;

struct Uniforms {
    view_proj: mat4x4<f32>,
    model: mat4x4<f32>,
    normal_matrix: mat4x4<f32>,
    camera_pos: vec4<f32>,
    light_dir: vec4<f32>,     // xyz = 指向光源方向, w = 强度
    light_color: vec4<f32>,
    albedo: vec4<f32>,        // rgb = 基色, a = 金属度
    params: vec4<f32>,        // x = roughness, y = exposure, z = emissive 强度
    light_view_proj: mat4x4<f32>, // 光源视角 VP（shadow 采样用）
    fog_params: vec4<f32>,    // xyz = 雾色, w = 密度
    sun_params: vec4<f32>,    // xyz = 太阳盘方向(=light_dir), w = 太阳盘强度
};

@group(0) @binding(0) var<uniform> u: Uniforms;
@group(0) @binding(1) var shadow_map: texture_depth_2d;
@group(0) @binding(2) var shadow_sampler: sampler_comparison;

struct VertexIn {
    @location(0) position: vec3<f32>,
    @location(1) normal: vec3<f32>,
};

struct VertexOut {
    @builtin(position) clip: vec4<f32>,
    @location(0) world_pos: vec3<f32>,
    @location(1) world_normal: vec3<f32>,
};

@vertex
fn vs_main(in: VertexIn) -> VertexOut {
    var out: VertexOut;
    let world = u.model * vec4<f32>(in.position, 1.0);
    out.world_pos = world.xyz;
    out.world_normal = normalize((u.normal_matrix * vec4<f32>(in.normal, 0.0)).xyz);
    out.clip = u.view_proj * world;
    return out;
}

// ============ BRDF（Filament surface_brdf.fs 源码公式）============

fn D_GGX(roughness: f32, NoH: f32) -> f32 {
    let a = NoH * roughness;
    let oneMinusNoHSq = max(1.0 - NoH * NoH, 1e-6);
    let k = roughness / (oneMinusNoHSq + a * a);
    return k * k * (1.0 / PI);
}

fn V_SmithGGXCorrelated(roughness: f32, NoV: f32, NoL: f32) -> f32 {
    let a2 = roughness * roughness;
    let lambdaV = NoL * sqrt((NoV - a2 * NoV) * NoV + a2);
    let lambdaL = NoV * sqrt((NoL - a2 * NoL) * NoL + a2);
    return 0.5 / max(lambdaV + lambdaL, 1e-5);
}

fn F_Schlick(f0: vec3<f32>, VoH: f32) -> vec3<f32> {
    let f = pow(1.0 - VoH, 5.0);
    return f + f0 * (1.0 - f);
}

fn Fd_Lambert() -> f32 {
    return 1.0 / PI;
}

// ============ 阴影 PCF 3x3 ============
// 世界坐标 → 光源裁剪空间 → NDC → UV，比较深度。
fn shadow_visibility(world_pos: vec3<f32>, NoL: f32) -> f32 {
    let light_clip = u.light_view_proj * vec4<f32>(world_pos, 1.0);
    let ndc = light_clip.xyz / light_clip.w;
    // NDC [-1,1] → UV [0,1]，Y 翻转（纹理坐标原点左上）
    let uv = vec2<f32>(ndc.x * 0.5 + 0.5, 1.0 - (ndc.y * 0.5 + 0.5));
    // 超出光源视锥 → 不遮挡
    if (uv.x < 0.0 || uv.x > 1.0 || uv.y < 0.0 || uv.y > 1.0 || ndc.z > 1.0) {
        return 1.0;
    }
    // 斜率偏移 bias 消除 shadow acne
    let bias = max(0.0015 * (1.0 - NoL), 0.0004);
    let texel = 1.0 / 2048.0;
    var vis = 0.0;
    for (var dy = -1; dy <= 1; dy++) {
        for (var dx = -1; dx <= 1; dx++) {
            let offset = vec2<f32>(f32(dx), f32(dy)) * texel;
            vis += textureSampleCompare(shadow_map, shadow_sampler, uv + offset, ndc.z - bias);
        }
    }
    return vis / 9.0;
}

// ============ 程序化天空（UE SkyAtmosphere 简化：天顶→地平线渐变 + 太阳盘）============
fn sky_color(dir: vec3<f32>) -> vec3<f32> {
    let h = clamp(dir.y * 0.5 + 0.5, 0.0, 1.0);
    // 地平线暖色 → 天顶冷蓝
    let horizon = vec3<f32>(0.72, 0.80, 0.86);
    let zenith = vec3<f32>(0.16, 0.34, 0.60);
    var col = mix(horizon, zenith, pow(h, 0.7));
    // 太阳盘 + 光晕（Mie 近似）
    let sunDot = max(dot(normalize(dir), normalize(u.sun_params.xyz)), 0.0);
    let disc = pow(sunDot, 2048.0) * u.sun_params.w;
    let glow = pow(sunDot, 24.0) * 0.25;
    col += vec3<f32>(1.0, 0.86, 0.66) * (disc + glow);
    return col;
}

// Tone mapping 已移到后处理链（对齐 UE PostProcessing.cpp 的 EPass::Tonemap）。
// 主 pass 输出线性 HDR 到 Rgba16Float target。

@fragment
fn fs_main(in: VertexOut) -> @location(0) vec4<f32> {
    let N = normalize(in.world_normal);
    let V = normalize(u.camera_pos.xyz - in.world_pos);
    let L = normalize(u.light_dir.xyz);
    let H = normalize(V + L);

    let NoV = max(dot(N, V), 1e-4);
    let NoL = max(dot(N, L), 0.0);
    let NoH = max(dot(N, H), 0.0);
    let VoH = max(dot(V, H), 0.0);

    let roughness = max(u.params.x, 0.045);
    let metallic = u.albedo.a;
    let f0 = mix(vec3<f32>(0.04), u.albedo.rgb, metallic);

    let D = D_GGX(roughness, NoH);
    let Vis = V_SmithGGXCorrelated(roughness, NoV, NoL);
    let F = F_Schlick(f0, VoH);
    let specular = D * Vis * F;

    let kd = (1.0 - metallic) * Fd_Lambert();
    let diffuse = kd * u.albedo.rgb;

    // 阴影（PCF 采样）
    let visibility = shadow_visibility(in.world_pos, NoL);
    let radiance = u.light_color.rgb * u.light_color.a;
    var color = (diffuse + specular) * radiance * NoL * visibility;

    // 环境项（半球环境光，提炼自 Filament 的 irradiance 近似）
    let sky_col = vec3<f32>(0.45, 0.58, 0.72);
    let ground_col = vec3<f32>(0.18, 0.15, 0.12);
    let hemi = mix(ground_col, sky_col, N.y * 0.5 + 0.5);
    color += u.albedo.rgb * hemi * 0.6 * (1.0 - metallic);
    let reflect_dir = reflect(-V, N);
    let env_spec = sky_color(reflect_dir); // 金属反射用程序化天空（比纯半球色更真实）
    color += f0 * env_spec * metallic * 0.8;

    // 环境遮蔽（简化：阴影处环境光减弱，避免阴影里物体发亮）
    let ao = mix(0.7, 1.0, visibility);
    color *= ao;

    // 自发光（发射体，触发 bloom 阈值）
    let emissive = u.albedo.rgb * u.params.z;
    color += emissive;

    // 大气雾（UE ExponentialHeightFog 简化：基于距离 + 高度的指数雾）
    let dist = length(u.camera_pos.xyz - in.world_pos);
    let density = u.fog_params.w;
    let height_factor = clamp(1.0 - in.world_pos.y * 0.08, 0.2, 1.0);
    let fog_amount = 1.0 - exp(-dist * density * height_factor);
    color = mix(color, u.fog_params.rgb, clamp(fog_amount, 0.0, 1.0));

    // 输出线性 HDR（exposure 应用留到后处理）
    return vec4<f32>(color, 1.0);
}
