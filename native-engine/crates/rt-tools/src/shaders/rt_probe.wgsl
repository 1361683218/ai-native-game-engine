// 硬件光追探针：WGSL ray query（按 wgpu-hal 官方 ray-traced-triangle 示例）。
// 每像素一条主射线查 TLAS；命中输出基于重心坐标的颜色，未命中输出天空色。
enable wgpu_ray_query;

struct RTUniforms {
    inv_view_proj: mat4x4<f32>,
    light_dir: vec4<f32>,
    camera_pos: vec4<f32>,
    params: vec4<f32>,
};

@group(0) @binding(0) var<uniform> u: RTUniforms;
@group(0) @binding(1) var tlas: acceleration_structure;
@group(0) @binding(2) var out_tex: texture_storage_2d<rgba8unorm, write>;

@compute @workgroup_size(8, 8)
fn cs_main(@builtin(global_invocation_id) gid: vec3<u32>) {
    let dims = textureDimensions(out_tex);
    if (gid.x >= dims.x || gid.y >= dims.y) { return; }
    let uv = (vec2<f32>(gid.xy) + 0.5) / vec2<f32>(dims);

    // 诊断：从相机位置向 uv 对应方向发射射线（简单针孔，不依赖矩阵）
    let screen = vec2<f32>(uv.x * 2.0 - 1.0, 1.0 - uv.y * 2.0);
    let dir_local = normalize(vec3<f32>(screen.x * 0.6, screen.y * 0.4, -1.0));
    // 相机在 +Z 看向 -Z，直接转世界
    let dir = dir_local;

    var q: ray_query;
    rayQueryInitialize(&q, tlas, RayDesc(0u, 0xFFu, 0.1, 100.0, u.camera_pos.xyz, dir));
    rayQueryProceed(&q);
    let hit = rayQueryGetCommittedIntersection(&q);

    var color = vec3<f32>(0.12, 0.18, 0.30); // 天空
    if (hit.kind != RAY_QUERY_INTERSECTION_NONE) {
        // 用重心坐标上色，证明 ray query 真的命中了三角形
        color = vec3<f32>(hit.barycentrics.x, hit.barycentrics.y,
                          1.0 - hit.barycentrics.x - hit.barycentrics.y);
    }
    textureStore(out_tex, vec2<i32>(gid.xy), vec4<f32>(color, 1.0));
}
