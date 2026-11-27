// PBR 着色器 —— 从 Filament surface_brdf.fs 源码提炼的 Cook-Torrance BRDF
// 从零用 WGSL 重写，公式与源码一致。

const PI: f32 = 3.14159265359;

struct Uniforms {
    view_proj: mat4x4<f32>,
    model: mat4x4<f32>,
    normal_matrix: mat4x4<f32>,
    camera_pos: vec4<f32>,
    light_dir: vec4<f32>,     // xyz = 方向，w = 强度
    light_color: vec4<f32>,
    albedo: vec4<f32>,        // rgb = 基色，a = 金属度
    params: vec4<f32>,        // x = roughness, y = exposure
};

@group(0) @binding(0) var<uniform> u: Uniforms;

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

// D_GGX: Walter et al. 2007
// 源码用 Lagrange 恒等式避免高光处精度问题，WGSL f32 足够，直接算
fn D_GGX(roughness: f32, NoH: f32) -> f32 {
    let a = NoH * roughness;
    let oneMinusNoHSq = max(1.0 - NoH * NoH, 1e-6);
    let k = roughness / (oneMinusNoHSq + a * a);
    return k * k * (1.0 / PI);
}

// V_SmithGGXCorrelated: Heitz 2014
fn V_SmithGGXCorrelated(roughness: f32, NoV: f32, NoL: f32) -> f32 {
    let a2 = roughness * roughness;
    let lambdaV = NoL * sqrt((NoV - a2 * NoV) * NoV + a2);
    let lambdaL = NoV * sqrt((NoL - a2 * NoL) * NoL + a2);
    return 0.5 / max(lambdaV + lambdaL, 1e-5);
}

// F_Schlick: Schlick 1994
fn F_Schlick(f0: vec3<f32>, VoH: f32) -> vec3<f32> {
    let f = pow(1.0 - VoH, 5.0);
    return f + f0 * (1.0 - f);
}

// Fd_Lambert: 漫反射
fn Fd_Lambert() -> f32 {
    return 1.0 / PI;
}

// ============ ACES Tone Mapping（Filament ToneMapper.cpp 源码提炼）============
// 简化版：完整版有 Rec2020/AP1 色域变换 + glow + 红修正，
// 这里保留核心 RRT+ODT 拟合曲线（源码里 a=2.785085 等常量）
fn aces_fitted(color: vec3<f32>) -> vec3<f32> {
    let a = 2.785085;
    let b = 0.107772;
    let c = 2.936045;
    let d = 0.887122;
    let e = 0.806889;
    let num = color * (a * color + vec3<f32>(b));
    let den = color * (c * color + vec3<f32>(d)) + vec3<f32>(e);
    return clamp(num / den, vec3<f32>(0.0), vec3<f32>(1.0));
}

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

    // Cook-Torrance 镜面项
    let D = D_GGX(roughness, NoH);
    let Vis = V_SmithGGXCorrelated(roughness, NoV, NoL);
    let F = F_Schlick(f0, VoH);
    let specular = D * Vis * F;

    // 漫反射项（金属无漫反射）
    let kd = (1.0 - metallic) * Fd_Lambert();
    let diffuse = kd * u.albedo.rgb;

    // 直接光照
    let radiance = u.light_color.rgb * u.light_color.a;
    var color = (diffuse + specular) * radiance * NoL;

    // 环境项（简化 IBL：半球环境光）
    let sky_color = vec3<f32>(0.45, 0.58, 0.72);
    let ground_color = vec3<f32>(0.18, 0.15, 0.12);
    let hemi = mix(ground_color, sky_color, N.y * 0.5 + 0.5);
    color += u.albedo.rgb * hemi * 0.6 * (1.0 - metallic);
    // 金属的环境反射（简化：用半球色近似 IBL）
    let reflect_dir = reflect(-V, N);
    let env_spec = mix(ground_color, sky_color, reflect_dir.y * 0.5 + 0.5);
    color += f0 * env_spec * metallic * 0.5;

    // Tone mapping（源码提炼的 ACES 拟合）
    color = aces_fitted(color * u.params.y);

    // Gamma 校正（linear -> sRGB 近似）
    color = pow(color, vec3<f32>(1.0 / 2.2));

    return vec4<f32>(color, 1.0);
}
