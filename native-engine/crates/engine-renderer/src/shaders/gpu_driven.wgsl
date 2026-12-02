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

struct GBufferOut {
    @location(0) gbuffer_a: vec4<f32>,
    @location(1) gbuffer_b: vec4<f32>,
    @location(2) gbuffer_c: vec4<f32>,
};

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
    out.gbuffer_a = vec4<f32>(N * 0.5 + 0.5, 1.0);
    out.gbuffer_b = vec4<f32>(inst.albedo.a, 0.5, max(inst.params.x, 0.045), inst.params.z);
    out.gbuffer_c = vec4<f32>(albedo, inst.params.y);
    return out;
}
