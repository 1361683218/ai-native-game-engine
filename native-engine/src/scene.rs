//! 场景数据模型 —— AI 通过写 JSON 来搭场景，不改 Rust 代码。
//! 这是"为 AI 而生"的关键：场景是数据，引擎是解释器。

use serde_json::Value;
use std::path::Path;

#[derive(Clone, Debug)]
pub struct Entity {
    #[allow(dead_code)] // 场景语义：AI 工具层按 id 引用实体
    pub id: String,
    pub shape: String,       // plane / cube / sphere
    pub position: [f32; 3],
    pub scale: [f32; 3],
    pub size: f32,           // plane 半边长
    pub radius: f32,         // sphere 半径
    pub color: [f32; 3],
    pub metallic: f32,
    pub roughness: f32,
    pub emissive: f32,       // 自发光强度（触发 bloom）
    pub spin: f32,           // 绕 Y 轴自转速度（0 = 静止）
    pub model: Option<String>, // glTF 模型路径（相对项目根）
    pub rotation: [f32; 3],   // 欧拉角（度），用于模型坐标系补偿
}

/// 点光源：position xyz + radius w；color rgb + intensity a（延迟渲染，最多 4 个）
#[derive(Clone, Debug)]
pub struct PointLight {
    pub position: [f32; 3],
    pub radius: f32,
    pub color: [f32; 3],
    pub intensity: f32,
}

#[derive(Clone, Debug)]
pub struct Scene {
    pub name: String,
    pub camera_distance: f32,
    pub camera_height: f32,
    pub camera_target_y: f32,
    pub camera_yaw: f32,  // 绕 Y 轴角度（度），演示运镜用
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
    pub point_lights: Vec<PointLight>,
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

impl Scene {
    pub fn load(path: &Path) -> Result<Self, String> {
        let text = std::fs::read_to_string(path)
            .map_err(|e| format!("读取场景 {} 失败: {}", path.display(), e))?;
        let root: Value = serde_json::from_str(&text)
            .map_err(|e| format!("解析场景 JSON 失败: {}", e))?;

        let camera = root.get("camera").cloned().unwrap_or(Value::Null);
        let light = root.get("light").cloned().unwrap_or(Value::Null);
        let fog = root.get("fog").cloned().unwrap_or(Value::Null);
        let post = root.get("post").cloned().unwrap_or(Value::Null);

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
                    color: f32_arr(e, "color", [0.8, 0.8, 0.8]),
                    metallic: f32_val(e, "metallic", 0.0),
                    roughness: f32_val(e, "roughness", 0.5),
                    emissive: f32_val(e, "emissive", 0.0),
                    spin: f32_val(e, "spin", 0.0),
                    model: e.get("model").and_then(Value::as_str).map(str::to_string),
                    rotation: f32_arr(e, "rotation", [0.0, 0.0, 0.0]),
                });
            }
        }

        Ok(Self {
            name: root.get("name").and_then(Value::as_str).unwrap_or("scene").to_string(),
            camera_distance: f32_val(&camera, "distance", 13.0),
            camera_height: f32_val(&camera, "height", 6.0),
            camera_target_y: f32_val(&camera, "target_y", 2.0),
            camera_yaw: f32_val(&camera, "yaw", 0.0),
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
            point_lights: root.get("lights").and_then(Value::as_array)
                .map(|arr| arr.iter().filter_map(|v| {
                    let pos = f32_arr(v, "position", [0.0; 3]);
                    let radius = f32_val(v, "radius", 8.0);
                    let color = f32_arr(v, "color", [1.0, 1.0, 1.0]);
                    let intensity = f32_val(v, "intensity", 5.0);
                    if radius <= 0.0 { return None; }
                    Some(PointLight { position: pos, radius, color, intensity })
                }).take(4).collect()).unwrap_or_default(),
            entities,
        })
    }
}
