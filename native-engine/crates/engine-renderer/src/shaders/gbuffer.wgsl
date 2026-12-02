// GBuffer Pass —— 只写材质数据，不算光照
// 布局对齐 UE5.6 DeferredShadingCommon.ush:843 的 EncodeGBuffer()
//   GBufferA.rgb = EncodeNormal(WorldNormal) = N*0.5+0.5, a = valid mask
//   GBufferB = (Metallic, Specular, Roughness, Emissive)
//   GBufferC.rgb = BaseColor, a = AO

struct Uniforms {
    view_proj: mat4x4<f32>,
    model: mat4x4<f32>,
    normal_matrix: mat4x4<f32>,
    camera_pos: vec4<f32>,
    light_dir: vec4<f32>,
    light_color: vec4<f32>,
    albedo: vec4<f32>,
    params: vec4<f32>,        // x=roughness, y=exposure, z=emissive, w=use_textures
    light_view_proj: mat4x4<f32>,
    fog_params: vec4<f32>,
    sun_params: vec4<f32>,
    // x=世界三平面投影开关(程序化几何用), y=每世界米的贴图重复数, zw=保留
    tex_params: vec4<f32>,
};

@group(0) @binding(0) var<uniform> u: Uniforms;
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

// 切线空间法线：屏幕导数 TBN（Mikkelsen 法）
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

struct GBufferOut {
    @location(0) gbuffer_a: vec4<f32>,  // normal.xyz + valid
    @location(1) gbuffer_b: vec4<f32>,  // metallic / specular / roughness / emissive
    @location(2) gbuffer_c: vec4<f32>,  // albedo.rgb + ao
};

// --- v5.6 语义材质预设：轻量 3D 值噪声 + fbm（与 lighting.wgsl 同源） ---
fn hash31(p: vec3<f32>) -> f32 {
    var q = fract(p * 0.3183099 + vec3<f32>(0.11, 0.27, 0.43));
    q = q + vec3<f32>(dot(q, q.yzx + vec3<f32>(19.19)));
    return fract((q.x + q.y) * q.z);
}
fn value_noise(p: vec3<f32>) -> f32 {
    let i = floor(p);
    let f = fract(p);
    let w = f * f * (vec3<f32>(3.0) - vec3<f32>(2.0) * f);
    let a = mix(mix(hash31(i), hash31(i + vec3<f32>(1.0, 0.0, 0.0)), w.x),
                mix(hash31(i + vec3<f32>(0.0, 1.0, 0.0)), hash31(i + vec3<f32>(1.0, 1.0, 0.0)), w.x), w.y);
    let b = mix(mix(hash31(i + vec3<f32>(0.0, 0.0, 1.0)), hash31(i + vec3<f32>(1.0, 0.0, 1.0)), w.x),
                mix(hash31(i + vec3<f32>(0.0, 1.0, 1.0)), hash31(i + vec3<f32>(1.0, 1.0, 1.0)), w.x), w.y);
    return mix(a, b, w.z);
}
fn mat_fbm(q: vec3<f32>) -> f32 {
    var s = 0.0;
    var a = 0.5;
    var p = q;
    for (var i = 0; i < 4; i++) {
        s += a * value_noise(p);
        p = p * 2.03;
        a *= 0.5;
    }
    return s;
}

/// 语义材质：返回调制后的 albedo。pat 4..7 = marble/brick/wood/terrazzo。
fn material_albedo(pat: u32, pos: vec3<f32>, nrm: vec3<f32>, scale: f32, base: vec3<f32>) -> vec3<f32> {
    let p = pos * scale;
    if (pat == 4u) {
        // 大理石：fbm 扭曲的斜向纹脉，白底灰纹
        let t = p.x * 0.7 + p.y * 0.3 + mat_fbm(p * 1.5) * 3.0;
        let vein = smoothstep(0.35, 0.65, abs(sin(t * 2.0)));
        return mix(vec3<f32>(0.82, 0.83, 0.86), vec3<f32>(0.28, 0.30, 0.35), vein);
    } else if (pat == 5u) {
        // 砖墙：错缝砖块 + 灰缝
        // 三平面投影：按法线权重混合 XY/YZ/XZ，地面和竖直墙面都有砖纹
        let an = abs(nrm);
        // 选主导平面：地面(Y)用 XZ，正面(Z)用 XY，侧面(X)用 YZ
        var uv = p.xz;
        if (an.z > an.y && an.z > an.x) { uv = p.xy; }
        else if (an.x > an.y && an.x > an.z) { uv = p.yz; }
        let row = floor(uv.y * 2.0);
        let stagger = select(0.0, 0.5, i32(row) % 2 == 0);
        let bx = fract(uv.x + stagger);
        let by = fract(uv.y * 2.0);
        let mortar = select(0.0, 1.0, bx < 0.06 || by < 0.08);
        let brick = vec3<f32>(0.62, 0.26, 0.18) * (0.85 + 0.3 * hash31(vec3<f32>(floor(p.x + stagger), row, 0.0)));
        return mix(brick, vec3<f32>(0.72, 0.70, 0.66), mortar);
    } else if (pat == 6u) {
        // 木纹：沿 X 的年轮 + 细噪声扰动
        let rings = sin((p.y * 0.6 + p.z * 0.3 + mat_fbm(p * 0.8) * 2.0) * 8.0);
        let g = 0.5 + 0.5 * rings;
        return mix(vec3<f32>(0.34, 0.19, 0.09), vec3<f32>(0.68, 0.44, 0.22), g);
    } else if (pat == 7u) {
        // 水磨石：浅灰底 + 多频碎石点
        let grain = hash31(floor(p * 6.0));
        let r = 0.35 + 0.5 * hash31(floor(p * 6.0) + vec3<f32>(7.0));
        let g = 0.45 + 0.45 * hash31(floor(p * 6.0) + vec3<f32>(3.0));
        let b = 0.55 + 0.4 * hash31(floor(p * 6.0) + vec3<f32>(11.0));
        let chips = select(vec3<f32>(0.86, 0.87, 0.85), vec3<f32>(r, g, b), grain > 0.82);
        return chips;
    }
    return base;
}

@fragment
fn fs_main(in: VertexOut) -> GBufferOut {
    let use_tex = u.params.w;
    var albedo = u.albedo.rgb;
    var metallic = u.albedo.a;
    var roughness = max(u.params.x, 0.045);
    var N = normalize(in.world_normal);

    if (use_tex > 0.5) {
        // 程序化几何（cube/cylinder/cone）用世界三平面投影：
        // 贴图按固定世界尺度重复，90 米塔面不会把 1K 贴图拉伸成纯色块。
        // glTF 模型有自己的 UV 展开，走传统 UV 采样。
        var tex_uv = in.uv;
        if (u.tex_params.x > 0.5) {
            let scale = u.tex_params.y;
            let wp = in.world_pos * scale;
            let an = abs(N);
            // 按法线权重混合三个投影平面，避免接缝处突变
            let w = an / max(an.x + an.y + an.z, 0.0001);
            tex_uv = wp.yz * w.x + wp.xz * w.y + wp.xy * w.z;
        }
        albedo = textureSample(base_color_tex, tex_sampler, tex_uv).rgb * u.albedo.rgb;
        let mr = textureSample(metal_rough_tex, tex_sampler, tex_uv);
        metallic = mr.b * u.albedo.a;
        roughness = max(mr.g * u.params.x, 0.045);
        let map_n = textureSample(normal_tex, tex_sampler, tex_uv).rgb;
        N = perturb_normal(N, in.world_pos, tex_uv, map_n);
    }

    // v5.5 程序化图案：不依赖外部贴图，按世界坐标生成棋盘/条纹/噪点。
    // 必须在纹理采样之后叠加，否则会被贴图覆盖。tex_params.zw = (类型, 密度)。
    let pat = u32(u.tex_params.z + 0.5);
    let pat_scale = max(u.tex_params.w, 0.01);
    if (pat >= 4u) {
        // v5.6 语义材质：一个名字出完整颜色，不用 AI 猜参数
        albedo = material_albedo(pat, in.world_pos, N, pat_scale, albedo);
    } else if (pat > 0u) {
        let q = floor(in.world_pos * pat_scale);
        var shade = 1.0;
        if (pat == 1u) {
            let c = i32(q.x + q.y + q.z) % 2;
            shade = select(0.45, 1.0, c == 0);
        } else if (pat == 2u) {
            let c = i32(q.x) % 2;
            shade = select(0.5, 1.0, c == 0);
        } else if (pat == 3u) {
            let h = fract(sin(dot(q, vec3<f32>(12.9898, 78.233, 45.164))) * 43758.5453);
            shade = 0.6 + 0.4 * h;
        }
        albedo = albedo * shade;
    }

    var out: GBufferOut;
    out.gbuffer_a = vec4<f32>(N * 0.5 + 0.5, 1.0);  // EncodeNormal, a=valid
    out.gbuffer_b = vec4<f32>(metallic, 0.5, roughness, u.params.z); // specular=0.5
    // a 通道复用：GBufferC.a 不参与光照（AO 走独立 SSAO 纹理），
    // 这里透传 per-entity 的 glass mask 给后续 Glass pass 做屏幕空间折射
    out.gbuffer_c = vec4<f32>(albedo, u.params.y);
    return out;
}
