// PBR 着色器 —— Cook-Torrance BRDF（提炼自 Filament surface_brdf.fs）
// 多 pass：PCF 阴影 + 高度雾 + 程序化天空 + glTF PBR 纹理采样。

const PI: f32 = 3.14159265359;

struct Uniforms {
    view_proj: mat4x4<f32>,
    model: mat4x4<f32>,
    normal_matrix: mat4x4<f32>,
    camera_pos: vec4<f32>,
    light_dir: vec4<f32>,
    light_color: vec4<f32>,
    albedo: vec4<f32>,        // rgb = 基色（无纹理时）, a = 金属度
    params: vec4<f32>,        // x=roughness, y=exposure, z=emissive, w=use_textures
    light_view_proj: mat4x4<f32>,
    fog_params: vec4<f32>,
    sun_params: vec4<f32>,
};

@group(0) @binding(0) var<uniform> u: Uniforms;
@group(0) @binding(1) var shadow_map: texture_depth_2d;
@group(0) @binding(2) var shadow_sampler: sampler_comparison;
@group(0) @binding(3) var base_color_tex: texture_2d<f32>;
@group(0) @binding(4) var metal_rough_tex: texture_2d<f32>;
@group(0) @binding(5) var normal_tex: texture_2d<f32>;
@group(0) @binding(6) var tex_sampler: sampler;

struct VertexIn {
    @location(0) position: vec3<f32>,
    @location(1) normal: vec3<f32>,
    @location(2) uv: vec2<f32>,
};
struct VertexOut {
    @builtin(position) clip: vec4<f32>,
    @location(0) world_pos: vec3<f32>,
    @location(1) world_normal: vec3<f32>,
    @location(2) uv: vec2<f32>,
};

@vertex
fn vs_main(in: VertexIn) -> VertexOut {
    var out: VertexOut;
    let world = u.model * vec4<f32>(in.position, 1.0);
    out.world_pos = world.xyz;
    out.world_normal = normalize((u.normal_matrix * vec4<f32>(in.normal, 0.0)).xyz);
    out.uv = in.uv;
    out.clip = u.view_proj * world;
    return out;
}

// ============ BRDF（Filament surface_brdf.fs）============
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

// ============ 阴影 PCF 3x3 ============
fn shadow_visibility(world_pos: vec3<f32>, NoL: f32) -> f32 {
    let light_clip = u.light_view_proj * vec4<f32>(world_pos, 1.0);
    let ndc = light_clip.xyz / light_clip.w;
    let uv = vec2<f32>(ndc.x * 0.5 + 0.5, 1.0 - (ndc.y * 0.5 + 0.5));
    if (uv.x < 0.0 || uv.x > 1.0 || uv.y < 0.0 || uv.y > 1.0 || ndc.z > 1.0) {
        return 1.0;
    }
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

fn sky_color(dir: vec3<f32>) -> vec3<f32> {
    let h = clamp(dir.y * 0.5 + 0.5, 0.0, 1.0);
    let horizon = vec3<f32>(0.72, 0.80, 0.86);
    let zenith = vec3<f32>(0.16, 0.34, 0.60);
    var col = mix(horizon, zenith, pow(h, 0.7));
    let sunDot = max(dot(normalize(dir), normalize(u.sun_params.xyz)), 0.0);
    let disc = pow(sunDot, 2048.0) * u.sun_params.w;
    let glow = pow(sunDot, 24.0) * 0.25;
    col += vec3<f32>(1.0, 0.86, 0.66) * (disc + glow);
    return col;
}

// 切线空间法线：用屏幕导数构造 TBN（Mikkelsen 法，无需 mesh tangent 属性）
fn perturb_normal(N: vec3<f32>, world_pos: vec3<f32>, uv: vec2<f32>, map_n: vec3<f32>) -> vec3<f32> {
    let dp1 = dpdx(world_pos);
    let dp2 = dpdy(world_pos);
    let dp1uv = vec2<f32>(dpdx(uv.x), dpdx(uv.y));
    let dp2uv = vec2<f32>(dpdy(uv.x), dpdy(uv.y));
    let det = dp1uv.x * dp2uv.y - dp2uv.x * dp1uv.y;
    if (abs(det) < 1e-8) { return N; }
    let invdet = 1.0 / det;
    let T = normalize((dp2uv.y * dp1 - dp1uv.y * dp2) * invdet);
    let B = normalize((-dp2uv.x * dp1 + dp1uv.x * dp2) * invdet);
    let mapped = map_n * 2.0 - vec3<f32>(1.0);
    return normalize(T * mapped.x + B * mapped.y + N * mapped.z);
}

@fragment
fn fs_main(in: VertexOut) -> @location(0) vec4<f32> {
    let use_tex = u.params.w;
    var albedo = u.albedo.rgb;
    var metallic = u.albedo.a;
    var roughness = max(u.params.x, 0.045);
    var N = normalize(in.world_normal);
    let V = normalize(u.camera_pos.xyz - in.world_pos);

    if (use_tex > 0.5) {
        albedo = textureSample(base_color_tex, tex_sampler, in.uv).rgb * u.albedo.rgb;
        let mr = textureSample(metal_rough_tex, tex_sampler, in.uv);
        metallic = mr.b * u.albedo.a;
        roughness = max(mr.g * u.params.x, 0.045);
        let map_n = textureSample(normal_tex, tex_sampler, in.uv).rgb;
        N = perturb_normal(N, in.world_pos, in.uv, map_n);
    }

    let L = normalize(u.light_dir.xyz);
    let H = normalize(V + L);
    let NoV = max(dot(N, V), 1e-4);
    let NoL = max(dot(N, L), 0.0);
    let NoH = max(dot(N, H), 0.0);
    let VoH = max(dot(V, H), 0.0);

    let f0 = mix(vec3<f32>(0.04), albedo, metallic);
    let specular = D_GGX(roughness, NoH) * V_SmithGGXCorrelated(roughness, NoV, NoL) * F_Schlick(f0, VoH);
    let diffuse = (1.0 - metallic) * (1.0 / PI) * albedo;

    let visibility = shadow_visibility(in.world_pos, NoL);
    let radiance = u.light_color.rgb * u.light_color.a;
    var color = (diffuse + specular) * radiance * NoL * visibility;

    let sky_col = vec3<f32>(0.45, 0.58, 0.72);
    let ground_col = vec3<f32>(0.18, 0.15, 0.12);
    let hemi = mix(ground_col, sky_col, N.y * 0.5 + 0.5);
    color += albedo * hemi * 0.6 * (1.0 - metallic);
    let reflect_dir = reflect(-V, N);
    color += f0 * sky_color(reflect_dir) * metallic * 0.8;

    color *= mix(0.7, 1.0, visibility);
    color += albedo * u.params.z;

    let dist = length(u.camera_pos.xyz - in.world_pos);
    let height_factor = clamp(1.0 - in.world_pos.y * 0.08, 0.2, 1.0);
    let fog_amount = 1.0 - exp(-dist * u.fog_params.w * height_factor);
    color = mix(color, u.fog_params.rgb, clamp(fog_amount, 0.0, 1.0));

    return vec4<f32>(color, 1.0); // 线性 HDR
}
