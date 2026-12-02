// GPU-driven rendering —— 引擎首个 compute pipeline。
// 核心：compute 剔除实例并 DIRECTLY atomicAdd 到 indirect draw args 的 instance_count 字段，
// 一个 dispatch 完成「剔除 + 生成绘制参数」，零 CPU 往返、零 readback。
// 借鉴 UE5 Nanite/GPU-driven 的思路（但用简化版：每 shape 一个 bucket，非 cluster 级）。

// ── 共享实例布局（144 bytes）──
struct Instance {
    model: mat4x4<f32>,      // 0..63
    albedo: vec4<f32>,       // 64..79  rgb=color, a=metallic
    params: vec4<f32>,       // 80..95  x=roughness, y=glass, z=emissive, w=use_textures
    aabb_center: vec4<f32>,  // 96..111 xyz=世界 AABB 中心, w=bucket id
    aabb_half: vec4<f32>,    // 112..127 xyz=世界 AABB 半尺寸
    tex_layer: vec4<f32>,    // 128..143 x=base color texture array layer
};

// ── Cull dispatch ──
struct CullParams {
    planes: array<vec4<f32>, 6>, // 6 个视锥平面（0..95）
    cull_meta: vec4<f32>,        // 96..111: x=实例总数, y=每 bucket 容量, z=遮挡剔除开关, w=HZB 最大 mip
    view_proj: mat4x4<f32>,      // 112..175: 投影 AABB 到屏幕（HZB 遮挡测试用）
    screen: vec4<f32>,           // 176..191: x=宽, y=高, z=深度 bias, w=帧号（首帧禁用遮挡）
};
@group(0) @binding(0) var<uniform> cp: CullParams;
@group(0) @binding(1) var<storage, read> instances: array<Instance>;
// indirect args：每 bucket 5 个 u32（index_count, instance_count, first_index, base_vertex, first_instance）
// 声明为 atomic 数组，compute 直接 atomicAdd 第 2 个字段（instance_count）
@group(0) @binding(2) var<storage, read_write> draw_args: array<atomic<u32>>;
@group(0) @binding(3) var<storage, read_write> visible: array<u32>;
@group(0) @binding(4) var hzb: texture_2d<f32>; // 上一帧 HZB 金字塔（R32Float，存每区域最远深度）

fn aabb_in_frustum(inst: Instance) -> bool {
    for (var p = 0u; p < 6u; p++) {
        let plane = cp.planes[p];
        let d = dot(plane.xyz, inst.aabb_center.xyz) + plane.w;
        let r = dot(abs(plane.xyz), inst.aabb_half.xyz);
        if (d + r < 0.0) { return false; }
    }
    return true;
}

/// HZB 遮挡测试：把世界 AABB 投影到屏幕，若物体最近深度比 HZB 该区域的最远深度还远，
/// 说明整个 AABB 被已渲染几何遮住 → 可剔除。用上一帧 HZB，避免读写同一帧 depth。
fn occluded_by_hzb(inst: Instance) -> bool {
    if (cp.cull_meta.z < 0.5 || cp.screen.w < 0.5) { return false; } // 开关关闭 / 首帧
    var rect_min = vec2<f32>(1e9);
    var rect_max = vec2<f32>(-1e9);
    var nearest_z = 1e9;
    let c = inst.aabb_center.xyz;
    let h = inst.aabb_half.xyz;
    for (var k = 0u; k < 8u; k++) {
        let corner = vec3<f32>(
            c.x + select(-h.x, h.x, (k & 1u) != 0u),
            c.y + select(-h.y, h.y, (k & 2u) != 0u),
            c.z + select(-h.z, h.z, (k & 4u) != 0u),
        );
        let clip = cp.view_proj * vec4<f32>(corner, 1.0);
        if (clip.w <= 0.0) { return false; } // 角点在相机后方：保守不剔除
        let ndc = clip.xyz / clip.w;
        let scr = (ndc.xy * 0.5 + 0.5) * cp.screen.xy;
        rect_min = min(rect_min, scr);
        rect_max = max(rect_max, scr);
        nearest_z = min(nearest_z, ndc.z);
    }
    rect_min = max(rect_min, vec2<f32>(0.0));
    rect_max = min(rect_max, cp.screen.xy);
    if (rect_min.x >= rect_max.x || rect_min.y >= rect_max.y) { return false; }
    let span = max(rect_max.x - rect_min.x, rect_max.y - rect_min.y);
    // HZB mip0 是 depth 的 2×2 max，分辨率 = 屏幕/2。
    // 选 mip：让矩形覆盖约 2 texel → mip ≈ log2(span/2) - 1 = log2(span) - 2
    let mip = clamp(i32(floor(log2(max(span, 1.0)))) - 2, 0, i32(cp.cull_meta.w));
    let sz = vec2<i32>(textureDimensions(hzb, mip));
    // 屏幕矩形中心先归一化到 [0,1]，再乘该 mip 的实际尺寸——
    // 这样与 HZB 内部 2×2 下采样的具体布局无关，天然对齐。
    let uv = (rect_min + rect_max) * 0.5 / cp.screen.xy;
    let texel = clamp(vec2<i32>(uv * vec2<f32>(sz)), vec2<i32>(0), sz - vec2<i32>(1));
    let hzb_z = textureLoad(hzb, texel, mip).r;
    // 深度：0=近 1=远。物体最近深度 > HZB 最远深度 + bias → 完全遮挡
    // hzb_z ≈ 1 表示该区域是天空/未覆盖，保守不剔除
    return hzb_z < 0.999 && nearest_z > hzb_z + cp.screen.z;
}

@compute @workgroup_size(64)
fn cs_cull(@builtin(global_invocation_id) gid: vec3<u32>) {
    let i = gid.x;
    if (i >= u32(cp.cull_meta.x)) { return; }
    let inst = instances[i];
    if (!aabb_in_frustum(inst)) { return; }
    if (occluded_by_hzb(inst)) { return; }
    let bucket = u32(inst.aabb_center.w);
    let cap = u32(cp.cull_meta.y);
    let slot = atomicAdd(&draw_args[bucket * 5u + 1u], 1u);
    if (slot < cap) {
        visible[bucket * cap + slot] = i;
    }
}

// ── Instanced GBuffer render（复用 gbuffer.wgsl 的编码逻辑，无纹理路径）──
struct RenderParams {
    view_proj: mat4x4<f32>,
    bucket: vec4<f32>,   // x=bucket id, y=capacity
};
@group(0) @binding(0) var<uniform> rp: RenderParams;
@group(0) @binding(1) var<storage, read> r_instances: array<Instance>;
@group(0) @binding(2) var<storage, read> r_visible: array<u32>;
@group(0) @binding(3) var base_array: texture_2d_array<f32>;
@group(0) @binding(4) var tex_sampler: sampler;

struct VertexIn {
    @location(0) position: vec3<f32>,
    @location(1) normal: vec3<f32>,
    @location(2) uv: vec2<f32>,
};
struct VertexOut {
    @builtin(position) clip: vec4<f32>,
    @location(0) world_pos: vec3<f32>,
    @location(1) world_normal: vec3<f32>,
    @location(2) @interpolate(flat) inst_idx: u32,
    @location(3) uv: vec2<f32>,
};

@vertex
fn vs_instanced(in: VertexIn, @builtin(instance_index) ii: u32) -> VertexOut {
    let bucket = u32(rp.bucket.x);
    let cap = u32(rp.bucket.y);
    let idx = r_visible[bucket * cap + ii];
    let inst = r_instances[idx];
    let world = inst.model * vec4<f32>(in.position, 1.0);
    var out: VertexOut;
    out.world_pos = world.xyz;
    out.world_normal = normalize((inst.model * vec4<f32>(in.normal, 0.0)).xyz);
    out.clip = rp.view_proj * world;
    out.inst_idx = idx;
    out.uv = in.uv;
    return out;
}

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

struct GBufferOut {
    @location(0) gbuffer_a: vec4<f32>,
    @location(1) gbuffer_b: vec4<f32>,
    @location(2) gbuffer_c: vec4<f32>,
};


// --- v6.3 参数化材质配方：op(4) × hue1(12档) × hue2(12档) 编码在一个整数里 ---
// HSV→RGB（hue 0..1, s/v 0..1），标准扇区算法
fn hsv2rgb(h: f32, sat: f32, val: f32) -> vec3<f32> {
    let hh = fract(h) * 6.0;
    let i = floor(hh);
    let f = hh - i;
    let q = val * (1.0 - sat);
    // v6.3 修正：标准 HSV 扇区是 v*(1-s+s*f)；之前写成 v*(1-s*f)
    // 导致偶数色相档整体偏移 60°（AI 用像素色相测量发现的）
    let t = val * (1.0 - sat + sat * f);
    let v = val;
    if (i < 1.0) { return vec3<f32>(v, t, q); }
    if (i < 2.0) { return vec3<f32>(t, v, q); }
    if (i < 3.0) { return vec3<f32>(q, v, t); }
    if (i < 4.0) { return vec3<f32>(q, t, v); }
    if (i < 5.0) { return vec3<f32>(t, q, v); }
    return vec3<f32>(v, q, t);
}

/// 配方求值：code=0 返回 base（无配方）；否则解码 op/hue 并生成图案。
/// code = op*144 + hue1*12 + hue2 + 1，hue 档位 0..11 对应 0..330 度。
fn recipe_albedo(code: f32, pos: vec3<f32>, scale: f32, base: vec3<f32>) -> vec3<f32> {
    if (code < 0.5) { return base; }
    let c = u32(code + 0.5) - 1u;
    let op = c / 144u;
    let h1 = f32((c % 144u) / 12u) / 12.0;
    let h2 = f32(c % 12u) / 12.0;
    let p = pos * scale;
    var t = 0.0;
    if (op == 0u) {
        // noise：fbm 云纹
        t = mat_fbm(p * 1.2);
    } else if (op == 1u) {
        // stripe：斜向条纹
        t = 0.5 + 0.5 * sin((p.x + p.y * 0.5) * 3.14159);
    } else if (op == 2u) {
        // gradient：沿世界 Y 渐变
        t = smoothstep(-2.0, 2.0, p.y);
    } else {
        // cells：格点斑块
        let cell = hash31(floor(p * 1.5));
        t = smoothstep(0.25, 0.75, cell);
    }
    let c1 = hsv2rgb(h1, 0.68, 0.86);
    let c2 = hsv2rgb(h2, 0.62, 0.62);
    return mix(c1, c2, clamp(t, 0.0, 1.0));
}

@fragment
fn fs_instanced(in: VertexOut) -> GBufferOut {
    let inst = r_instances[in.inst_idx];
    let N = normalize(in.world_normal);
    var albedo = inst.albedo.rgb;
    if (inst.params.w > 0.5) {
        // 程序化几何只有 base color 贴图（mr/normal 走白色 dummy，等价于不调制）
        let layer = u32(inst.tex_layer.x);
        // 世界三平面投影：贴图按固定世界尺度(每 4 米)重复，大尺度实体不会拉伸成色块。
        // tex_layer.y > 0.5 表示这是程序化几何（glTF 走原 UV，由非实例化路径渲染）。
        var tex_uv = in.uv;
        if (inst.tex_layer.y > 0.5) {
            let wp = in.world_pos * 0.5;
            let an = abs(N);
            let w = an / max(an.x + an.y + an.z, 0.0001);
            tex_uv = wp.yz * w.x + wp.xz * w.y + wp.xy * w.z;
        }
        albedo = textureSample(base_array, tex_sampler, tex_uv, layer).rgb * albedo;
    }
    // v5.5 程序化图案：在纹理之后叠加；tex_layer.zw = (类型, 密度)
    let pat = u32(inst.tex_layer.z + 0.5);
    let pat_scale = max(inst.tex_layer.w, 0.01);
    if (pat >= 4u) {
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
    // v6.3：参数化配方优先于 pattern/material——AI 用 op+双色相描述任意材质
    if (inst.aabb_half.w > 0.5) {
        albedo = recipe_albedo(inst.aabb_half.w, in.world_pos, pat_scale, albedo);
    }
    var out: GBufferOut;
    out.gbuffer_a = vec4<f32>(N * 0.5 + 0.5, 1.0);
    out.gbuffer_b = vec4<f32>(inst.albedo.a, 0.5, max(inst.params.x, 0.045), inst.params.z);
    out.gbuffer_c = vec4<f32>(albedo, inst.params.y);
    return out;
}
