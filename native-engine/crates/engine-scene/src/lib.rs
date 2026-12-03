//! 场景数据模型 —— AI 通过写 JSON 来搭场景，不改 Rust 代码。
//! 这是"为 AI 而生"的关键：场景是数据，引擎是解释器。

use serde_json::{json, Value};
use std::path::Path;

#[derive(Clone, Debug)]
pub struct Entity {
    #[allow(dead_code)] // 场景语义：AI 工具层按 id 引用实体
    pub id: String,
    pub shape: String,       // plane / cube / sphere
    pub position: [f32; 3],
    pub scale: [f32; 3],
    pub size: f32,           // plane 半边长
    pub radius: f32,         // sphere / cylinder / cone 半径
    pub height: f32,         // cylinder / cone 高度（默认 2）
    pub color: [f32; 3],
    pub metallic: f32,
    pub roughness: f32,
    pub emissive: f32,       // 自发光强度（触发 bloom）
    pub spin: f32,           // 绕 Y 轴自转速度（0 = 静止）
    pub model: Option<String>, // glTF 模型路径（相对项目根）
    pub rotation: [f32; 3],   // 欧拉角（度），用于模型坐标系补偿
    // 模块化资产拼装：只取指定 primitive，并可选忽略资产自带的"展示布局"节点平移
    pub primitive: Option<usize>,
    pub ignore_node_transform: bool,
    // 程序化几何可贴外部纹理（路径相对项目根），如地面铺石砖
    pub texture: Option<String>,
    /// v6.3 参数化材质配方：op(4种图案) × hue1 × hue2(各12档色相) 编码成一个整数。
    /// 0=无配方；否则 code = op*144 + hue1*12 + hue2 + 1。
    /// 与 material/pattern 互斥，recipe 优先。编码在 scene JSON 解析时完成。
    pub recipe: u32,
    /// v5.5 程序化图案：不依赖外部资产也能给几何加材质纹理。
    /// 0=无 / 1=棋盘 / 2=条纹 / 3=噪点；pattern_scale=世界坐标下的重复密度。
    pub pattern: u32,
    pub pattern_scale: f32,
    /// v5.6 语义材质预设：一个名字出完整材质（颜色+纹理+粗糙度），AI 不用猜参数。
    /// 0=无 / 1=marble / 2=brick / 3=wood / 4=terrazzo。与 pattern 互斥，优先 material。
    pub material: u32,
    // glTF 骨骼动画：指定动画名（如 Fox 的 "Run"）；未指定用第一个
    pub animation: Option<String>,
    pub animation_speed: f32,
    /// v6.2 动画混合树：animation_blend_to 指定第二动画名，animation_blend 是它的权重
    /// (0=完全用 animation，1=完全用 blend_to)。两段各自按自身时长循环。
    /// 例：animation="Walk", animation_blend_to="Run", animation_blend=0.5 → 走跑各半。
    /// AI 可在 _update 里逐帧改 animation_blend 实现速度驱动混合。None=单动画零开销。
    pub animation_blend_to: Option<String>,
    pub animation_blend: f32,
    // 玻璃材质：>0 启用屏幕空间折射（值=厚度权重），GBufferC.a 透传给 Glass pass
    pub glass: f32,
}

/// 点光源：position xyz + radius w；color rgb + intensity a（延迟渲染，最多 4 个）
#[derive(Clone, Debug)]
pub struct PointLight {
    pub position: [f32; 3],
    pub radius: f32,
    pub color: [f32; 3],
    pub intensity: f32,
}

/// v4.5 贴花（UE DecalRendering 缩小版）：世界空间 box 投影，在 Lighting 里混入 albedo。
/// center/half 定义盒子，normal 是投影主轴（贴花贴在法线方向相反的面），
/// fade 控制边缘软化；color+intensity 决定叠加色。无 decal 时零开销。
#[derive(Clone, Debug)]
pub struct Decal {
    pub center: [f32; 3],
    pub half: [f32; 3],
    pub normal: [f32; 3],
    pub color: [f32; 3],
    pub intensity: f32,
    pub fade: f32,
}

/// 粒子发射器：确定性 CPU 模拟（粒子相位由 id hash 固定），因此离屏逐帧渲染
/// 与窗口实时渲染看到的是同一套粒子，不依赖累积帧状态。
#[derive(Clone, Debug)]
pub struct ParticleEmitter {
    #[allow(dead_code)] // 场景语义：AI 工具层按 id 引用发射器
    pub id: String,
    pub position: [f32; 3],
    pub count: u32,          // 同时存活粒子数
    pub lifetime: f32,       // 单个粒子寿命（秒）
    pub speed: f32,          // 初速度（m/s）
    pub speed_var: f32,      // 速度随机幅度 0..1
    pub direction: [f32; 3], // 平均发射方向
    pub spread: f32,         // 锥角半角（度），0=平行射流
    pub gravity: f32,        // 竖直加速度（负=下落）
    pub wind: [f32; 3],      // 恒定风（m/s²）
    pub size: f32,           // 初始 billboard 尺寸（世界单位）
    pub size_end: f32,       // 消亡时尺寸
    pub color: [f32; 3],     // 初始 HDR 颜色
    pub color_end: [f32; 3], // 消亡时颜色
    pub intensity: f32,
    pub kind: u32,           // 0=soft 1=ember 2=smoke 3=star
    pub turbulence: f32,     // 正弦扰动幅度
}

/// 程序化天空配置：日夜循环 + 大气渐变 + 云层 + 星空。
/// procedural=false 时完全走原来的 sky_horizon/sky_zenith，存量场景零影响。
#[derive(Clone, Debug)]
pub struct SkyConfig {
    pub procedural: bool,
    pub time_of_day: f32,    // 0..24 小时
    pub cycle_speed: f32,    // 小时/秒；0=静止，>0 随时间推进（演示日夜流逝）
    pub cloud_cover: f32,    // 0..1
    pub cloud_speed: f32,    // 云层漂移速度
    pub star_intensity: f32,
    pub turbidity: f32,      // 大气浑浊度：影响晨昏暖色范围
}

/// 天空/光照在某一时刻的求解结果。方向光与太阳盘共用 sun_dir，保证一致。
#[derive(Clone, Debug)]
pub struct SkyState {
    pub time_of_day: f32,
    pub elevation: f32,      // sin(太阳高度角)，-1..1
    pub day_factor: f32,     // 0=夜 1=昼
    pub sunset: f32,         // 地平线附近暖色权重
    pub sun_dir: [f32; 3],   // 指向太阳（夜晚用于月亮反向）
    pub light_dir: [f32; 3], // 实际方向光（夜晚用月光方向）
    pub light_color: [f32; 3],
    pub light_intensity: f32,
    pub sun_disc: f32,
    pub fog_color: [f32; 3], // 与程序化天空地平线对齐，避免雾/天空硬边
}

impl SkyConfig {
    /// 按渲染时间求天空状态。公式独立于 shader，Rust 端负责光照一致性，
    /// shader 只负责把同一组参数画成像素。
    pub fn evaluate(&self, time: f32) -> SkyState {
        let mut tod = (self.time_of_day + time * self.cycle_speed).rem_euclid(24.0);
        if tod < 0.0 { tod += 24.0; }
        // 6:00 日出(elev=0)，12:00 正午(1)，18:00 日落(0)，0:00 午夜(-1)
        let elevation = ((tod - 6.0) / 12.0 * std::f32::consts::PI).sin();
        let azimuth = (tod - 6.0) / 24.0 * std::f32::consts::TAU;
        let (sa, ca) = (azimuth.sin(), azimuth.cos());
        let sun_dir = [ca * elevation.cos(), elevation, sa * elevation.cos()];
        let smoothstep = |a: f32, b: f32, x: f32| {
            let t = ((x - a) / (b - a)).clamp(0.0, 1.0);
            t * t * (3.0 - 2.0 * t)
        };
        let day = smoothstep(-0.12, 0.25, elevation);
        let sunset = (-elevation * elevation / (0.22 * self.turbidity.max(0.3)).powi(2)).exp();
        // 夜晚光强已经很低，此时方向切到月亮（太阳反向），视觉上无跳变
        let light_dir = if day > 0.02 {
            sun_dir
        } else {
            [-sun_dir[0], -sun_dir[1], -sun_dir[2]]
        };
        let mix3 = |a: [f32; 3], b: [f32; 3], t: f32| -> [f32; 3] {
            [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]
        };
        let light_color = mix3(
            mix3([0.45, 0.60, 0.95], [1.0, 0.93, 0.84], day),
            [1.0, 0.50, 0.25], sunset * 0.7,
        );
        let light_intensity = (0.5 + 3.7 * day) * (1.0 - sunset * 0.25);
        let sun_disc = 2.0 * day + sunset * 1.5;
        // 雾色必须与天空地平线同色，否则地面被雾染色而天空保持原色 → 硬边
        let fog_color = mix3(
            mix3([0.03, 0.05, 0.10], [0.62, 0.76, 0.88], day),
            [0.95, 0.52, 0.32], sunset * 0.8,
        );
        SkyState {
            time_of_day: tod, elevation, day_factor: day, sunset, sun_dir, light_dir,
            light_color, light_intensity, sun_disc, fog_color,
        }
    }
}

/// 运镜关键帧：t∈[0,1]，其余为相机通道；easing 对齐 UE Sequencer
/// （cubic=RCIM_Cubic+Auto 切线，smooth=零切线，linear=RCIM_Linear，hold=RCIM_Constant）
#[derive(Clone, Debug)]
pub struct CameraKey {
    pub t: f32,
    pub yaw: f32,
    pub distance: f32,
    pub height: f32,
    pub target_y: f32,
    pub fov: f32,
    pub easing: String,
    /// 自由相机通道：全部关键帧都带 position+look_at 时启用绝对坐标运镜
    /// （巨构俯冲/穿越/拉升），否则走旧 yaw/distance 轨道，存量场景零影响。
    pub position: Option<[f32; 3]>,
    pub look_at: Option<[f32; 3]>,
}

/// v8.0 HUD 条目：AI 用 hud_text/hud_bar 写入，renderer 在 composite 后叠加。
/// 可选能力——scene 没有 hud 字段时为空，渲染零开销。
#[derive(Clone, Debug)]
pub struct HudItem {
    pub id: String,
    pub text: String,
    pub x: f32,
    pub y: f32,
    pub scale: f32,
    pub color: [f32; 3],
    pub bg: bool,
}

#[derive(Clone, Debug)]
pub struct Scene {
    pub name: String,
    /// v8.0 HUD：默认空（不写就没有，零开销零回归）
    pub hud: Vec<HudItem>,
    pub camera_distance: f32,
    pub camera_height: f32,
    pub camera_target_y: f32,
    pub camera_yaw: f32,  // 绕 Y 轴角度（度），演示运镜用
    /// v1.2 运行时自由相机：VM 写 camera.position / camera.look_at 后，
    /// Camera::from_scene_at 最高优先级用它（覆盖 camera.path 轨道）。None=用旧逻辑。
    pub runtime_eye: Option<[f32; 3]>,
    pub runtime_target: Option<[f32; 3]>,
    pub camera_path: Vec<CameraKey>, // 数据化运镜；有值时 Camera::from_scene_at 按 time 求值
    pub camera_path_duration: f32,
    pub camera_path_loop: bool,
    /// 投影远裁剪面。默认 100（存量场景零影响）；巨构场景设 3000+ 避免远景被裁。
    pub camera_far: f32,
    /// 投影近裁剪面。默认 0.1；巨构远距+近景共存时调大抑制深度抖动。
    pub camera_near: f32,
    /// 阴影正交范围上限。默认 120（存量零影响）；巨构场景调大避免巨物阴影被截断。
    pub shadow_extent_max: f32,
    pub fov: f32,
    pub orbit_speed: f32,
    pub light_dir: [f32; 3],
    pub light_color: [f32; 3],
    pub light_intensity: f32,
    pub sun_disc: f32,
    pub fog_color: [f32; 3],
    pub fog_density: f32,
    // 体积雾：高度衰减、散射 g、inscatter 强度、起雾距离、最大距离、步数
    pub fog_height_falloff: f32,
    pub fog_scatter_g: f32,
    pub fog_inscatter: f32,
    pub fog_start: f32,
    pub fog_max_distance: f32,
    pub fog_steps: u32,
    // 景深：enabled 或 focus_distance>0 开启；aperture 控制虚化强度
    // HDRI 环境贴图（equirectangular PNG，相对项目根）；为空则用内置默认
    pub env_map: Option<String>,
    pub env_intensity: f32,
    pub dof_enabled: bool,
    pub dof_focus_distance: f32,
    pub dof_aperture: f32,
    pub dof_max_coc: f32,
    // 天空/环境色（可配置氛围；默认原世界）
    pub sky_horizon: [f32; 3],
    pub sky_zenith: [f32; 3],
    pub ambient_sky: [f32; 3],
    pub ambient_ground: [f32; 3],
    pub bloom_threshold: f32,
    pub bloom_intensity: f32,
    pub exposure: f32,
    // Color Grading（对标 UE AgX Look 的 ASC CDL）：默认恒等，存量场景零影响
    pub color_slope: [f32; 3],
    pub color_offset: [f32; 3],
    pub color_power: [f32; 3],
    pub color_saturation: f32,
    pub color_contrast: f32,
    pub color_temperature: f32,
    // FXAA：后处理抗锯齿（tonemap 之后，LDR 空间）。默认关闭，开启需额外一个 LDR pass
    pub fxaa_enabled: bool,
    // Tonemapper：0=ACES（引擎默认，存量场景不变），1=AgX（UE5 默认）
    pub tone_mapper: u8,
    // AgX Look：0=Default, 1=Golden, 2=Punchy（UE AgX 预设）
    pub agx_look: u8,
    // Contact Shadows（UE5 屏幕空间接触阴影）：默认关闭，补足 shadow map 近距离细节
    pub contact_shadow_enabled: bool,
    pub contact_shadow_length: f32,    // 射线长度（世界单位，UE 典型 0.1~0.5m）
    pub contact_shadow_steps: u32,     // ray march 步数
    pub contact_shadow_strength: f32,  // 遮挡强度 0~1
    // 3D LUT Color Grading：Adobe .cube 路径 + 混合强度（0=关闭）
    pub lut_file: Option<String>,
    pub lut_intensity: f32,
    // HZB 调试可视化：把金字塔 mip2 显示为灰度（诊断用，默认关闭）
    pub hzb_debug: bool,
    // v4.0 硬件光追阴影诊断：把 ray query 命中结果显示成灰度覆盖层（默认关闭）。
    // 注意这是可视化验证，不替换 Lighting 的 shadow map。
    pub rt_shadow_debug: bool,
    // 视锥剔除：默认开启，只影响提交哪些 mesh，不改变可见像素
    pub frustum_culling: bool,
    // GPU-driven 实例化（compute 剔除 + indirect draw）：默认开启，可关闭做对照
    pub gpu_driven: bool,
    // GPU 骨骼蒙皮（compute）：默认开启，可关闭走 CPU 蒙皮做对照
    pub gpu_skinning: bool,
    // glTF 多 submesh 按材质合批：默认开启，可关闭对照
    pub merge_submeshes: bool,
    // HZB 遮挡剔除：默认开启（GPU-driven 时用上一帧 HZB 剔除被遮挡实例），可关闭对照
    pub occlusion_culling: bool,
    // PCSS 软阴影：按遮挡物距离自适应半影，默认关闭（保基线）
    pub soft_shadow: bool,
    // CSM 级联阴影（texture_2d_array），默认关闭（保基线）
    pub csm_enabled: bool,
    // SSAO：强度 0=关闭；半径（世界单位）；距离淡出斜率
    pub ao_intensity: f32,
    pub ao_radius: f32,
    pub ao_fade: f32,
    pub taa_enabled: bool,
    // Eye Adaptation：自动曝光（默认开），亮度范围 clamp，进亮/进暗速度不对称
    pub auto_exposure: bool,
    pub exposure_min: f32,
    pub exposure_max: f32,
    pub exposure_speed_up: f32,
    pub exposure_speed_down: f32,
    pub exposure_key: f32,  // 中灰目标亮度（UE 用 0.18，相对 HDR 场景用更高值）
    // SSR：强度 0=关闭，最大粗糙度阈值，起始步长，深度比较容差，最大反射距离
    pub ssr_intensity: f32,
    pub ssr_max_roughness: f32,
    pub ssr_step: f32,
    pub ssr_thickness: f32,
    pub ssr_max_distance: f32,
    // SSGI：屏幕空间全局光照（intensity=间接光强度, 0=关闭；distance=射线距离, step=步长, thickness=命中容差）
    pub ssgi_intensity: f32,
    pub ssgi_distance: f32,
    pub ssgi_step: f32,
    pub ssgi_thickness: f32,
    pub ssgi_denoise: u32,
    // Glass：屏幕空间折射（ior=折射率, dispersion=色散强度, blur=磨砂半径, thickness=偏移距离）
    pub glass_ior: f32,
    pub glass_dispersion: f32,
    pub glass_blur: f32,
    pub glass_thickness: f32,
    // 程序化天空 + 日夜循环
    pub sky: SkyConfig,
    // 粒子发射器：0 个时不创建粒子 buffer/pass（渲染链直通）
    pub particles: Vec<ParticleEmitter>,
    pub particle_intensity: f32,
    /// 后处理链执行顺序（SRP 缩小版）。空=默认顺序；非空=按此数组执行。
    /// 合法名字：ssr / ssgi / glass / fog / motion_blur / dof。
    /// TAA 是链尾历史累积阶段，不参与重排——用 taa_enabled 控制。
    /// 没列出的 pass 不执行——AI 可通过重排/删项编排管线，不必改 Rust。
    pub pass_order: Vec<String>,
    // 运动模糊：默认关闭。dt=视频帧间隔，离屏逐帧渲染时用 time-dt 重建上一帧相机
    pub motion_blur_enabled: bool,
    pub motion_blur_intensity: f32,
    pub motion_blur_samples: u32,
    pub motion_blur_dt: f32,
    pub point_lights: Vec<PointLight>,
    /// v4.5 贴花：scene JSON 顶层 `decals` 数组，最多 32 个。
    pub decals: Vec<Decal>,
    pub entities: Vec<Entity>,
}

fn f32_arr(v: &Value, key: &str, default: [f32; 3]) -> [f32; 3] {
    match v.get(key).and_then(Value::as_array) {
        Some(a) if a.len() >= 3 => [
            a[0].as_f64().unwrap_or(0.0) as f32,
            a[1].as_f64().unwrap_or(0.0) as f32,
            a[2].as_f64().unwrap_or(0.0) as f32,
        ],
        _ => default,
    }
}

fn f32_val(v: &Value, key: &str, default: f32) -> f32 {
    v.get(key).and_then(Value::as_f64).map(|x| x as f32).unwrap_or(default)
}

/// 可选三维通道：字段缺失返回 None（区别于 f32_arr 的默认值）。
/// 用于自由相机 position/look_at —— 只有全部关键帧都提供时才切到自由模式。
fn vec3_val(v: &Value, key: &str) -> Option<[f32; 3]> {
    let a = v.get(key)?.as_array()?;
    if a.len() < 3 { return None; }
    Some([
        a[0].as_f64()? as f32,
        a[1].as_f64()? as f32,
        a[2].as_f64()? as f32,
    ])
}

/// v5.0 组件展开：实体上的 `components` 数组 → 场景级 particles / lights。
///
/// 每个组件形如 {"type": "emitter"|"light", ...参数}。
/// - emitter：参数同顶层 particle emitter；缺省 position 继承宿主实体
/// - light：参数同顶层 light；缺省 position 继承宿主实体
/// 返回 None 表示场景没有组件（调用方零拷贝）。
///
/// 这是"真组件"而非死元数据：展开后渲染器读的顶层数组里就有它，画面会变。
fn expand_components(root: &Value) -> Option<Value> {
    let entities = root.get("entities")?.as_array()?;
    let mut additions: Vec<(String, Value)> = Vec::new(); // ("particles"/"lights", 条目)
    let mut has_components = false;
    for e in entities {
        let Some(comps) = e.get("components").and_then(Value::as_array) else { continue };
        let owner_pos = e.get("position").cloned().unwrap_or_else(|| json!([0.0, 0.0, 0.0]));
        for c in comps {
            let Some(kind) = c.get("type").and_then(Value::as_str) else { continue };
            let mut item = c.clone();
            if let Some(obj) = item.as_object_mut() {
                obj.remove("type");
                // 位置缺省继承宿主：组件挂在实体上就该跟着实体走
                obj.entry("position").or_insert_with(|| owner_pos.clone());
            }
            match kind {
                "emitter" => additions.push(("particles".into(), item)),
                "light" => additions.push(("lights".into(), item)),
                _ => {} // 未知组件类型：忽略（反射工具会报出来）
            }
            has_components = true;
        }
    }
    if !has_components { return None; }
    let mut out = root.clone();
    let obj = out.as_object_mut()?;
    for (bucket, item) in additions {
        let arr = obj.entry(bucket).or_insert_with(|| json!([]));
        if let Some(a) = arr.as_array_mut() { a.push(item); }
    }
    Some(out)
}

impl Scene {
    pub fn load(path: &Path) -> Result<Self, String> {
        let text = std::fs::read_to_string(path)
            .map_err(|e| format!("读取场景 {} 失败: {}", path.display(), e))?;
        let root: Value = serde_json::from_str(&text)
            .map_err(|e| format!("解析场景 JSON 失败: {}", e))?;
        Self::from_value(&root)
    }

    /// 从已解析的 JSON Value 构造 Scene —— VM/编译器直接用，不必写临时文件
    pub fn from_value(root: &Value) -> Result<Self, String> {
        // v5.0 组件系统：把实体上声明的 components 展开成场景级 particles/lights。
        // 渲染器仍读顶层数组（零改动），但组件随实体走——挂上就真生效，不是死元数据。
        // 无组件时零拷贝，直接用原 root。
        let expanded = expand_components(root);
        let root = expanded.as_ref().unwrap_or(root);
        let camera = root.get("camera").cloned().unwrap_or(Value::Null);
        let light = root.get("light").cloned().unwrap_or(Value::Null);
        let fog = root.get("fog").cloned().unwrap_or(Value::Null);
        let post = root.get("post").cloned().unwrap_or(Value::Null);
        let sky_root = root.get("sky").cloned().unwrap_or(Value::Null);

        let mut entities = Vec::new();
        if let Some(arr) = root.get("entities").and_then(Value::as_array) {
            for e in arr {
                entities.push(Entity {
                    id: e.get("id").and_then(Value::as_str).unwrap_or("unnamed").to_string(),
                    shape: e.get("shape").and_then(Value::as_str).unwrap_or("cube").to_string(),
                    position: f32_arr(e, "position", [0.0, 0.0, 0.0]),
                    scale: f32_arr(e, "scale", [1.0, 1.0, 1.0]),
                    size: f32_val(e, "size", 10.0),
                    radius: f32_val(e, "radius", 0.8),
                    height: f32_val(e, "height", 2.0),
                    color: f32_arr(e, "color", [0.8, 0.8, 0.8]),
                    metallic: f32_val(e, "metallic", 0.0),
                    roughness: f32_val(e, "roughness", 0.5),
                    emissive: f32_val(e, "emissive", 0.0),
                    spin: f32_val(e, "spin", 0.0),
                    model: e.get("model").and_then(Value::as_str).map(str::to_string),
                    rotation: f32_arr(e, "rotation", [0.0, 0.0, 0.0]),
                    primitive: e.get("primitive").and_then(Value::as_u64).map(|x| x as usize),
                    ignore_node_transform: e.get("ignore_node_transform")
                        .and_then(Value::as_bool).unwrap_or(false),
                    texture: e.get("texture").and_then(Value::as_str).map(str::to_string),
                    // 程序化图案：字符串名转枚举码，未知值回落 0（无图案）
                    pattern: match e.get("pattern").and_then(Value::as_str).unwrap_or("") {
                        "checker" => 1, "stripe" => 2, "noise" => 3, _ => 0,
                    },
                    // v6.3 参数化材质配方：op 名 + 两个色相(0-11档) → 一个整数码
                    recipe: match e.get("recipe").and_then(Value::as_str).unwrap_or("") {
                        "noise" | "stripe" | "gradient" | "cells" => {
                            let op = match e.get("recipe").and_then(Value::as_str).unwrap_or("") {
                                "noise" => 0u32, "stripe" => 1, "gradient" => 2, _ => 3,
                            };
                            let h1 = (f32_val(e, "recipe_hue1", 0.0) / 30.0).round() as u32 % 12;
                            let h2 = (f32_val(e, "recipe_hue2", 180.0) / 30.0).round() as u32 % 12;
                            op * 144 + h1 * 12 + h2 + 1
                        }
                        _ => 0,
                    },
                    pattern_scale: f32_val(e, "pattern_scale", 1.0).max(0.01),
                    // 语义材质预设：marble/brick/wood/terrazzo → 1..4
                    material: match e.get("material").and_then(Value::as_str).unwrap_or("") {
                        "marble" => 1, "brick" => 2, "wood" => 3, "terrazzo" => 4, _ => 0,
                    },
                    animation: e.get("animation").and_then(Value::as_str).map(str::to_string),
                    animation_speed: e.get("animation_speed").and_then(Value::as_f64).unwrap_or(1.0) as f32,
                    animation_blend_to: e.get("animation_blend_to")
                        .and_then(Value::as_str).map(str::to_string),
                    animation_blend: e.get("animation_blend").and_then(Value::as_f64)
                        .unwrap_or(0.0).clamp(0.0, 1.0) as f32,
                    glass: f32_val(e, "glass", 0.0),
                });
            }
        }

        // 粒子发射器：场景级数据源，引擎按 time 确定性求值（无累积状态）
        let mut particles = Vec::new();
        if let Some(arr) = root.get("particles").and_then(Value::as_array) {
            for p in arr {
                let count = p.get("count").and_then(Value::as_u64).unwrap_or(128) as u32;
                if count == 0 { continue; }
                particles.push(ParticleEmitter {
                    id: p.get("id").and_then(Value::as_str).unwrap_or("emitter").to_string(),
                    position: f32_arr(p, "position", [0.0, 0.0, 0.0]),
                    count,
                    lifetime: f32_val(p, "lifetime", 2.0).max(0.05),
                    speed: f32_val(p, "speed", 1.0),
                    speed_var: f32_val(p, "speed_var", 0.3).clamp(0.0, 1.0),
                    direction: f32_arr(p, "direction", [0.0, 1.0, 0.0]),
                    spread: f32_val(p, "spread", 25.0),
                    gravity: f32_val(p, "gravity", 0.0),
                    wind: f32_arr(p, "wind", [0.0, 0.0, 0.0]),
                    size: f32_val(p, "size", 0.12).max(0.001),
                    size_end: f32_val(p, "size_end", 0.04).max(0.001),
                    color: f32_arr(p, "color", [1.0, 0.8, 0.4]),
                    color_end: f32_arr(p, "color_end", [0.4, 0.1, 0.02]),
                    intensity: f32_val(p, "intensity", 1.0),
                    kind: p.get("kind").and_then(Value::as_u64).unwrap_or(0) as u32,
                    turbulence: f32_val(p, "turbulence", 0.0),
                });
            }
        }

        // 数据化运镜：把关键帧读进来并归一化 t 到 [0,1]（Python 工具层已归一化，这里兜底）
        let mut camera_path: Vec<CameraKey> = Vec::new();
        if let Some(arr) = camera.get("path").and_then(Value::as_array) {
            for (i, k) in arr.iter().enumerate() {
                camera_path.push(CameraKey {
                    t: f32_val(k, "t", i as f32 / arr.len().saturating_sub(1).max(1) as f32),
                    yaw: f32_val(k, "yaw", 0.0),
                    distance: f32_val(k, "distance", 10.0),
                    height: f32_val(k, "height", 2.0),
                    target_y: f32_val(k, "target_y", 1.5),
                    fov: f32_val(k, "fov", 45.0),
                    easing: k.get("easing").and_then(Value::as_str)
                        .unwrap_or("cubic").to_string(),
                    position: vec3_val(k, "position"),
                    look_at: vec3_val(k, "look_at"),
                });
            }
            camera_path.sort_by(|a, b| a.t.partial_cmp(&b.t).unwrap_or(std::cmp::Ordering::Equal));
            if camera_path.len() >= 2 {
                let t0 = camera_path[0].t;
                let span = (camera_path[camera_path.len() - 1].t - t0).max(1e-6);
                for k in &mut camera_path {
                    k.t = (k.t - t0) / span;
                }
            }
        }

        Ok(Self {
            name: root.get("name").and_then(Value::as_str).unwrap_or("scene").to_string(),
            hud: root.get("hud").and_then(Value::as_array).map(|arr| arr.iter().filter_map(|h| {
                Some(HudItem {
                    id: h.get("id")?.as_str()?.to_string(),
                    text: h.get("text")?.as_str()?.to_string(),
                    x: h.get("x").and_then(Value::as_f64).unwrap_or(0.02) as f32,
                    y: h.get("y").and_then(Value::as_f64).unwrap_or(0.04) as f32,
                    scale: h.get("scale").and_then(Value::as_f64).unwrap_or(2.0) as f32,
                    color: {
                        let c = h.get("color").and_then(Value::as_array);
                        [c.and_then(|a| a.get(0)).and_then(Value::as_f64).unwrap_or(1.0) as f32,
                         c.and_then(|a| a.get(1)).and_then(Value::as_f64).unwrap_or(1.0) as f32,
                         c.and_then(|a| a.get(2)).and_then(Value::as_f64).unwrap_or(1.0) as f32]
                    },
                    bg: h.get("bg").and_then(Value::as_bool).unwrap_or(true),
                })
            }).collect()).unwrap_or_default(),
            camera_distance: f32_val(&camera, "distance", 13.0),
            camera_height: f32_val(&camera, "height", 6.0),
            camera_target_y: f32_val(&camera, "target_y", 2.0),
            camera_yaw: f32_val(&camera, "yaw", 0.0),
            // v1.2 运行时自由相机：VM 写入的绝对位置/朝向（覆盖编译期 camera.path）
            runtime_eye: camera.get("position").and_then(|v| v.as_array()).and_then(|a| {
                if a.len() >= 3 { Some([a[0].as_f64()? as f32, a[1].as_f64()? as f32, a[2].as_f64()? as f32]) } else { None }
            }),
            runtime_target: camera.get("look_at").and_then(|v| v.as_array()).and_then(|a| {
                if a.len() >= 3 { Some([a[0].as_f64()? as f32, a[1].as_f64()? as f32, a[2].as_f64()? as f32]) } else { None }
            }),
            camera_path,
            camera_path_duration: f32_val(&camera, "path_duration", 3.0).max(0.001),
            camera_path_loop: camera.get("path_loop").and_then(Value::as_bool).unwrap_or(false),
            camera_far: f32_val(&camera, "far", 100.0).max(10.0),
            camera_near: f32_val(&camera, "near", 0.1).max(0.01),
            shadow_extent_max: f32_val(&camera, "shadow_extent", 120.0).max(10.0),
            fov: f32_val(&camera, "fov", 50.0),
            orbit_speed: f32_val(&camera, "orbit_speed", 0.0),
            light_dir: f32_arr(&light, "direction", [0.5, 0.85, 0.3]),
            light_color: f32_arr(&light, "color", [1.0, 0.93, 0.84]),
            light_intensity: f32_val(&light, "intensity", 4.2),
            sun_disc: f32_val(&light, "sun_disc", 1.8),
            fog_color: f32_arr(&fog, "color", [0.68, 0.77, 0.84]),
            fog_density: f32_val(&fog, "density", 0.018),
            fog_height_falloff: f32_val(&fog, "height_falloff", 0.08),
            fog_scatter_g: f32_val(&fog, "scatter_g", 0.4),
            fog_inscatter: f32_val(&fog, "inscatter", 1.0),
            fog_start: f32_val(&fog, "start", 1.0),
            fog_max_distance: f32_val(&fog, "max_distance", 60.0),
            fog_steps: fog.get("steps").and_then(Value::as_u64).unwrap_or(16) as u32,
            env_map: root.get("env_map").and_then(Value::as_str).map(str::to_string),
            env_intensity: root.get("env_intensity").and_then(Value::as_f64).unwrap_or(1.0) as f32,
            dof_enabled: post.get("dof_enabled").and_then(Value::as_bool).unwrap_or(false),
            dof_focus_distance: f32_val(&post, "dof_focus_distance", 12.0),
            dof_aperture: f32_val(&post, "dof_aperture", 8.0),
            dof_max_coc: f32_val(&post, "dof_max_coc", 12.0),
            sky_horizon: f32_arr(&post, "sky_horizon", [0.72, 0.80, 0.86]),
            sky_zenith: f32_arr(&post, "sky_zenith", [0.16, 0.34, 0.60]),
            ambient_sky: f32_arr(&post, "ambient_sky", [0.45, 0.58, 0.72]),
            ambient_ground: f32_arr(&post, "ambient_ground", [0.18, 0.15, 0.12]),
            bloom_threshold: f32_val(&post, "bloom_threshold", 0.7),
            bloom_intensity: f32_val(&post, "bloom_intensity", 0.9),
            exposure: f32_val(&post, "exposure", 1.0),
            color_slope: f32_arr(&post, "color_slope", [1.0, 1.0, 1.0]),
            color_offset: f32_arr(&post, "color_offset", [0.0, 0.0, 0.0]),
            color_power: f32_arr(&post, "color_power", [1.0, 1.0, 1.0]),
            color_saturation: f32_val(&post, "color_saturation", 1.0),
            color_contrast: f32_val(&post, "color_contrast", 1.0),
            color_temperature: f32_val(&post, "color_temperature", 0.0),
            fxaa_enabled: post.get("fxaa_enabled").and_then(Value::as_bool).unwrap_or(false),
            tone_mapper: match post.get("tone_mapper").and_then(Value::as_str).unwrap_or("aces") {
                "agx" | "AgX" | "agx2" => 1,
                _ => 0,
            },
            agx_look: match post.get("agx_look").and_then(Value::as_str).unwrap_or("default") {
                "golden" => 1,
                "punchy" => 2,
                _ => 0,
            },
            contact_shadow_enabled: post.get("contact_shadow_enabled").and_then(Value::as_bool).unwrap_or(false),
            contact_shadow_length: f32_val(&post, "contact_shadow_length", 0.5),
            contact_shadow_steps: post.get("contact_shadow_steps").and_then(Value::as_u64).unwrap_or(12) as u32,
            contact_shadow_strength: f32_val(&post, "contact_shadow_strength", 0.8),
            lut_file: post.get("lut_file").and_then(Value::as_str).map(|s| s.to_string()),
            lut_intensity: f32_val(&post, "lut_intensity", 1.0),
            hzb_debug: post.get("hzb_debug").and_then(Value::as_bool).unwrap_or(false),
            rt_shadow_debug: post.get("rt_shadow_debug").and_then(Value::as_bool).unwrap_or(false),
            frustum_culling: post.get("frustum_culling").and_then(Value::as_bool).unwrap_or(true),
            gpu_driven: post.get("gpu_driven").and_then(Value::as_bool).unwrap_or(true),
            gpu_skinning: post.get("gpu_skinning").and_then(Value::as_bool).unwrap_or(true),
            merge_submeshes: post.get("merge_submeshes").and_then(Value::as_bool).unwrap_or(true),
            occlusion_culling: post.get("occlusion_culling").and_then(Value::as_bool).unwrap_or(true),
            soft_shadow: post.get("soft_shadow").and_then(Value::as_bool).unwrap_or(false),
            csm_enabled: post.get("csm_enabled").and_then(Value::as_bool).unwrap_or(false),
            ao_intensity: f32_val(&post, "ao_intensity", 1.0),
            ao_radius: f32_val(&post, "ao_radius", 3.5),
            ao_fade: f32_val(&post, "ao_fade", 0.01),
            taa_enabled: post.get("taa_enabled").and_then(Value::as_bool).unwrap_or(true),
            auto_exposure: post.get("auto_exposure").and_then(Value::as_bool).unwrap_or(true),
            exposure_min: f32_val(&post, "exposure_min", 0.01),
            exposure_max: f32_val(&post, "exposure_max", 8.0),
            exposure_speed_up: f32_val(&post, "exposure_speed_up", 3.0),
            exposure_speed_down: f32_val(&post, "exposure_speed_down", 1.0),
            exposure_key: f32_val(&post, "exposure_key", 0.4),
            ssr_intensity: f32_val(&post, "ssr_intensity", 0.0),
            ssr_max_roughness: f32_val(&post, "ssr_max_roughness", 0.5),
            ssr_step: f32_val(&post, "ssr_step", 0.35),
            ssr_thickness: f32_val(&post, "ssr_thickness", 0.3),
            ssr_max_distance: f32_val(&post, "ssr_max_distance", 30.0),
            ssgi_intensity: f32_val(&post, "ssgi_intensity", 0.0),
            ssgi_distance: f32_val(&post, "ssgi_distance", 14.0),
            ssgi_step: f32_val(&post, "ssgi_step", 0.35),
            ssgi_thickness: f32_val(&post, "ssgi_thickness", 0.55),
            ssgi_denoise: post.get("ssgi_denoise").and_then(Value::as_u64).unwrap_or(2) as u32,
            glass_ior: f32_val(&post, "glass_ior", 1.45),
            glass_dispersion: f32_val(&post, "glass_dispersion", 0.06),
            glass_blur: f32_val(&post, "glass_blur", 3.0),
            glass_thickness: f32_val(&post, "glass_thickness", 0.55),
            sky: SkyConfig {
                procedural: sky_root.get("procedural").and_then(Value::as_bool).unwrap_or(false),
                time_of_day: f32_val(&sky_root, "time_of_day", 12.0),
                cycle_speed: f32_val(&sky_root, "cycle_speed", 0.0),
                cloud_cover: f32_val(&sky_root, "cloud_cover", 0.35).clamp(0.0, 1.0),
                cloud_speed: f32_val(&sky_root, "cloud_speed", 0.4),
                star_intensity: f32_val(&sky_root, "star_intensity", 1.0),
                turbidity: f32_val(&sky_root, "turbidity", 1.0),
            },
            particles,
            particle_intensity: f32_val(&post, "particle_intensity", 1.0),
            pass_order: post.get("pass_order").and_then(Value::as_array)
                .map(|a| a.iter().filter_map(|v| v.as_str().map(str::to_string)).collect())
                .unwrap_or_default(),
            motion_blur_enabled: post.get("motion_blur_enabled")
                .and_then(Value::as_bool).unwrap_or(false),
            motion_blur_intensity: f32_val(&post, "motion_blur_intensity", 0.55),
            motion_blur_samples: post.get("motion_blur_samples")
                .and_then(Value::as_u64).unwrap_or(12) as u32,
            motion_blur_dt: f32_val(&camera, "motion_blur_dt", 1.0 / 24.0),
            point_lights: root.get("lights").and_then(Value::as_array)
                .map(|arr| arr.iter().filter_map(|v| {
                    let pos = f32_arr(v, "position", [0.0; 3]);
                    let radius = f32_val(v, "radius", 8.0);
                    let color = f32_arr(v, "color", [1.0, 1.0, 1.0]);
                    let intensity = f32_val(v, "intensity", 5.0);
                    if radius <= 0.0 { return None; }
                    Some(PointLight { position: pos, radius, color, intensity })
                }).collect()).unwrap_or_default(),
            decals: root.get("decals").and_then(Value::as_array)
                .map(|arr| arr.iter().take(32).filter_map(|v| {
                    let center = f32_arr(v, "center", [0.0; 3]);
                    let half = f32_arr(v, "half", [1.0; 3]);
                    let normal = f32_arr(v, "normal", [0.0, 1.0, 0.0]);
                    let color = f32_arr(v, "color", [1.0, 1.0, 1.0]);
                    let intensity = f32_val(v, "intensity", 1.0);
                    let fade = f32_val(v, "fade", 0.15);
                    if half.iter().any(|&h| h <= 0.0) { return None; }
                    Some(Decal { center, half, normal, color, intensity, fade })
                }).collect()).unwrap_or_default(),
            entities,
        })
    }

    /// 把运行时 VM 的输出同步到已有 Scene —— 只改值、不改结构。
    /// 实体数量/形状由编译期决定（GPU mesh 已烘好），这里只更新 position/color 等可变字段，
    /// 所以不用重建 GPU 资源。这是 _update(dt) 接入渲染的桥。
    pub fn apply_runtime(&mut self, root: &Value) {
        let cam = root.get("camera");
        if let Some(c) = cam {
            if let Some(v) = c.get("distance").and_then(Value::as_f64) { self.camera_distance = v as f32; }
            if let Some(v) = c.get("height").and_then(Value::as_f64) { self.camera_height = v as f32; }
            if let Some(v) = c.get("target_y").and_then(Value::as_f64) { self.camera_target_y = v as f32; }
            if let Some(v) = c.get("yaw").and_then(Value::as_f64) { self.camera_yaw = v as f32; }
        }
        if let Some(f) = root.get("fog") {
            if let Some(v) = f.get("density").and_then(Value::as_f64) { self.fog_density = v as f32; }
            if let Some(a) = f.get("color").and_then(Value::as_array) {
                self.fog_color = f32_arr(f, "color", self.fog_color);
                let _ = a;
            }
        }
        if let Some(s) = root.get("sky") {
            if let Some(v) = s.get("time_of_day").and_then(Value::as_f64) { self.sky.time_of_day = v as f32; }
        }
        if let Some(l) = root.get("light") {
            if let Some(v) = l.get("intensity").and_then(Value::as_f64) { self.light_intensity = v as f32; }
        }
        // 实体：按 id 匹配，只更新已存在的实体（按 id 匹配，不改数量）
        if let Some(arr) = root.get("entities").and_then(Value::as_array) {
            for e_json in arr {
                let id = match e_json.get("id").and_then(Value::as_str) { Some(x) => x, None => continue };
                if let Some(e) = self.entities.iter_mut().find(|x| x.id == id) {
                    if e_json.get("position").is_some() { e.position = f32_arr(e_json, "position", e.position); }
                    if e_json.get("color").is_some() { e.color = f32_arr(e_json, "color", e.color); }
                    if e_json.get("scale").is_some() { e.scale = f32_arr(e_json, "scale", e.scale); }
                    if e_json.get("rotation").is_some() { e.rotation = f32_arr(e_json, "rotation", e.rotation); }
                    if let Some(v) = e_json.get("spin").and_then(Value::as_f64) { e.spin = v as f32; }
                }
            }
        }
    }

    /// 按 time 采样运镜轨道，返回 (yaw°, distance, height, target_y, fov)。
    /// 无轨道返回 None。插值与 tools/camera_path.py 保持一致：
    /// cubic = 自动切线三次 Hermite（UE 默认），smooth = 零切线，linear / hold。
    pub fn sample_camera_path(&self, time: f32) -> Option<(f32, f32, f32, f32, f32)> {
        let keys = &self.camera_path;
        if keys.len() < 2 { return None; }
        let mut u = time / self.camera_path_duration;
        if self.camera_path_loop { u = u.rem_euclid(1.0); }
        let u = u.clamp(0.0, 1.0);
        let mut idx = 0usize;
        for i in 0..keys.len() - 1 {
            if u <= keys[i + 1].t { idx = i; break; }
            idx = i;
        }
        let a = &keys[idx];
        let b = &keys[(idx + 1).min(keys.len() - 1)];
        let dt = (b.t - a.t).max(1e-5);
        let x = ((u - a.t) / dt).clamp(0.0, 1.0);
        let ch = |k: &CameraKey, name: &str| match name {
            "yaw" => k.yaw, "distance" => k.distance, "height" => k.height,
            "target_y" => k.target_y, _ => k.fov,
        };
        let tangent = |i: usize, name: &str| -> f32 {
            let n = keys.len();
            if i == 0 { return (ch(&keys[1], name) - ch(&keys[0], name)) / (keys[1].t - keys[0].t).max(1e-5); }
            if i == n - 1 { return (ch(&keys[n-1], name) - ch(&keys[n-2], name)) / (keys[n-1].t - keys[n-2].t).max(1e-5); }
            let (p, c, q) = (ch(&keys[i-1], name), ch(&keys[i], name), ch(&keys[i+1], name));
            if (c > p && c > q) || (c < p && c < q) { return 0.0; } // UE ClampTangent：极值压平
            let dp = (c - p) / (keys[i].t - keys[i-1].t).max(1e-5);
            let dq = (q - c) / (keys[i+1].t - keys[i].t).max(1e-5);
            if dp * dq <= 0.0 { 0.0 } else { 2.0 * dp * dq / (dp + dq) }
        };
        let hermite = |p0: f32, m0: f32, p1: f32, m1: f32, x: f32, dt: f32| -> f32 {
            let (x2, x3) = (x * x, x * x * x);
            (2.0*x3 - 3.0*x2 + 1.0) * p0 + (x3 - 2.0*x2 + x) * dt * m0
                + (-2.0*x3 + 3.0*x2) * p1 + (x3 - x2) * dt * m1
        };
        let mut out = [0.0f32; 5];
        for (j, name) in ["yaw", "distance", "height", "target_y", "fov"].iter().enumerate() {
            let (p0, p1) = (ch(a, name), ch(b, name));
            out[j] = match a.easing.as_str() {
                "hold" => p0,
                "linear" => p0 + (p1 - p0) * x,
                "smooth" => p0 + (p1 - p0) * (x * x * (3.0 - 2.0 * x)),
                _ => hermite(p0, tangent(idx, name), p1, tangent(idx + 1, name), x, dt),
            };
        }
        Some((out[0], out[1], out[2], out[3], out[4]))
    }

    /// 自由相机轨道：全部关键帧都带 position+look_at 时启用，返回 (eye, target, fov)。
    /// 与 sample_camera_path 共用同一套 Hermite/easing 数学，只是通道从球坐标换成绝对坐标。
    /// 巨构场景需要俯冲/穿越/拉升这类不能简化成「绕一个点转」的镜头。
    pub fn sample_free_camera_path(&self, time: f32) -> Option<([f32; 3], [f32; 3], f32)> {
        let keys = &self.camera_path;
        if keys.len() < 2 { return None; }
        if keys.iter().any(|k| k.position.is_none() || k.look_at.is_none()) { return None; }
        let mut u = time / self.camera_path_duration;
        if self.camera_path_loop { u = u.rem_euclid(1.0); }
        let u = u.clamp(0.0, 1.0);
        let mut idx = 0usize;
        for i in 0..keys.len() - 1 {
            if u <= keys[i + 1].t { idx = i; break; }
            idx = i;
        }
        let a = &keys[idx];
        let b = &keys[(idx + 1).min(keys.len() - 1)];
        let dt = (b.t - a.t).max(1e-5);
        let x = ((u - a.t) / dt).clamp(0.0, 1.0);
        // 每个标量通道用同一个采样器：向量按分量拆开
        let sample = |slot: usize, comp: usize| -> f32 {
            let value = |k: &CameraKey| -> f32 {
                match slot {
                    0 => k.position.unwrap()[comp],
                    1 => k.look_at.unwrap()[comp],
                    _ => k.fov,
                }
            };
            let tangent = |i: usize| -> f32 {
                let n = keys.len();
                if i == 0 { return (value(&keys[1]) - value(&keys[0])) / (keys[1].t - keys[0].t).max(1e-5); }
                if i == n - 1 { return (value(&keys[n-1]) - value(&keys[n-2])) / (keys[n-1].t - keys[n-2].t).max(1e-5); }
                let (p, c, q) = (value(&keys[i-1]), value(&keys[i]), value(&keys[i+1]));
                if (c > p && c > q) || (c < p && c < q) { return 0.0; }
                let dp = (c - p) / (keys[i].t - keys[i-1].t).max(1e-5);
                let dq = (q - c) / (keys[i+1].t - keys[i].t).max(1e-5);
                if dp * dq <= 0.0 { 0.0 } else { 2.0 * dp * dq / (dp + dq) }
            };
            let (p0, p1) = (value(a), value(b));
            match a.easing.as_str() {
                "hold" => p0,
                "linear" => p0 + (p1 - p0) * x,
                "smooth" => p0 + (p1 - p0) * (x * x * (3.0 - 2.0 * x)),
                _ => {
                    let x2 = x * x; let x3 = x2 * x;
                    (2.0*x3 - 3.0*x2 + 1.0) * p0 + (x3 - 2.0*x2 + x) * dt * tangent(idx)
                        + (-2.0*x3 + 3.0*x2) * p1 + (x3 - x2) * dt * tangent(idx + 1)
                }
            }
        };
        let eye = [sample(0, 0), sample(0, 1), sample(0, 2)];
        let target = [sample(1, 0), sample(1, 1), sample(1, 2)];
        Some((eye, target, sample(2, 0)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sky(hour: f32) -> SkyConfig {
        SkyConfig {
            procedural: true, time_of_day: hour, cycle_speed: 0.0,
            cloud_cover: 0.4, cloud_speed: 0.4, star_intensity: 1.0, turbidity: 1.0,
        }
    }

    #[test]
    fn procedural_sky_sun_and_moon_directions() {
        let noon = sky(12.0).evaluate(0.0);
        assert!(noon.elevation > 0.9, "正午太阳应接近天顶");
        assert!(noon.day_factor > 0.9);
        assert!(noon.sun_dir[1] > 0.9);
        assert_eq!(noon.light_dir, noon.sun_dir);

        let midnight = sky(0.0).evaluate(0.0);
        assert!(midnight.elevation < -0.9, "午夜太阳应在地平线下");
        assert!(midnight.day_factor < 0.01);
        assert!(midnight.sun_dir[1] < -0.9);
        assert!(midnight.light_dir[1] > 0.9, "夜晚方向光应来自月亮（太阳反向）");
    }

    #[test]
    fn procedural_sky_sunset_warms_light_and_fog() {
        let dusk = sky(18.0).evaluate(0.0);
        assert!(dusk.sunset > 0.5, "日落应有暖色权重");
        assert!(dusk.light_color[0] > dusk.light_color[2], "日落光偏暖");
        assert!(dusk.fog_color[0] > dusk.fog_color[2], "雾色应与暖色天空对齐");
    }

    #[test]
    fn procedural_sky_cycle_advances_with_time() {
        let mut s = sky(12.0);
        s.cycle_speed = 12.0; // 每秒 12 小时 → 0.5 秒日落
        let t = s.evaluate(0.5);
        assert!((t.time_of_day - 18.0).abs() < 1e-4);
        assert!(t.elevation.abs() < 0.05, "18:00 太阳应在地平线");
    }

    #[test]
    fn scene_defaults_keep_legacy_sky() {
        let s = Scene::load(&Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap().join("scenes/demo.json")).expect("加载 demo 场景");
        assert!(!s.sky.procedural, "未声明时程序化天空必须默认关闭");
        assert!(s.particles.is_empty(), "未声明时不应有粒子");
    }

    #[test]
    fn v12_runtime_camera_from_value() {
        // VM 写进 JSON 的 camera.position/look_at 必须被 Scene 读到（渲染同源）
        let j = serde_json::json!({
            "name": "rt-cam",
            "camera": {"position": [1.0, 2.0, 3.0], "look_at": [4.0, 5.0, 6.0], "fov": 70.0}
        });
        let s = Scene::from_value(&j).expect("解析运行时相机");
        assert_eq!(s.runtime_eye, Some([1.0, 2.0, 3.0]));
        assert_eq!(s.runtime_target, Some([4.0, 5.0, 6.0]));
        assert_eq!(s.fov, 70.0);
    }

    #[test]
    fn v40_rt_shadow_debug_default_off_and_parseable() {
        // v4.0 硬件 RT 诊断开关：默认关（存量零回归），显式 true 能解析。
        let s = Scene::load(&Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap().join("scenes/demo.json")).expect("加载 demo");
        assert!(!s.rt_shadow_debug, "存量场景不应默认开 RT 诊断");
        let j = serde_json::json!({"name": "rt", "post": {"rt_shadow_debug": true}});
        let s2 = Scene::from_value(&j).expect("解析 RT 开关");
        assert!(s2.rt_shadow_debug, "显式 true 应解析");
    }

    #[test]
    fn v12_runtime_camera_absent_is_none() {
        // 存量场景没有 position/look_at → None（零回归，走旧轨道相机）
        let s = Scene::load(&Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().parent().unwrap().join("scenes/demo.json")).expect("加载 demo");
        assert!(s.runtime_eye.is_none(), "存量场景不应有运行时相机");
        assert!(s.runtime_target.is_none());
    }
}
