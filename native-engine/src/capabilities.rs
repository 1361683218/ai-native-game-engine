//! GPU 能力探测与平台适配策略。
//!
//! wgpu 负责统一 API（相当于 UE 的 RHI），但"这台机器能跑什么档位"是引擎自己的活。
//! 本模块读 adapter 的 backend / features / limits，输出结构化能力报告，
//! 并据此决定 quality tier 与特性开关——避免同一场景在不同平台行为不一致或崩溃。

use wgpu::{Adapter, Features};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum QualityTier {
    Low,
    Medium,
    High,
}

impl QualityTier {
    pub fn as_str(self) -> &'static str {
        match self { Self::Low => "low", Self::Medium => "medium", Self::High => "high" }
    }
}

#[derive(Debug, Clone)]
pub struct GpuCapabilities {
    pub backend: String,
    pub device_name: String,
    pub device_type: String,
    pub tier: QualityTier,
    pub max_texture_dimension: u32,
    pub max_storage_buffer_binding_size: u64,
    pub max_buffer_size: u64,
    pub max_bind_groups: u32,
    pub supports_timestamp: bool,
    pub supports_indirect: bool,
    pub supports_float32_filterable: bool,
    pub texture_array_layers: u32,
    pub gpu_driven: bool,
    pub gpu_texture_size: u32,
    /// 硬件光线查询（Metal RT / Vulkan RT）。实验特性，但 wgpu 30 + M 系列可用。
    pub supports_ray_query: bool,
}

impl GpuCapabilities {
    pub fn detect(adapter: &Adapter) -> Self {
        let info = adapter.get_info();
        let features = adapter.features();
        let limits = adapter.limits();
        let backend = info.backend.to_str().to_string();
        let device_name = if info.name.is_empty() { "unknown".to_string() } else { info.name.clone() };
        let device_type = format!("{:?}", info.device_type);
        let max_tex = limits.max_texture_dimension_2d;
        let max_storage = limits.max_storage_buffer_binding_size;

        // 档位判定：综合 backend、纹理上限、设备类型。
        // 这是启发式策略（不是硬规则）——核心目的是让低端机自动关掉昂贵特性。
        let tier = if info.device_type == wgpu::DeviceType::Cpu
            || backend == "gl" || backend == "webgl" || max_tex < 4096 {
            QualityTier::Low
        } else if max_storage < (1 << 20) || device_type.to_lowercase().contains("integrated") {
            QualityTier::Medium
        } else {
            QualityTier::High
        };

        // 特性开关：indirect draw / storage buffer 是 WebGPU core，恒可用；
        // 但 GPU-driven 的 texture array 尺寸、bucket 容量要按 limits 裁剪。
        let supports_timestamp = features.contains(Features::TIMESTAMP_QUERY);
        let supports_float32_filterable = features.contains(Features::FLOAT32_FILTERABLE);
        // 硬件光追探测：wgpu 30 暴露 EXPERIMENTAL_RAY_QUERY（Metal 走 MTLAccelerationStructure）。
        // 这是真·硬件光线查询，区别于引擎现有的 SSGI/SSR 屏幕空间近似。
        let supports_ray_query = features.contains(Features::EXPERIMENTAL_RAY_QUERY);
        let supports_indirect = true; // draw_indexed_indirect 在 core spec 中
        let gpu_driven = tier != QualityTier::Low && max_storage >= (1 << 20);
        let texture_array_layers = 16.min(limits.max_texture_array_layers);
        // texture array 尺寸按实际纹理上限裁剪（项目纹理是 1k）。
        // 不用 device_type 降级：M 系列虽是 integrated 但 16k 纹理上限完全吃得下 1k。
        let gpu_texture_size = if max_tex >= 2048 { 1024 } else { 256.min(max_tex) };

        Self {
            backend, device_name, device_type, tier,
            max_texture_dimension: max_tex,
            max_storage_buffer_binding_size: max_storage,
            max_buffer_size: limits.max_buffer_size,
            max_bind_groups: limits.max_bind_groups,
            supports_timestamp, supports_indirect, supports_float32_filterable,
            texture_array_layers, gpu_driven, gpu_texture_size,
            supports_ray_query,
        }
    }

    /// 请求 device 时实际启用的 features（只请求能用的，避免跨平台创建失败）
    pub fn device_features(&self) -> Features {
        let mut f = Features::empty();
        if self.supports_timestamp { f |= Features::TIMESTAMP_QUERY; }
        // 注意：EXPERIMENTAL_RAY_QUERY 虽被 adapter 报告支持，但 wgpu 30 要求 crate 开启
        // "experimental" cargo feature 才能请求；且要真正用还得建 BLAS/TLAS + 重写光照管线。
        // 在此之前不请求，否则 device 创建会报 ExperimentalFeaturesNotEnabled。
        f
    }

    pub fn to_json(&self) -> String {
        format!(
            "{{\"backend\":\"{}\",\"device\":\"{}\",\"device_type\":\"{}\",\"tier\":\"{}\",\
             \"max_texture_dimension\":{},\"max_storage_buffer_binding\":{},\"max_buffer_size\":{},\
             \"max_bind_groups\":{},\"timestamp\":{},\"indirect\":{},\"float32_filterable\":{},\
             \"texture_array_layers\":{},\"gpu_driven\":{},\"gpu_texture_size\":{},\"ray_query\":{}}}",
            esc(&self.backend), esc(&self.device_name), esc(&self.device_type), self.tier.as_str(),
            self.max_texture_dimension, self.max_storage_buffer_binding_size, self.max_buffer_size,
            self.max_bind_groups, self.supports_timestamp, self.supports_indirect,
            self.supports_float32_filterable, self.texture_array_layers,
            self.gpu_driven, self.gpu_texture_size, self.supports_ray_query,
        )
    }
}

fn esc(s: &str) -> String {
    s.replace('\\', "\\\\").replace('"', "\\\"")
}
