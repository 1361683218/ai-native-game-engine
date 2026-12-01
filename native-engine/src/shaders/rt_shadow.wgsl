// 硬件光追阴影验证 pass —— WGSL ray query。
// 每个像素从相机反投影出世界射线，沿主光方向发射阴影射线查 TLAS：
// 命中 → 阴影（暗），未命中 → 受光（亮）。这是真·硬件 RT，不是 shadow map。
enable wgpu_ray_query;

struct RTUniforms {
    inv_view_proj: mat4x4<f32>,
    light_dir: vec4<f32>,   // xyz = 指向光源的方向（世界空间），w = 未用
    camera_pos: vec4<f32>,  // xyz = 相机世界坐标
    params: vec4<f32>,      // x = 最大阴影距离
};

@group(0) @binding(0) var<uniform> u: RTUniforms;
@group(0) @binding(1) var t_depth: texture_depth_2d;
@group(0) @binding(2) var s_linear: sampler;
// TLAS 单独一组：复用 raytracing::RayScene 预建的 bind group（binding 0）。
@group(1) @binding(0) var tlas: acceleration_structure;

struct FullscreenOut {
    @builtin(position) pos: vec4<f32>,
    @location(0) uv: vec2<f32>,
};

@vertex
fn vs_main(@builtin(vertex_index) vi: u32) -> FullscreenOut {
    let x = f32((vi << 1u) & 2u);
    let y = f32(vi & 2u);
    var out: FullscreenOut;
    out.pos = vec4<f32>(x * 2.0 - 1.0, y * 2.0 - 1.0, 0.0, 1.0);
    out.uv = vec2<f32>(x, y);
    return out;
}

fn world_from_uv(uv: vec2<f32>, depth: f32) -> vec3<f32> {
    // WebGPU NDC: z ∈ [0,1]
    let ndc = vec4<f32>(uv.x * 2.0 - 1.0, (1.0 - uv.y) * 2.0 - 1.0, depth, 1.0);
    let w = u.inv_view_proj * ndc;
    return w.xyz / w.w;
}

@fragment
fn fs_main(in: FullscreenOut) -> @location(0) vec4<f32> {
    let depth = textureSample(t_depth, s_linear, in.uv);
    if (depth >= 0.9999) {
        // 天空：用 ray query 打出"太阳是否被挡"的简化结果（这里直接返回暖色）
        return vec4<f32>(0.10, 0.14, 0.22, 1.0);
    }
    let p = world_from_uv(in.uv, depth);
    let origin = p + u.light_dir.xyz * 0.05;  // shadow bias（太大会跳过近处遮挡）
    let dir = u.light_dir.xyz;
    let max_t = u.params.x;

    var query: ray_query;
    // wgpu 30 / WGSL 新版 ray query API：RayDesc(flags, mask, tMin, tMax, origin, dir)
    rayQueryInitialize(&query, tlas, RayDesc(0u, 0xFFu, 0.02, max_t, origin, dir));
    rayQueryProceed(&query);

    let committed = rayQueryGetCommittedIntersection(&query);
    var lit = 1.0;
    if (committed.kind != RAY_QUERY_INTERSECTION_NONE) {
        lit = 0.12;  // 命中遮挡物 → 阴影
    }
    return vec4<f32>(vec3<f32>(lit), 1.0);
}
