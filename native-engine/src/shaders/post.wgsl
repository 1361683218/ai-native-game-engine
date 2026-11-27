// 后处理链 —— 按 UE5.6 PostProcessing.cpp:440 的 EPass 顺序：
//   Bloom(亮度提取+模糊) → Tonemap → (FXAA 下一轮) → 输出
// 三个 entry point 共用一个全屏三角形顶点着色器。

struct PostUniforms {
    params: vec4<f32>,  // x=threshold, y=bloom_intensity, z=exposure, w=unused
    texel: vec4<f32>,   // xy = 1/width, 1/height（模糊步长）
};

@group(0) @binding(0) var<uniform> u: PostUniforms;
@group(0) @binding(1) var linear_sampler: sampler;
@group(0) @binding(2) var src_tex: texture_2d<f32>;

struct VertexOut {
    @builtin(position) clip: vec4<f32>,
    @location(0) uv: vec2<f32>,
};

@vertex
fn vs_fullscreen(@builtin(vertex_index) vi: u32) -> VertexOut {
    let positions = array<vec2<f32>, 3>(
        vec2<f32>(-1.0, -1.0),
        vec2<f32>( 3.0, -1.0),
        vec2<f32>(-1.0,  3.0),
    );
    let p = positions[vi];
    var out: VertexOut;
    out.clip = vec4<f32>(p, 0.0, 1.0);
    // NDC [-1,1] → UV [0,1]，Y 翻转
    out.uv = vec2<f32>(p.x * 0.5 + 0.5, 1.0 - (p.y * 0.5 + 0.5));
    return out;
}

// Pass 1: 亮度提取（soft threshold，Filament bloom 的做法）
@fragment
fn fs_bright(in: VertexOut) -> @location(0) vec4<f32> {
    let c = textureSample(src_tex, linear_sampler, in.uv).rgb;
    let luma = dot(c, vec3<f32>(0.2126, 0.7152, 0.0722));
    let knee = u.params.x * 0.5 + 1e-4;
    let soft = clamp(luma - u.params.x + knee, 0.0, 2.0 * knee);
    let contrib = max(soft * soft / (4.0 * knee + 1e-4), luma - u.params.x) / max(luma, 1e-4);
    return vec4<f32>(c * max(contrib, 0.0), 1.0);
}

// Pass 2a: 水平高斯模糊（9-tap 分离式）
@fragment
fn fs_blur_h(in: VertexOut) -> @location(0) vec4<f32> {
    let w = array<f32, 5>(0.227027, 0.1945946, 0.1216216, 0.054054, 0.016216);
    var sum = textureSample(src_tex, linear_sampler, in.uv).rgb * w[0];
    for (var i = 1; i < 5; i++) {
        let off = vec2<f32>(f32(i) * u.texel.x * 3.0, 0.0);
        sum += textureSample(src_tex, linear_sampler, in.uv + off).rgb * w[i];
        sum += textureSample(src_tex, linear_sampler, in.uv - off).rgb * w[i];
    }
    return vec4<f32>(sum, 1.0);
}

// Pass 2b: 垂直高斯模糊
@fragment
fn fs_blur_v(in: VertexOut) -> @location(0) vec4<f32> {
    let w = array<f32, 5>(0.227027, 0.1945946, 0.1216216, 0.054054, 0.016216);
    var sum = textureSample(src_tex, linear_sampler, in.uv).rgb * w[0];
    for (var i = 1; i < 5; i++) {
        let off = vec2<f32>(0.0, f32(i) * u.texel.y * 3.0);
        sum += textureSample(src_tex, linear_sampler, in.uv + off).rgb * w[i];
        sum += textureSample(src_tex, linear_sampler, in.uv - off).rgb * w[i];
    }
    return vec4<f32>(sum, 1.0);
}

// Pass 3: 合成 + ACES tone mapping（Filament ToneMapper.cpp 源码公式）
// 需要第二个纹理绑定：bloom 结果
@group(0) @binding(3) var bloom_tex: texture_2d<f32>;
// Eye Adaptation：1x1 曝光纹理，r = 曝光 scale（自动曝光时由 exposure pass 更新）
@group(0) @binding(4) var exposure_tex: texture_2d<f32>;

fn aces_fitted(color: vec3<f32>) -> vec3<f32> {
    let a = 2.785085; let b = 0.107772; let c = 2.936045;
    let d = 0.887122; let e = 0.806889;
    let num = color * (a * color + vec3<f32>(b));
    let den = color * (c * color + vec3<f32>(d)) + vec3<f32>(e);
    return clamp(num / den, vec3<f32>(0.0), vec3<f32>(1.0));
}

@fragment
fn fs_composite(in: VertexOut) -> @location(0) vec4<f32> {
    let scene = textureSample(src_tex, linear_sampler, in.uv).rgb;
    let bloom = textureSample(bloom_tex, linear_sampler, in.uv).rgb;
    let exposure = textureLoad(exposure_tex, vec2<i32>(0, 0), 0).x;
    var color = scene + bloom * u.params.y;
    color = aces_fitted(color * exposure);
    color = pow(color, vec3<f32>(1.0 / 2.2));
    return vec4<f32>(color, 1.0);
}
