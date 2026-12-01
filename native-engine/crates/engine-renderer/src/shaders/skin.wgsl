// GPU 骨骼蒙皮 —— compute shader 逐顶点混合，替代 CPU skin_vertices + write_buffer。
// 关键技巧 1：结果直接写回原 vertex_buffer（加 STORAGE usage），
//             现有 gbuffer/shadow pipeline 完全不用改——最小侵入的 GPU 蒙皮接入方式。
// 关键技巧 2：顶点用 array<f32> 手动索引（每顶点 8 个 f32 = 32 bytes），
//             严格匹配 Rust #[repr(C)] Vertex 的紧密布局。
//             WGSL 的 vec3 在 storage 里是 16 字节对齐，直接 struct 会错位！

struct SkinParams {
    joint_count: u32,
    vertex_count: u32,
    pad0: u32,
    pad1: u32,
};

@group(0) @binding(0) var<uniform> sp: SkinParams;
@group(0) @binding(1) var<storage, read> rest_vertices: array<f32>;   // 每顶点 8 f32: pos[3] nrm[3] uv[2]
@group(0) @binding(2) var<storage, read> joints: array<vec4<u32>>;    // 每顶点 4 个 joint index
@group(0) @binding(3) var<storage, read> weights: array<vec4<f32>>;   // 每顶点 4 个权重
@group(0) @binding(4) var<storage, read> joint_mats: array<mat4x4<f32>>;
@group(0) @binding(5) var<storage, read_write> out_vertices: array<f32>;

@compute @workgroup_size(64)
fn cs_skin(@builtin(global_invocation_id) gid: vec3<u32>) {
    let i = gid.x;
    if (i >= sp.vertex_count) { return; }
    let base = i * 8u;
    let p = vec3<f32>(rest_vertices[base], rest_vertices[base + 1u], rest_vertices[base + 2u]);
    let n = vec3<f32>(rest_vertices[base + 3u], rest_vertices[base + 4u], rest_vertices[base + 5u]);
    let j4 = joints[i];
    let w4 = weights[i];
    var pos = vec3<f32>(0.0);
    var nrm = vec3<f32>(0.0);
    var total = 0.0;
    for (var k = 0u; k < 4u; k++) {
        let w = w4[k];
        if (w <= 1e-5) { continue; }
        let ji = j4[k];
        if (ji >= sp.joint_count) { continue; }
        let m = joint_mats[ji];
        pos += w * (m * vec4<f32>(p, 1.0)).xyz;
        nrm += w * (m * vec4<f32>(n, 0.0)).xyz;
        total += w;
    }
    if (total > 1e-5) {
        pos /= total;
        nrm /= total;
    } else {
        pos = p;
        nrm = n;
    }
    let nl = length(nrm);
    if (nl > 1e-6) { nrm /= nl; } else { nrm = vec3<f32>(0.0, 1.0, 0.0); }
    out_vertices[base] = pos.x;
    out_vertices[base + 1u] = pos.y;
    out_vertices[base + 2u] = pos.z;
    out_vertices[base + 3u] = nrm.x;
    out_vertices[base + 4u] = nrm.y;
    out_vertices[base + 5u] = nrm.z;
    out_vertices[base + 6u] = rest_vertices[base + 6u];
    out_vertices[base + 7u] = rest_vertices[base + 7u];
}
