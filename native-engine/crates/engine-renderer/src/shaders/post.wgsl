// 后处理链 —— 按 UE5.6 PostProcessing.cpp:440 的 EPass 顺序：
//   Bloom(亮度提取+模糊) → Tonemap → (FXAA 下一轮) → 输出
// 三个 entry point 共用一个全屏三角形顶点着色器。

struct PostUniforms {
    params: vec4<f32>,  // x=threshold, y=bloom_intensity, z=exposure, w=unused
    texel: vec4<f32>,   // xy = 1/width, 1/height（模糊步长）, zw=unused
    grade_a: vec4<f32>, // slope.rgb, saturation
    grade_b: vec4<f32>, // offset.rgb, contrast
    grade_c: vec4<f32>, // power.rgb, temperature
};

@group(0) @binding(0) var<uniform> u: PostUniforms;
@group(0) @binding(1) var linear_sampler: sampler;
@group(0) @binding(2) var src_tex: texture_2d<f32>;
@group(0) @binding(5) var lut_tex: texture_3d<f32>;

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

// Pass 1+2a 合并版：先算每个采样点的 soft-threshold 亮度，再做水平高斯。
// 数学上等价于 Bright → BlurH 两 pass（bright 逐像素独立，线性加权可交换），
// 省一次全屏 pass 切换（Metal 后端每次切换固定开销 2-3ms）。
fn bright_at(uv: vec2<f32>) -> vec3<f32> {
    let c = textureSample(src_tex, linear_sampler, uv).rgb;
    let luma = dot(c, vec3<f32>(0.2126, 0.7152, 0.0722));
    let knee = u.params.x * 0.5 + 1e-4;
    let soft = clamp(luma - u.params.x + knee, 0.0, 2.0 * knee);
    let contrib = max(soft * soft / (4.0 * knee + 1e-4), luma - u.params.x) / max(luma, 1e-4);
    return c * max(contrib, 0.0);
}

@fragment
fn fs_bright_blur_h(in: VertexOut) -> @location(0) vec4<f32> {
    let w = array<f32, 5>(0.227027, 0.1945946, 0.1216216, 0.054054, 0.016216);
    var sum = bright_at(in.uv) * w[0];
    for (var i = 1; i < 5; i++) {
        let off = vec2<f32>(f32(i) * u.texel.x * 3.0, 0.0);
        sum += bright_at(in.uv + off) * w[i];
        sum += bright_at(in.uv - off) * w[i];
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

// ── AgX Tonemapper（UE5 默认，对标 UE 的 Unreal-AgX-Tonemapper.usf / MIT）──
// 数值全部来自 Troy AgX OCIO config。用显式 dot 做矩阵乘，避免 HLSL/WGSL 主序歧义。
fn agx_inset(v: vec3<f32>) -> vec3<f32> {
    return vec3<f32>(
        dot(v, vec3<f32>( 0.842479062253094,  0.0423282422610123, 0.0423756549057051)),
        dot(v, vec3<f32>( 0.0784335999999992, 0.878468636469772,  0.0784336)),
        dot(v, vec3<f32>( 0.0792237451477643, 0.0791661274605434, 0.879142973793104)),
    );
}
fn agx_outset(v: vec3<f32>) -> vec3<f32> {
    return vec3<f32>(
        dot(v, vec3<f32>( 1.19687900512017,    -0.0528968517574562, -0.0529716355144438)),
        dot(v, vec3<f32>(-0.0980208811401368,  1.15190312990417,   -0.0980434501171241)),
        dot(v, vec3<f32>(-0.0990297440797205, -0.0989611768448433,  1.15107367264116)),
    );
}
// Sigmoid 多项式近似（mean error² 3.67e-6）
fn agx_contrast(x: vec3<f32>) -> vec3<f32> {
    let x2 = x * x;
    let x4 = x2 * x2;
    return 15.5 * x4 * x2 - 40.14 * x4 * x + 31.96 * x4
         - 6.868 * x2 * x + 0.4298 * x2 + 0.1191 * x - 0.00232;
}
fn agx_encode(linear: vec3<f32>) -> vec3<f32> {
    let v = agx_inset(max(linear, vec3<f32>(0.0)));
    // 用 AgX 默认 EV 范围（-12.47393 / +4.026069）：引擎的 auto_exposure 已把
    // 场景提到中灰附近，UE 那套"零曝光补偿"的 max_ev=0.526 会让我们过曝。
    // epsilon 防 log2(0) NaN。
    let ev = clamp(log2(max(v, vec3<f32>(1e-6))), vec3<f32>(-12.47393), vec3<f32>(4.026069));
    return agx_contrast((ev - vec3<f32>(-12.47393)) / vec3<f32>(4.026069 + 12.47393));
}
fn agx_look(v: vec3<f32>) -> vec3<f32> {
    var c = pow(max(v * u.grade_a.rgb + u.grade_b.rgb, vec3<f32>(0.0)), u.grade_c.rgb);
    // UE 预设：0=Default, 1=Golden, 2=Punchy（当场景未自定义 CDL 时套用）
    let look = u.texel.z;
    if (look > 1.5) {
        c = pow(c, vec3<f32>(1.35));
    } else if (look > 0.5) {
        c = c * vec3<f32>(1.0, 0.9, 0.5);
        c = pow(c, vec3<f32>(0.8));
    }
    let t = u.grade_c.w;
    if (t != 0.0) {
        c = c * vec3<f32>(1.0 + 0.25 * t, 1.0, 1.0 - 0.25 * t);
    }
    c = (c - vec3<f32>(0.5)) * u.grade_b.w + vec3<f32>(0.5);
    let luma = dot(c, vec3<f32>(0.2126, 0.7152, 0.0722));
    return clamp(vec3<f32>(luma) + u.grade_a.w * (c - vec3<f32>(luma)), vec3<f32>(0.0), vec3<f32>(1.0));
}
// AgX outset（AP1 → Rec709 gamut 变换）。
// UE 的 AgxEotf 还含 pow 2.2 把 display 值转 linear 供 sRGB target 硬件编码还原；
// 我们是非 sRGB 的 Rgba8 target，只需 display 值本身——故跳过 pow 2.2，
// 也跳过 composite 末尾的通用 gamma（AgX 输出已是 display-referred）。
fn agx_out_display(v: vec3<f32>) -> vec3<f32> {
    return clamp(agx_outset(v), vec3<f32>(0.0), vec3<f32>(1.0));
}

// Color Grading：对标 UE AgX Look 的 ASC CDL（slope/offset/power）+ 饱和度/对比度/色温。
// UE 在 tonemap 之后、gamma 之前的线性显示空间做分级——这里照搬到 ACES 之后。
fn color_grade(c: vec3<f32>) -> vec3<f32> {
    var v = pow(max(c * u.grade_a.rgb + u.grade_b.rgb, vec3<f32>(0.0)), u.grade_c.rgb);
    // 色温简化模型：>0 暖（提 R 压 B），<0 冷（压 R 提 B）
    let t = u.grade_c.w;
    if (t != 0.0) {
        v = v * vec3<f32>(1.0 + 0.25 * t, 1.0, 1.0 - 0.25 * t);
    }
    // 对比度（绕中灰 0.5）
    v = (v - vec3<f32>(0.5)) * u.grade_b.w + vec3<f32>(0.5);
    // 饱和度（Rec.709 luma）
    let luma = dot(v, vec3<f32>(0.2126, 0.7152, 0.0722));
    v = vec3<f32>(luma) + u.grade_a.w * (v - vec3<f32>(luma));
    return clamp(v, vec3<f32>(0.0), vec3<f32>(1.0));
}

@fragment
fn fs_composite(in: VertexOut) -> @location(0) vec4<f32> {
    let scene = textureSample(src_tex, linear_sampler, in.uv).rgb;
    // bloom_intensity=0 时跳过采样：renderer 会跳过整个 bloom pass 链，
    // 此时 bloom_tex 内容未定义——不采样既避免读到脏值，也省一次纹理读取。
    var bloom = vec3<f32>(0.0);
    if (u.params.y > 0.0) {
        bloom = textureSample(bloom_tex, linear_sampler, in.uv).rgb;
    }
    let exposure = textureLoad(exposure_tex, vec2<i32>(0, 0), 0).x;
    var color = scene + bloom * u.params.y;
    if (u.params.w > 0.5) {
        // AgX 路径：输出已是 display-referred，不再做 gamma
        color = agx_out_display(agx_look(agx_encode(color * exposure)));
    } else {
        // ACES 路径（存量默认）：ACES → color grading → gamma
        color = color_grade(aces_fitted(color * exposure));
        color = pow(color, vec3<f32>(1.0 / 2.2));
    }
    // 3D LUT Color Grading（对标 UE ColorGradingLUT）：在 display-referred LDR 空间查表，
    // 硬件三线性插值；texel.w = 混合强度（0 时直通，dummy LUT 不会被采样）
    let intensity = u.texel.w;
    if (intensity > 0.0) {
        let graded = textureSample(lut_tex, linear_sampler, clamp(color, vec3<f32>(0.0), vec3<f32>(1.0))).rgb;
        color = mix(color, graded, intensity);
    }
    return vec4<f32>(color, 1.0);
}
