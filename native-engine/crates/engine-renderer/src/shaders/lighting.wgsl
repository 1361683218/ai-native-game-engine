// Lighting Pass —— 全屏延迟光照
// 对齐 UE5.6 DeferredLightingCommon.ush 的 GetDynamicLighting()：
//   从 GBuffer 重建 (N, albedo, M/S/R) + 从深度重建世界坐标 → BRDF → 光照
// 架构收益：光照与物体数解耦，加光源不需要重画几何体。

const PI: f32 = 3.14159265359;

struct LightUniforms {
    inv_view_proj: mat4x4<f32>,
    light_view_proj: mat4x4<f32>,
    camera_pos: vec4<f32>,
    light_dir: vec4<f32>,
    light_color: vec4<f32>,       // rgb=color, a=intensity
    fog_params: vec4<f32>,        // rgb=fog color, a=density
    sun_params: vec4<f32>,        // xyz=sun dir, w=disc intensity
    post_params: vec4<f32>,       // x=exposure, y=ambient, z=reflect, w=point_light_count
    sky_horizon: vec4<f32>,      // rgb=地平线天空色
    sky_zenith: vec4<f32>,       // rgb=天顶天空色
    ambient_sky: vec4<f32>,      // rgb=上方环境光
    ambient_ground: vec4<f32>,   // rgb=下方环境光
    env_params: vec4<f32>,       // x=HDRI 强度, y=是否启用(0/1)
    sky_params: vec4<f32>,       // x=程序化启用, y=time_of_day, z=云量, w=云速
    sky_params2: vec4<f32>,      // x=星光, y=太阳高度sin, z=time, w=day_factor（CPU 求解）
    sky_sun: vec4<f32>,          // xyz=指向太阳, w=sunset（与方向光分离：夜晚光来自月亮）
    view_proj: mat4x4<f32>,      // Contact Shadows：世界点投回屏幕
    contact_params: vec4<f32>,   // x=ray length, y=strength, z=steps, w=enabled
    soft_shadow_params: vec4<f32>, // x=PCSS开关, y=最大半影半径(texel), z=blocker搜索半径(texel), w=保留
    csm_params: vec4<f32>, // x=CSM开关, y=近景级联切换距离, z=层数, w=保留
    csm_vp_near: mat4x4<f32>,
};

@group(0) @binding(0) var<uniform> u: LightUniforms;
@group(0) @binding(1) var gbuffer_a: texture_2d<f32>;
@group(0) @binding(2) var gbuffer_b: texture_2d<f32>;
@group(0) @binding(3) var gbuffer_c: texture_2d<f32>;
@group(0) @binding(4) var scene_depth: texture_depth_2d;
@group(0) @binding(5) var shadow_map: texture_depth_2d;
@group(0) @binding(6) var shadow_sampler: sampler_comparison;
@group(0) @binding(7) var linear_sampler: sampler;
@group(0) @binding(8) var ao_texture: texture_2d<f32>;
@group(0) @binding(9) var env_texture: texture_2d<f32>; // equirectangular HDRI（LDR tonemapped）
// Clustered Lighting：光源 storage buffer（解除 4 上限）+ 3D 簇索引纹理
@group(0) @binding(10) var<storage, read> lights: array<vec4<f32>>; // 每光源 2 个 vec4: pos+radius, color+intensity
@group(0) @binding(11) var cluster_table: texture_3d<u32>; // x=cluster_x*32+slot, y=cluster_y, z=cluster_z
@group(0) @binding(12) var csm_shadow_array: texture_depth_2d_array;
// v4.0 硬件 RT 阴影：ray query 输出的逐像素 visibility（R8Unorm）。
// u.csm_params.w 作为开关（0=关闭，走传统 shadow map；1=用 RT visibility）。
@group(0) @binding(13) var rt_shadow_tex: texture_2d<f32>;

// v4.5 贴花：世界空间 box 投影，在 albedo 上叠加（UE DecalRendering 缩小版）。
// 每项 64 bytes：center.xyz / half.xyz / normal.xyz / (color.rgb, intensity+fade 打包在 center.w/half.w)
struct Decal {
    center: vec4<f32>,  // xyz=中心, w=intensity
    half: vec4<f32>,    // xyz=半尺寸, w=fade
    normal: vec4<f32>,  // xyz=投影主轴, w=保留
    color: vec4<f32>,   // rgb=颜色, w=保留
};
@group(0) @binding(14) var<storage, read> decals: array<Decal>;
@group(0) @binding(15) var<uniform> decal_count: vec4<u32>; // x=数量, yzw=保留

const CLUSTER_X: u32 = 16u;
const CLUSTER_Y: u32 = 9u;
const CLUSTER_Z: u32 = 16u;
const MAX_PER_CLUSTER: u32 = 32u;

// Contact Shadows：屏幕空间 ray march（对标 UE ScreenSpaceShadows.usf 的随机抖动版）

// 方向 → equirectangular UV：atan2 映射经度，asin 映射纬度
fn dir_to_equirect(dir: vec3<f32>) -> vec2<f32> {
    let d = normalize(dir);
    let u = atan2(d.z, d.x) / 6.2831853 + 0.5;
    let v = acos(clamp(d.y, -1.0, 1.0)) / 3.14159265;
    return vec2<f32>(u, v);
}

fn env_color(dir: vec3<f32>) -> vec3<f32> {
    let uv = dir_to_equirect(dir);
    let c = textureSampleLevel(env_texture, linear_sampler, uv, 0.0).rgb;
    return c * u.env_params.x;
}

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

// 从深度重建世界坐标：逆(viewProj) * (uv, depth, 1)
// 注意：fullscreen triangle 的 uv.y=1 在屏幕顶部，对应 WebGPU NDC y=+1（不是 -1）
fn reconstruct_world(uv: vec2<f32>, depth: f32) -> vec3<f32> {
    let ndc = vec4<f32>(uv.x * 2.0 - 1.0, uv.y * 2.0 - 1.0, depth, 1.0);
    let world = u.inv_view_proj * ndc;
    return world.xyz / world.w;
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

// CSM 阴影：每层一个级联，按到相机距离选层。texture_2d_array 各层独立，
// 无 atlas 半边映射问题；PCF 偏移用该层 2048² 的 texel。
fn shadow_visibility_csm(world_pos: vec3<f32>, NoL: f32) -> f32 {
    let dist = length(world_pos - u.camera_pos.xyz);
    let near = dist < u.csm_params.y;
    var vp = u.light_view_proj;
    if (near) { vp = u.csm_vp_near; }
    let layer = select(1, 0, near); // layer0=近景, layer1=远景
    let light_clip = vp * vec4<f32>(world_pos, 1.0);
    let ndc = light_clip.xyz / light_clip.w;
    let uv = vec2<f32>(ndc.x * 0.5 + 0.5, 1.0 - (ndc.y * 0.5 + 0.5));
    if (uv.x < 0.0 || uv.x > 1.0 || uv.y < 0.0 || uv.y > 1.0 || ndc.z > 1.0) { return 1.0; }
    let bias = max(0.0015 * (1.0 - NoL), 0.0004);
    let texel = 1.0 / 2048.0;
    var vis = 0.0;
    for (var dy = -1; dy <= 1; dy++) {
        for (var dx = -1; dx <= 1; dx++) {
            vis += textureSampleCompare(csm_shadow_array, shadow_sampler,
                uv + vec2<f32>(f32(dx), f32(dy)) * texel, layer, ndc.z - bias);
        }
    }
    return vis / 9.0;
}

// PCSS（Percentage Closer Soft Shadows）：按遮挡物到接收面的距离自适应半影。
// 参考 UE5 的 ShadowFiltering / PCSS 实现：blocker search → penumbra 估计 → 变半径 PCF。
fn pcss_visibility(uv: vec2<f32>, z: f32, NoL: f32) -> f32 {
    let texel = 1.0 / 2048.0;
    let bias = max(0.0015 * (1.0 - NoL), 0.0004);
    let search_r = u.soft_shadow_params.z; // texel
    // 1. blocker search：5×5 邻域用 textureLoad 读真实深度，收集比接收面更近的遮挡物
    let dims = vec2<i32>(textureDimensions(shadow_map));
    let center = clamp(vec2<i32>(uv * vec2<f32>(dims)), vec2<i32>(0), dims - vec2<i32>(1));
    var blocker_sum = 0.0;
    var blocker_count = 0.0;
    for (var dy = -2; dy <= 2; dy++) {
        for (var dx = -2; dx <= 2; dx++) {
            let o = vec2<i32>(dx, dy) * i32(search_r) / 2;
            let p = clamp(center + o, vec2<i32>(0), dims - vec2<i32>(1));
            let d = textureLoad(shadow_map, p, 0);
            if (d < z - bias) {
                blocker_sum += d;
                blocker_count += 1.0;
            }
        }
    }
    if (blocker_count < 0.5) { return 1.0; } // 无遮挡，完全受光
    // 2. penumbra 估计：遮挡物平均深度越接近接收面，半影越小（标准 PCSS 公式）
    let avg_blocker = blocker_sum / blocker_count;
    let max_pen = u.soft_shadow_params.y; // texel
    let penumbra = clamp((z - avg_blocker) / max(avg_blocker, 0.01) * max_pen, 0.75, max_pen);
    let radius = penumbra;
    // 3. 变半径 PCF：12 点泊松盘
    var vis = 0.0;
    for (var i = 0; i < 12; i++) {
        let a = f32(i) * 2.39996; // 黄金角
        let r = radius * sqrt((f32(i) + 0.5) / 12.0) * texel;
        let o = vec2<f32>(cos(a), sin(a)) * r;
        vis += textureSampleCompare(shadow_map, shadow_sampler, uv + o, z - bias);
    }
    return vis / 12.0;
}

fn shadow_visibility(world_pos: vec3<f32>, NoL: f32) -> f32 {
    let light_clip = u.light_view_proj * vec4<f32>(world_pos, 1.0);
    let ndc = light_clip.xyz / light_clip.w;
    let uv = vec2<f32>(ndc.x * 0.5 + 0.5, 1.0 - (ndc.y * 0.5 + 0.5));
    if (uv.x < 0.0 || uv.x > 1.0 || uv.y < 0.0 || uv.y > 1.0 || ndc.z > 1.0) { return 1.0; }
    if (u.soft_shadow_params.x > 0.5) { return pcss_visibility(uv, ndc.z, NoL); }
    let bias = max(0.0015 * (1.0 - NoL), 0.0004);
    let texel = 1.0 / 2048.0;
    var vis = 0.0;
    for (var dy = -1; dy <= 1; dy++) {
        for (var dx = -1; dx <= 1; dx++) {
            vis += textureSampleCompare(shadow_map, shadow_sampler, uv + vec2<f32>(f32(dx), f32(dy)) * texel, ndc.z - bias);
        }
    }
    return vis / 9.0;
}

// Contact Shadows（UE5 ScreenSpaceShadows.usf 随机抖动版的简化移植）：
// 从 shading point 沿光方向在世界空间步进，每步投回屏幕采样深度，
// 比较"射线点"与"深度重建的场景点"沿光方向的投影距离来判定遮挡。
// 抖动起点 + TAA 平滑，用低步数换高质量软阴影。
fn contact_shadow(world_pos: vec3<f32>, normal: vec3<f32>, light_dir: vec3<f32>, dither: f32) -> f32 {
    if (u.contact_params.w < 0.5) { return 1.0; }
    // 距离衰减：远景 depth 精度差，屏幕空间 ray march 会产生地平线伪影（UE 也限制在近处）
    let cam_dist = length(world_pos - u.camera_pos.xyz);
    if (cam_dist > 30.0) { return 1.0; }
    let ray_len = u.contact_params.x;
    let strength = u.contact_params.y;
    let steps = i32(u.contact_params.z);
    let origin = world_pos + normal * 0.02; // normal bias 防自遮挡
    let screen_size = vec2<f32>(textureDimensions(scene_depth));
    let step_len = ray_len / f32(steps);
    // CompareTolerance（UE）：假定的 depth buffer 厚度，随步长缩放
    let tol = step_len * 2.0 + 0.01;
    var shadow = 0.0;
    var t = step_len * (0.5 + dither) * 0.5; // 抖动起点，减弱 banding
    for (var i = 0; i < steps; i++) {
        let ray_pt = origin + light_dir * t;
        let clip = u.view_proj * vec4<f32>(ray_pt, 1.0);
        if (clip.w <= 0.0) { return 1.0; }
        let ndc = clip.xyz / clip.w;
        let uv = vec2<f32>(ndc.x * 0.5 + 0.5, 1.0 - (ndc.y * 0.5 + 0.5));
        // 出屏幕直接放弃整条射线，避免屏幕边缘的地平线伪影带
        if (uv.x <= 0.0 || uv.x >= 1.0 || uv.y <= 0.0 || uv.y >= 1.0) { return 1.0; }
        let pixel = vec2<i32>(uv * screen_size);
        let scene_z = textureLoad(scene_depth, pixel, 0);
        // 远平面附近 depth 精度极差，重建世界坐标会跳变 → 带状伪影，跳过
        if (scene_z >= 0.999) { t += step_len; continue; }
        let scene_world = reconstruct_world(uv, scene_z);
        // 沿光方向的投影距离：>0 表示场景点在射线点前方（潜在遮挡），<tol 视为同一表面
        let diff = dot(scene_world - ray_pt, light_dir);
        // 下界排除掠射角贴面时的浮点抖动（否则远处平地会出现横向条纹）
        if (diff > 0.4 * tol && diff < tol) {
            // 命中：距离越近遮蔽越强（UE 的 fade）
            shadow = max(shadow, 1.0 - t / ray_len);
        }
        t += step_len;
    }
    return 1.0 - shadow * strength;
}

// ============ 程序化天空：大气渐变 + 晨昏 + 太阳/月亮 + 星空 + FBM 云层 ============
// 数值全部从 CPU 侧的日夜求解传入，避免 GPU/CPU 两套时间公式漂移。

fn hash31(p: vec3<f32>) -> f32 {
    var q = fract(p * 0.3183099 + vec3<f32>(0.11, 0.27, 0.43));
    q = q + vec3<f32>(dot(q, q.yzx + vec3<f32>(19.19)));
    return fract((q.x + q.y) * q.z);
}

fn value_noise(p: vec3<f32>) -> f32 {
    let i = floor(p);
    let f = fract(p);
    let w = f * f * (vec3<f32>(3.0) - vec3<f32>(2.0) * f);
    let n000 = hash31(i + vec3<f32>(0.0, 0.0, 0.0));
    let n100 = hash31(i + vec3<f32>(1.0, 0.0, 0.0));
    let n010 = hash31(i + vec3<f32>(0.0, 1.0, 0.0));
    let n110 = hash31(i + vec3<f32>(1.0, 1.0, 0.0));
    let n001 = hash31(i + vec3<f32>(0.0, 0.0, 1.0));
    let n101 = hash31(i + vec3<f32>(1.0, 0.0, 1.0));
    let n011 = hash31(i + vec3<f32>(0.0, 1.0, 1.0));
    let n111 = hash31(i + vec3<f32>(1.0, 1.0, 1.0));
    let a = mix(mix(n000, n100, w.x), mix(n010, n110, w.x), w.y);
    let b = mix(mix(n001, n101, w.x), mix(n011, n111, w.x), w.y);
    return mix(a, b, w.z);
}

fn fbm(p: vec3<f32>) -> f32 {
    var sum = 0.0;
    var amp = 0.5;
    var q = p;
    for (var i = 0; i < 4; i = i + 1) {
        sum = sum + value_noise(q) * amp;
        q = q * 2.03 + vec3<f32>(11.3, 7.7, 3.1);
        amp = amp * 0.5;
    }
    return sum;
}

fn procedural_sky(dir: vec3<f32>) -> vec3<f32> {
    let d = normalize(dir);
    // day / sunset 由 CPU 侧 SkyConfig::evaluate 求解后传入，两侧不各算一套公式
    let day = u.sky_params2.w;
    let sunset = u.sky_sun.w;
    let up = clamp(d.y * 0.5 + 0.5, 0.0, 1.0);

    // 大气渐变：白天蓝、夜晚深靛，地平线更亮
    let day_col = mix(vec3<f32>(0.62, 0.76, 0.88), vec3<f32>(0.10, 0.30, 0.62), pow(up, 0.65));
    let night_col = mix(vec3<f32>(0.03, 0.05, 0.10), vec3<f32>(0.008, 0.015, 0.04), pow(up, 0.5));
    var col = mix(night_col, day_col, day);
    // 晨昏地平线暖化（与 Rust 侧 fog_color 同一套权重）
    let warm = sunset * exp(-max(d.y, 0.0) * 4.0) * 0.7;
    col = mix(col, vec3<f32>(1.0, 0.42, 0.18), warm);

    // 太阳盘 / 月亮盘：用 sky_sun 而非方向光（夜晚方向光指向月亮）
    let sun_dir = normalize(u.sky_sun.xyz);
    let sd = max(dot(d, sun_dir), 0.0);
    col = col + vec3<f32>(1.0, 0.90, 0.72)
        * (pow(sd, 4096.0) * u.sun_params.w * 3.0 + pow(sd, 48.0) * 0.35 * day);
    let md = max(dot(d, -sun_dir), 0.0);
    col = col + vec3<f32>(0.72, 0.82, 1.0) * pow(md, 8192.0) * (1.0 - day) * 2.5;

    // 星空：球面方向网格 hash 稀疏取点，夜间闪烁
    let night = 1.0 - day;
    if (night > 0.05 && d.y > 0.0) {
        let r = hash31(floor(d * 260.0));
        let star = smoothstep(0.988, 0.999, r) * night * u.sky_params2.x;
        let twinkle = 0.7 + 0.3 * sin(u.sky_params2.z * 2.0 + r * 90.0);
        col = col + vec3<f32>(0.85, 0.90, 1.0) * star * twinkle;
    }

    // 云层：天空穹顶投影（比射线-平面交点数值更稳），FBM 阈值成团 + 漂移
    if (d.y > 0.03) {
        let sky_uv = d.xz / max(d.y, 0.05) * 0.8;
        let drift = u.sky_params2.z * u.sky_params.w;
        let n = fbm(vec3<f32>(sky_uv + vec2<f32>(drift * 0.06, drift * 0.02), 0.37));
        let cover = smoothstep(1.0 - u.sky_params.z, 1.0 - u.sky_params.z + 0.22, n);
        let lit = mix(vec3<f32>(0.10, 0.13, 0.22), vec3<f32>(1.0, 0.96, 0.90), day);
        let cloud = mix(lit, vec3<f32>(1.0, 0.55, 0.30), sunset * 0.55);
        col = mix(col, cloud, cover * 0.82);
    }
    // 地平线以下：暗地面色，避免天空穹顶下方发亮
    if (d.y < 0.0) {
        col = mix(col, vec3<f32>(0.02, 0.025, 0.04), clamp(-d.y * 3.0, 0.0, 0.8));
    }
    return col;
}

fn sky_color(dir: vec3<f32>) -> vec3<f32> {
    // HDRI 启用时优先用环境贴图的天空，真实云层/渐变取代纯色
    if (u.env_params.y > 0.5) {
        return env_color(dir);
    }
    if (u.sky_params.x > 0.5) {
        return procedural_sky(dir);
    }
    let h = clamp(dir.y * 0.5 + 0.5, 0.0, 1.0);
    let horizon = u.sky_horizon.rgb;
    let zenith = u.sky_zenith.rgb;
    var col = mix(horizon, zenith, pow(h, 0.7));
    let sunDot = max(dot(normalize(dir), normalize(u.sun_params.xyz)), 0.0);
    let disc = pow(sunDot, 2048.0) * u.sun_params.w;
    let glow = pow(sunDot, 24.0) * 0.25;
    col += vec3<f32>(1.0, 0.86, 0.66) * (disc + glow);
    return col;
}

@fragment
fn fs_lighting(in: FullscreenOut) -> @location(0) vec4<f32> {
    let ga = textureLoad(gbuffer_a, vec2<i32>(in.pos.xy), 0);
    let depth = textureLoad(scene_depth, vec2<i32>(in.pos.xy), 0);
    let world_pos = reconstruct_world(in.uv, depth);

    // 无几何体（GBuffer 未写）：输出天空色，避免黑色背景
    if (ga.a < 0.5) {
        let ray = normalize(world_pos - u.camera_pos.xyz);
        return vec4<f32>(sky_color(ray), 1.0);
    }

    let gb = textureLoad(gbuffer_b, vec2<i32>(in.pos.xy), 0);
    let gc = textureLoad(gbuffer_c, vec2<i32>(in.pos.xy), 0);

    let N = normalize(ga.xyz * 2.0 - 1.0);  // DecodeNormal（UE :132）
    let metallic = gb.r;
    let roughness = max(gb.b, 0.045);
    let emissive = gb.a;
    var albedo = gc.rgb;
    let ao = textureLoad(ao_texture, vec2<i32>(in.pos.xy), 0).r; // SSAO 接触阴影

    // v4.5 贴花：盒内像素按三轴边缘软化混入贴花色（只改 albedo，不改光照）。
    // 默认 decal_count=0，循环不执行，零开销。
    for (var di = 0u; di < decal_count.x; di = di + 1u) {
        let d = decals[di];
        let local = world_pos - d.center.xyz;
        // 投影主轴：法线方向要求贴花贴在朝向它的面上
        let facing = dot(N, normalize(d.normal.xyz));
        if (facing < 0.15) { continue; }
        // 盒内判定 + 边缘软化（smoothstep 三轴取最小权重）
        let q = abs(local) / d.half.xyz;
        let inside = q.x < 1.0 && q.y < 1.0 && q.z < 1.0;
        if (!inside) { continue; }
        let edge = max(max(q.x, q.y), q.z);
        let w = smoothstep(1.0, 1.0 - max(d.half.w, 0.01), edge) * d.center.w * facing;
        albedo = mix(albedo, d.color.rgb, clamp(w, 0.0, 1.0));
    }

    let V = normalize(u.camera_pos.xyz - world_pos);
    let L = normalize(u.light_dir.xyz);
    let H = normalize(V + L);
    let NoV = max(dot(N, V), 1e-4);
    let NoL = max(dot(N, L), 0.0);
    let NoH = max(dot(N, H), 0.0);
    let VoH = max(dot(V, H), 0.0);

    let f0 = mix(vec3<f32>(0.04), albedo, metallic);
    let specular = D_GGX(roughness, NoH) * V_SmithGGXCorrelated(roughness, NoV, NoL) * F_Schlick(f0, VoH);
    let diffuse = (1.0 - metallic) * (1.0 / PI) * albedo;

    // Contact Shadow：与 shadow map 取更暗者（UE 的合成方式）。
    // 抖动用像素坐标 hash 打散 step banding，TAA 会在时域平滑。
    let dither = fract(sin(dot(vec2<f32>(in.pos.xy), vec2<f32>(12.9898, 78.233))) * 43758.5453);
    // 远景/天空像素不做接触阴影（depth 精度不足，会产生伪影）
    let depth_here = textureLoad(scene_depth, vec2<i32>(in.pos.xy), 0);
    let cs = select(contact_shadow(world_pos, N, L, dither), 1.0, depth_here >= 0.999 || NoL < 0.15);
    var shadow_vis = shadow_visibility(world_pos, NoL);
    if (u.csm_params.x > 0.5) { shadow_vis = shadow_visibility_csm(world_pos, NoL); }
    // v4.1：RT visibility 与传统阴影取更暗者（UE 合成方式，与 Contact Shadow 一致）。
    // 不能整个替换：ray query 只判"该点能否看到光源"，不含投射到地面的阴影，
    // 直接替换会丢掉投影（实测画面验证过）。开关 csm_params.w 默认 0 零回归。
    if (u.csm_params.w > 0.5) {
        let rt_v = textureLoad(rt_shadow_tex, vec2<i32>(in.pos.xy), 0).r;
        shadow_vis = min(shadow_vis, select(1.0, rt_v, depth_here < 0.999));
    }
    let visibility = shadow_vis * cs;
    let radiance = u.light_color.rgb * u.light_color.a;
    var color = (diffuse + specular) * radiance * NoL * visibility;

    // Clustered 点光源：只遍历该像素所属簇的光源列表（解除 4 光源上限）
    let cx = clamp(u32(in.uv.x * f32(CLUSTER_X)), 0u, CLUSTER_X - 1u);
    let cy = clamp(u32(in.uv.y * f32(CLUSTER_Y)), 0u, CLUSTER_Y - 1u);
    let cz = clamp(u32(depth * f32(CLUSTER_Z)), 0u, CLUSTER_Z - 1u);
    let cluster_base = vec3<i32>(i32(cx * MAX_PER_CLUSTER), i32(cy), i32(cz));
    let point_count = min(textureLoad(cluster_table, cluster_base, 0).r, MAX_PER_CLUSTER - 1u);
    for (var s = 0u; s < point_count; s++) {
        let li = textureLoad(cluster_table, cluster_base + vec3<i32>(i32(s + 1u), 0, 0), 0).r;
        let light = lights[li * 2u];
        let lc = lights[li * 2u + 1u];
        let to_light = light.xyz - world_pos;
        let dist = length(to_light);
        if (dist < light.w && dist > 1e-3) {
            let Lp = to_light / dist;
            let Hp = normalize(V + Lp);
            let NoLp = max(dot(N, Lp), 0.0);
            let NoHp = max(dot(N, Hp), 0.0);
            let VoHp = max(dot(V, Hp), 0.0);
            // UE GetLocalLightAttenuation 的简化版：平方反比 + 半径平滑截断
            let atten = pow(clamp(1.0 - dist / light.w, 0.0, 1.0), 2.0) / (1.0 + dist * dist * 0.1);
            let spec_p = D_GGX(roughness, NoHp) * V_SmithGGXCorrelated(roughness, NoV, NoLp) * F_Schlick(f0, VoHp);
            let diff_p = (1.0 - metallic) * (1.0 / PI) * albedo;
            color += (diff_p + spec_p) * lc.rgb * lc.a * atten * NoLp;
        }
    }

    // 半球环境光 + 金属反射（材质参数从 GBuffer 读，不再穿透传）
    let sky_ambient = u.ambient_sky.rgb;
    let ground_ambient = u.ambient_ground.rgb;
    let hemi = mix(ground_ambient, sky_ambient, N.y * 0.5 + 0.5);
    color += albedo * hemi * u.post_params.y * (1.0 - metallic) * ao;
    let reflect_dir = reflect(-V, N);
    // 金属反射：HDRI 环境贴图提供真实内容（纯色天空会让金属像塑料）
    let reflection = env_color(reflect_dir);
    let fallback = sky_color(reflect_dir);
    let env_refl = select(fallback, reflection, u.env_params.y > 0.5);
    color += f0 * env_refl * metallic * u.post_params.z;

    color *= mix(0.7, 1.0, visibility);
    // SSAO 接触阴影：直接压暗表面（UE 里 AO 主要压 GI，本引擎 GI 占比低，
    // 所以额外用 ao² 温和地影响整体，避免接触处被方向光淹没看不见）
    color *= mix(1.0, ao, 0.35);
    color += albedo * emissive;

    // 雾已移到独立的 VolumetricFog pass（体积散射 + 方向光 inscattering）

    // 曝光统一在 composite 阶段应用（Eye Adaptation 要测未曝光的纯 HDR）
    return vec4<f32>(color, 1.0); // 线性 HDR
}
