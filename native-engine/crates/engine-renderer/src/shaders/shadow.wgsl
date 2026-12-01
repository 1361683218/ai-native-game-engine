// 阴影深度 Pass —— 从光源视角把场景深度写进 shadow map。
// 对应 UE DeferredShadingRenderer.cpp 的 ShadowDepths 阶段。
// 只有 vertex stage，fragment 留空（depth-only pipeline）。
// Uniform 布局与主 pass 完全一致，CPU 端在 shadow slot 里把 view_proj 换成光源 VP。

struct Uniforms {
    view_proj: mat4x4<f32>,
    model: mat4x4<f32>,
    normal_matrix: mat4x4<f32>,
    camera_pos: vec4<f32>,
    light_dir: vec4<f32>,
    light_color: vec4<f32>,
    albedo: vec4<f32>,
    params: vec4<f32>,
    light_view_proj: mat4x4<f32>,
    fog_params: vec4<f32>,
    sun_params: vec4<f32>,
};

@group(0) @binding(0) var<uniform> u: Uniforms;

struct VertexIn {
    @location(0) position: vec3<f32>,
    @location(1) normal: vec3<f32>,
};

@vertex
fn vs_main(in: VertexIn) -> @builtin(position) vec4<f32> {
    let world = u.model * vec4<f32>(in.position, 1.0);
    return u.view_proj * world;
}
