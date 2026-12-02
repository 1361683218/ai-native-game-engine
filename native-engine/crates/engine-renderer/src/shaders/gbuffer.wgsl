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
    if (pat > 0u) {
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
