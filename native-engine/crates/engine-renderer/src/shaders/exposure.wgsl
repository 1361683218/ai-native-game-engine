// Eye Adaptation —— 按 UE5.6 PostProcessEyeAdaptation.usf 的 18% 中灰 + 对数域自适应
// 两个全屏 pass（输出都是 1x1 纹理，纯 GPU 无 CPU readback）：
//   fs_luminance: 对 HDR 场景做稀疏采样，输出平均 log2 亮度
//   fs_adapt:     读上一帧曝光 + 本帧亮度，18% 中灰目标 + 速度不对称的对数域适应

struct ExposureUniforms {
    params: vec4<f32>,  // x=manual_exposure, y=min_luminance, z=max_luminance, w=auto_enabled
    speeds: vec4<f32>,  // x=speed_up, y=speed_down, z=dt, w=bias
    texel: vec4<f32>,   // xy = 1/width, 1/height（稀疏采样的网格间距）
};

@group(0) @binding(0) var<uniform> u: ExposureUniforms;
@group(0) @binding(1) var linear_sampler: sampler;
@group(0) @binding(2) var scene_tex: texture_2d<f32>;
@group(0) @binding(3) var prev_exposure: texture_2d<f32>;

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
    out.uv = vec2<f32>(p.x * 0.5 + 0.5, 1.0 - (p.y * 0.5 + 0.5));
    return out;
}

// Pass 1: 稀疏采样 HDR → 平均 log2 亮度（UE 用直方图 percentile，这里简化为均匀采样均值）
// 1x1 输出，在 shader 里循环 16x16 网格 = 256 样本
@fragment
fn fs_luminance(_in: VertexOut) -> @location(0) vec4<f32> {
    var sum = 0.0;
    var count = 0.0;
    for (var y = 0; y < 16; y++) {
        for (var x = 0; x < 16; x++) {
            let uv = vec2<f32>((f32(x) + 0.5) / 16.0, (f32(y) + 0.5) / 16.0);
            let c = textureSampleLevel(scene_tex, linear_sampler, uv, 0.0).rgb;
            // Rec.709 亮度，max 防止 log(0)（UE BasicEyeAdaptationSetupPS :257 同理）
            let lum = max(dot(c, vec3<f32>(0.2126, 0.7152, 0.0722)), 1e-4);
            sum += log2(lum);
            count += 1.0;
        }
    }
    let avg_log = sum / max(count, 1.0);
    return vec4<f32>(avg_log, exp2(avg_log), 0.0, 1.0);
}

// Pass 2: 对数域时间自适应（UE ComputeEyeAdaptation :192）
// 返回 exposure scale（乘到 HDR 上再 tonemap）
@fragment
fn fs_adapt(_in: VertexOut) -> @location(0) vec4<f32> {
    if (u.params.w < 0.5) {
        // 自动曝光关闭 → 输出固定手动曝光（保证与旧行为一致）
        return vec4<f32>(u.params.x, 0.0, 0.0, 1.0);
    }

    let lum_data = textureLoad(scene_tex, vec2<i32>(0, 0), 0);
    let avg_luminance = lum_data.y;
    let clamped_lum = clamp(avg_luminance, u.params.y, u.params.z);

    // 中灰目标：UE 用 18%（物理 HDR 单位校准）；本引擎 HDR 是相对值，
    // 用 exposure_key（默认 0.4）让典型场景曝光 scale≈1，避免整体压暗
    let middle_gray = max(u.speeds.w, 0.01);
    let target_exposure = clamped_lum / middle_gray;
    // 上一帧曝光 scale → exposure（1/scale），UE :179
    let prev_scale = textureLoad(prev_exposure, vec2<i32>(0, 0), 0).x;
    let old_exposure = select(1.0 / max(u.params.x, 1e-4), 1.0 / max(prev_scale, 1e-4), prev_scale > 0.0);

    // 对数域适应（UE ComputeEyeAdaptation）：变亮/变暗速度不对称
    let log_target = log2(max(target_exposure, 1e-4));
    let log_old = log2(max(old_exposure, 1e-4));
    let log_diff = log_target - log_old;
    let speed = select(u.speeds.y, u.speeds.x, log_diff > 0.0); // 进亮处快、进暗处慢
    let factor = 1.0 - exp2(-u.speeds.z * speed);
    let log_adapted = log_old + log_diff * factor;
    let adapted_exposure = exp2(log_adapted);
    let exposure_scale = 1.0 / max(adapted_exposure, 1e-4);

    // r = 曝光 scale（composite 读），g = 平滑后的亮度（调试/诊断）
    return vec4<f32>(exposure_scale, clamp(avg_luminance, 0.0, 100.0), 0.0, 1.0);
}
