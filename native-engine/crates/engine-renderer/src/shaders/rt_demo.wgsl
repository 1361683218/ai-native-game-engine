// 硬件光追完整着色：真实面法线 + 硬阴影 + 一次反射 + 半球 GI + 距离雾。
// 全部基于 WGSL ray query（M4 Pro / Metal 硬件加速）。
enable wgpu_ray_query;

struct RTUniforms {
    camera_right: vec4<f32>,  // xyz=right, w=tanHalfFov*aspect
    camera_up: vec4<f32>,     // xyz=up, w=tanHalfFov
    camera_fwd: vec4<f32>,    // xyz=forward
    camera_pos: vec4<f32>,
    light_dir: vec4<f32>,     // 指向光源
    params: vec4<f32>,        // x=阴影最大距离, y=场景缩放
};

@group(0) @binding(0) var<uniform> u: RTUniforms;
@group(0) @binding(1) var tlas: acceleration_structure;
@group(0) @binding(2) var out_tex: texture_storage_2d<rgba8unorm, write>;
@group(0) @binding(3) var<storage, read> tri_verts: array<vec4<f32>>;   // 每三角形 3 个 vec4 (xyz=位置)
@group(0) @binding(4) var<storage, read> tri_normals: array<vec4<f32>>; // 每三角形 3 个 vec4 (xyz=法线)
@group(0) @binding(5) var<storage, read> geo_tri_base: array<u32>;         // 每个 geometry 的全局三角形基址
@group(0) @binding(6) var albedo_tex: texture_2d<f32>;
@group(0) @binding(7) var tex_sampler: sampler;

// 世界坐标三平面投影：贴图按固定世界尺度铺展，无 UV 依赖
fn triplanar(p: vec3<f32>, n: vec3<f32>, scale: f32) -> vec3<f32> {
    let w = pow(abs(n), vec3<f32>(4.0));
    let ws = w / max(w.x + w.y + w.z, 1e-5);
    let c1 = textureSampleLevel(albedo_tex, tex_sampler, p.zy * scale, 0.0).rgb;
    let c2 = textureSampleLevel(albedo_tex, tex_sampler, p.xz * scale, 0.0).rgb;
    let c3 = textureSampleLevel(albedo_tex, tex_sampler, p.xy * scale, 0.0).rgb;
    return c1 * ws.x + c2 * ws.y + c3 * ws.z;
}

const SUN_COLOR = vec3<f32>(1.0, 0.82, 0.58);
const SKY_TOP = vec3<f32>(0.10, 0.16, 0.30);
const SKY_HORIZON = vec3<f32>(0.42, 0.34, 0.32);
const FOG_COLOR = vec3<f32>(0.24, 0.22, 0.24);

fn sky(ray: vec3<f32>) -> vec3<f32> {
    let t = clamp(ray.y * 0.5 + 0.5, 0.0, 1.0);
    return mix(SKY_HORIZON, SKY_TOP, t);
}

// 面法线：BLAS 顶点顺序与索引缓冲一致，用全局三角形编号取三个顶点叉积。
// 不用顶点法线插值——Metal 的 barycentrics 对应 BLAS 内部顶点顺序，与 glTF 索引顺序不一定一致。
fn face_normal(geo: u32, prim: u32) -> vec3<f32> {
    let b = (geo_tri_base[geo] + prim) * 3u;
    let a = tri_verts[b].xyz;
    let p1 = tri_verts[b + 1u].xyz;
    let p2 = tri_verts[b + 2u].xyz;
    let n = cross(p1 - a, p2 - a);
    let l = length(n);
    if (l < 1e-6) { return vec3<f32>(0.0, 1.0, 0.0); }
    return n / l;
}

// 阴影射线：命中遮挡物返回 0，否则 1
fn shadow(origin: vec3<f32>, ldir: vec3<f32>, max_t: f32) -> f32 {
    var q: ray_query;
    rayQueryInitialize(&q, tlas, RayDesc(0u, 0xFFu, 0.5, max_t, origin, ldir));
    rayQueryProceed(&q);
    let hit = rayQueryGetCommittedIntersection(&q);
    return select(1.0, 0.0, hit.kind != RAY_QUERY_INTERSECTION_NONE);
}

// 任意射线查最近命中距离（用于反射/GI）
fn trace_dist(origin: vec3<f32>, dir: vec3<f32>, max_t: f32) -> f32 {
    var q: ray_query;
    rayQueryInitialize(&q, tlas, RayDesc(0u, 0xFFu, 0.5, max_t, origin, dir));
    rayQueryProceed(&q);
    let hit = rayQueryGetCommittedIntersection(&q);
    return select(max_t, hit.t, hit.kind != RAY_QUERY_INTERSECTION_NONE);
}

@compute @workgroup_size(8, 8)
fn cs_main(@builtin(global_invocation_id) gid: vec3<u32>) {
    let dims = textureDimensions(out_tex);
    if (gid.x >= dims.x || gid.y >= dims.y) { return; }
    let uv = (vec2<f32>(gid.xy) + 0.5) / vec2<f32>(dims);
    let screen = vec2<f32>(uv.x * 2.0 - 1.0, 1.0 - uv.y * 2.0);

    // 相机基向量构造射线（无矩阵，避免转置错误）
    let dir = normalize(u.camera_fwd.xyz
                      + u.camera_right.xyz * (screen.x * u.camera_right.w)
                      + u.camera_up.xyz * (screen.y * u.camera_up.w));
    let origin = u.camera_pos.xyz;

    var q: ray_query;
    rayQueryInitialize(&q, tlas, RayDesc(0u, 0xFFu, 0.5, 4000.0, origin, dir));
    rayQueryProceed(&q);
    let hit = rayQueryGetCommittedIntersection(&q);

    var color = sky(dir);
    if (hit.kind != RAY_QUERY_INTERSECTION_NONE) {
        let hp = origin + dir * hit.t;
        let n = face_normal(hit.geometry_index, hit.primitive_index);
        // 双面：法线朝向射线来源
        let N = select(n, -n, dot(n, dir) > 0.0);
        let L = u.light_dir.xyz;

        // 直接光：兰伯特 + 硬阴影（真 ray query 阴影）
        let ndl = max(dot(N, L), 0.0);
        let vis = shadow(hp + N * 1.2, L, u.params.x);
        let direct = SUN_COLOR * ndl * vis * 2.2;

        // 影视补光：从相机方向来的柔和填充光（UE 演示常用手法，室内不死黑）
        let fill_dir = normalize(u.camera_pos.xyz - hp);
        let fill_ndl = max(dot(N, fill_dir), 0.0);
        let fill = vec3<f32>(0.58, 0.65, 0.82) * fill_ndl * 0.72;

        // 一次反射：反射方向查天空或几何体（RT 反射）
        let refl = reflect(dir, N);
        let rd = trace_dist(hp + N * 1.5, refl, 800.0);
        var refl_col = sky(refl);
        if (rd < 799.0) {
            refl_col = mix(SKY_HORIZON, vec3<f32>(0.32, 0.29, 0.26), 0.6);
        }

        // 半球 GI：沿法线方向查一次，模拟间接光遮蔽
        let gi_dir = normalize(N + vec3<f32>(0.31, 0.57, 0.76));
        let gi_d = trace_dist(hp + N * 1.5, gi_dir, 300.0);
        let gi_occ = clamp(gi_d / 300.0, 0.0, 1.0);
        let gi = vec3<f32>(0.32, 0.35, 0.44) * (0.35 + 0.65 * gi_occ);

        // 真实石材贴图：三平面投影（每 8 世界单位重复一次）
        let texel = triplanar(hp, N, 0.05);
        let albedo = texel * vec3<f32>(1.5, 1.42, 1.32);

        color = albedo * (direct * 0.85 + fill + refl_col * 0.30 + gi);

        let fog = clamp(hit.t / 5000.0, 0.0, 0.18);
        color = mix(color, FOG_COLOR, fog);
        color = pow(color, vec3<f32>(0.90)); // 轻提暗部
    }
    textureStore(out_tex, vec2<i32>(gid.xy), vec4<f32>(color, 1.0));
}
