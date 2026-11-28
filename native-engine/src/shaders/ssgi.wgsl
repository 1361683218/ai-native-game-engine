// SSGI Pass —— 屏幕空间全局光照（简化版 Lumen，提炼自 Myth/UE5.6 SSGI）
// 三次全屏：raw（半球射线采间接光）→ atrous（À-Trous 边缘感知降噪）→ composite（乘接收面 albedo 加回场景）
// 插在 SSR 与 Glass 之间：间接光与直接光一起进入后续玻璃折射与体积雾。
//
// 与 Myth 完整实现的差异（诚实记录）：
//   - 用 SSR 式线性深度比较代替 HiZ 金字塔遍历
//   - 无 PMREM / velocity buffer，miss 回退到程序化天空/环境色
//   - 无 variance meta，À-Trous 的 luma phi 用固定参数而非时域方差

struct SSGIUniforms {
    inv_view_proj: mat4x4<f32>,   // 深度 → 世界坐标
    view_proj: mat4x4<f32>,       // 世界坐标 → 屏幕
    camera_pos: vec4<f32>,        // xyz=相机, w=intensity
    params: vec4<f32>,            // x=max_distance, y=step, z=thickness, w=frame_seed
    texel: vec4<f32>,             // xy=1/wh, z=blur_step, w=pass_mode(0/1/2)
    ambient: vec4<f32>,           // rgb=环境反弹色, w=ambient 强度
    sun: vec4<f32>,               // xyz=光方向, w=天空亮度
};

@group(0) @binding(0) var<uniform> u: SSGIUniforms;
@group(0) @binding(1) var t_source: texture_2d<f32>;      // raw=composite 的场景色; atrous=raw 间接光
@group(0) @binding(2) var t_indirect: texture_2d<f32>;    // composite 用的降噪间接光（其他 pass 绑 dummy）
@group(0) @binding(3) var t_normal: texture_2d<f32>;      // GBufferA
@group(0) @binding(4) var t_albedo: texture_2d<f32>;      // GBufferC（rgb=BaseColor）
@group(0) @binding(5) var t_depth: texture_depth_2d;
@group(0) @binding(6) var s_linear: sampler;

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

fn unpack_normal(packed: vec4<f32>) -> vec3<f32> {
    let raw = packed.xyz * 2.0 - 1.0;
    return normalize(select(vec3<f32>(0.0, 0.0, 1.0), raw, dot(raw, raw) > 1e-5));
}

// Halton 低差异序列：帧间变种子让静态机位也能累积不同射线（视频逐帧独立进程）
fn halton(index: u32, base: u32) -> f32 {
    var f = 1.0;
    var r = 0.0;
    var i = index;
    for (var k = 0u; k < 8u && i > 0u; k++) {
        i /= base;
        f /= f32(base);
        r += f * f32(i % base);
    }
    return r;
}

fn ign(pixel: vec2<f32>) -> f32 {
    return fract(52.9829189 * fract(dot(pixel, vec2<f32>(0.06711056, 0.00583715))));
}

fn tangent_basis(n: vec3<f32>) -> mat3x3<f32> {
    let up = select(vec3<f32>(0.0, 0.0, 1.0), vec3<f32>(0.0, 1.0, 0.0), abs(n.z) > 0.999);
    let t = normalize(cross(up, n));
    let b = cross(n, t);
    return mat3x3<f32>(t, b, n);
}

fn cosine_hemisphere(rnd: vec2<f32>) -> vec3<f32> {
    let phi = 6.2831853 * rnd.x;
    let cos_theta = sqrt(max(1.0 - rnd.y, 0.0));
    let sin_theta = sqrt(max(rnd.y, 0.0));
    return vec3<f32>(cos(phi) * sin_theta, sin(phi) * sin_theta, cos_theta);
}

fn sky_fallback(dir: vec3<f32>) -> vec3<f32> {
    let h = clamp(dir.y * 0.5 + 0.5, 0.0, 1.0);
    return mix(u.ambient.rgb, u.ambient.rgb * 2.2 + vec3<f32>(0.02, 0.03, 0.05), h) * u.ambient.w;
}

// ── Pass 1: raw —— 余弦半球射线，屏幕空间步进采场景色作为反弹源 ──
@fragment
fn fs_ssgi_raw(in: FullscreenOut) -> @location(0) vec4<f32> {
    let pixel = vec2<i32>(in.pos.xy);
    let depth = textureLoad(t_depth, pixel, 0);
    let ga = textureLoad(t_normal, pixel, 0);
    if (depth >= 1.0 || depth <= 0.0 || ga.a < 0.5) { return vec4<f32>(0.0); }

    let N = unpack_normal(ga);
    let world_pos = world_from_depth(in.uv, depth);
    let frame = u32(u.params.w);
    let start = world_pos + N * 0.05;  // 偏移避自相交
    let max_dist = u.params.x;
    let dims = vec2<f32>(textureDimensions(t_source));
    let basis = tangent_basis(N);
    var total = vec3<f32>(0.0);

    // 4 条半球射线取平均：离屏渲染每帧独立进程，无法靠时域累积降噪，
    // 这里用空间多采样换取干净画面（À-Trous 再抹平残余）
    for (var s = 0u; s < 4u; s++) {
        let seed = frame * 4u + s + 1u;
        let jx = fract(halton(seed, 2u) + ign(in.pos.xy + f32(s) * 7.0));
        let jy = fract(halton(seed, 3u) + ign(in.pos.xy + vec2<f32>(17.0, 31.0) + f32(s) * 13.0));
        let dir = normalize(basis * cosine_hemisphere(vec2<f32>(jx, jy)));
        var ray_color = sky_fallback(dir);
        var t = max(u.params.y, 0.05) * (0.6 + jx * 0.8);

        for (var i = 0u; i < 16u; i++) {
            let sample_pos = start + dir * t;
            let sp_screen = screen_from_world(sample_pos);
            if (sp_screen.x < 0.0 || sp_screen.x > 1.0 || sp_screen.y < 0.0 || sp_screen.y > 1.0 || sp_screen.z < 0.0 || sp_screen.z > 1.0) { break; }
            let sp = vec2<i32>(sp_screen.xy * dims);
            let scene_depth = textureLoad(t_depth, sp, 0);
            if (scene_depth < 1.0) {
                let hit_world = world_from_depth(sp_screen.xy, scene_depth);
                let to_scene = hit_world - start;
                let along = dot(to_scene, dir);
                if (along > 0.0 && along < t) {
                    let perp = length(to_scene - dir * along);
                    if (perp < u.params.z * (1.0 + t * 0.1)) {
                        let hn = unpack_normal(textureLoad(t_normal, sp, 0));
                        let vis = max(dot(hn, -dir), 0.0);
                        let atten = 1.0 / (1.0 + t * t * 0.12);
                        ray_color = textureLoad(t_source, sp, 0).rgb * vis * atten;
                        break;
                    }
                }
            }
            t *= 1.4;
            if (t > max_dist) { break; }
        }
        total += ray_color;
    }
    return vec4<f32>(total / 4.0, 1.0);
}

// ── Pass 2: À-Trous —— 边缘感知双边滤波（空间 × 深度 × 法线 × luma） ──
fn luma(c: vec3<f32>) -> f32 {
    return log2(1.0 + dot(max(c, vec3<f32>(0.0)), vec3<f32>(0.2126, 0.7152, 0.0722)));
}

@fragment
fn fs_ssgi_atrous(in: FullscreenOut) -> @location(0) vec4<f32> {
    let pixel = vec2<i32>(in.pos.xy);
    let center = textureLoad(t_source, pixel, 0);
    if (center.a <= 0.0) { return vec4<f32>(0.0); }
    let depth = textureLoad(t_depth, pixel, 0);
    let ga = textureLoad(t_normal, pixel, 0);
    if (depth >= 1.0 || ga.a < 0.5) { return center; }

    let N = unpack_normal(ga);
    let center_luma = luma(center.rgb);
    let dims = vec2<i32>(textureDimensions(t_source));
    let step = i32(max(u.texel.z, 1.0));
    let depth_sigma = max(u.params.z * max(depth * 200.0, 1.0), 1e-3);
    let luma_phi = 0.7;

    let weights = array<f32, 9>(0.25, 0.125, 0.25, 0.125, 0.0625, 0.125, 0.0625, 0.125, 0.0625);
    var sum = vec3<f32>(0.0);
    var wsum = 0.0;
    for (var y = -1; y <= 1; y++) {
        for (var x = -1; x <= 1; x++) {
            let sp = clamp(pixel + vec2<i32>(x, y) * step, vec2<i32>(0), dims - vec2<i32>(1));
            let sample = textureLoad(t_source, sp, 0);
            if (sample.a <= 0.0) { continue; }
            let sd = textureLoad(t_depth, sp, 0);
            let sg = textureLoad(t_normal, sp, 0);
            if (sd >= 1.0 || sg.a < 0.5) { continue; }
            let sn = unpack_normal(sg);
            let dw = exp(-pow((depth - sd) * 200.0, 2.0) / (2.0 * depth_sigma * depth_sigma));
            let nw = pow(max(dot(N, sn), 0.0), 16.0);
            let lw = exp(-abs(center_luma - luma(sample.rgb)) / luma_phi);
            let idx = u32((y + 1) * 3 + (x + 1));
            let w = weights[idx] * dw * nw * lw;
            sum += sample.rgb * w;
            wsum += w;
        }
    }
    if (wsum <= 1e-4) { return center; }
    return vec4<f32>(sum / wsum, 1.0);
}

// ── Pass 3: composite —— 间接光 × 接收面 albedo × 强度，加回场景 ──
@fragment
fn fs_ssgi_composite(in: FullscreenOut) -> @location(0) vec4<f32> {
    let pixel = vec2<i32>(in.pos.xy);
    let scene = textureLoad(t_source, pixel, 0).rgb;
    let depth = textureLoad(t_depth, pixel, 0);
    let ga = textureLoad(t_normal, pixel, 0);
    if (depth >= 1.0 || ga.a < 0.5 || u.camera_pos.w <= 0.0) { return vec4<f32>(scene, 1.0); }
    let indirect = textureLoad(t_indirect, pixel, 0).rgb;
    let albedo = textureLoad(t_albedo, pixel, 0).rgb;
    // albedo 做色调调制但抬底，避免深色表面把反弹完全吞掉
    let tint = mix(vec3<f32>(0.35), albedo, 0.65);
    return vec4<f32>(scene + indirect * tint * u.camera_pos.w, 1.0);
}
