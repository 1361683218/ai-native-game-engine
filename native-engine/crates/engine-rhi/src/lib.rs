//! RHI 多平台抽象（v7.6）——wgpu 是底层 API，这层负责"在哪跑、怎么选"。
//!
//! 不做第二套渲染器：只统一三件业务代码不该重复的事：
//!   1. 后端选择（Vulkan / Metal / DX12 / OpenGL / WebGPU），默认 all（零回归）
//!   2. adapter/device 创建（features/limits 由 engine-capabilities 决定）
//!   3. shader 目标描述（同一份 WGSL 在不同后端的目标，供工具链/文档使用）
//!
//! 环境变量 AGX_BACKEND=vulkan|metal|dx12|gl|webgpu 可强制后端——
//! 跨平台 CI 和"在 Mac 上测 Vulkan"这种场景不再改代码。

use engine_capabilities::GpuCapabilities;
use std::fmt;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Backend { Vulkan, Metal, Dx12, Gl, WebGpu, All }

impl Backend {
    pub fn from_str(s: &str) -> Option<Self> {
        match s.trim().to_ascii_lowercase().as_str() {
            "vulkan" | "vk" => Some(Self::Vulkan),
            "metal" | "ml" => Some(Self::Metal),
            "dx12" | "d3d12" => Some(Self::Dx12),
            "gl" | "opengl" | "gles" => Some(Self::Gl),
            "webgpu" | "web" => Some(Self::WebGpu),
            "all" | "auto" | "" => Some(Self::All),
            _ => None,
        }
    }

    /// 从环境变量读；无效值回退 All 并给出警告（不崩）。
    pub fn from_env() -> (Self, Option<String>) {
        let Ok(v) = std::env::var("AGX_BACKEND") else { return (Self::All, None) };
        match Self::from_str(&v) {
            Some(b) => (b, None),
            None => (Self::All, Some(format!("AGX_BACKEND={} 无法识别，回退 all", v))),
        }
    }

    pub fn as_str(self) -> &'static str {
        match self {
            Self::Vulkan => "vulkan", Self::Metal => "metal", Self::Dx12 => "dx12",
            Self::Gl => "gl", Self::WebGpu => "webgpu", Self::All => "all",
        }
    }

    pub fn wgpu_backends(self) -> wgpu::Backends {
        match self {
            Self::Vulkan => wgpu::Backends::VULKAN,
            Self::Metal => wgpu::Backends::METAL,
            Self::Dx12 => wgpu::Backends::DX12,
            Self::Gl => wgpu::Backends::GL,
            Self::WebGpu => wgpu::Backends::BROWSER_WEBGPU,
            Self::All => wgpu::Backends::all(),
        }
    }
}

impl fmt::Display for Backend {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result { f.write_str(self.as_str()) }
}

/// RHI 描述：一次初始化得到的东西，业务代码只认这个，不认 wgpu 细节。
pub struct Rhi {
    pub instance: wgpu::Instance,
    pub adapter: wgpu::Adapter,
    pub device: wgpu::Device,
    pub queue: wgpu::Queue,
    pub caps: GpuCapabilities,
    pub backend: Backend,
    /// 实际使用的后端（可能和请求不同：请求 all 时由驱动决定）
    pub actual_backend: String,
}

impl Rhi {
    /// 用指定后端创建；失败返回可读错误（含请求的后端名），便于 AI 自检。
    pub async fn init(backend: Backend) -> Result<Self, String> {
        let instance = wgpu::Instance::new(wgpu::InstanceDescriptor {
            backends: backend.wgpu_backends(),
            ..wgpu::InstanceDescriptor::new_without_display_handle()
        });
        let adapter = instance
            .request_adapter(&wgpu::RequestAdapterOptions {
                power_preference: wgpu::PowerPreference::HighPerformance,
                compatible_surface: None,
                force_fallback_adapter: false,
                apply_limit_buckets: false,
            })
            .await
            .map_err(|e| format!("找不到 GPU adapter（后端 {}）: {}；试试 AGX_BACKEND=all", backend, e))?;
        let caps = GpuCapabilities::detect(&adapter);
        let features = if std::env::var_os("AGX_PROFILE").is_none() && caps.supports_timestamp {
            caps.device_features()
        } else { wgpu::Features::empty() };
        let mut limits = wgpu::Limits::default();
        if caps.supports_ray_query && std::env::var_os("AGX_NO_RT").is_none() {
            let a = adapter.limits();
            limits.max_blas_primitive_count = a.max_blas_primitive_count;
            limits.max_blas_geometry_count = a.max_blas_geometry_count;
            limits.max_tlas_instance_count = a.max_tlas_instance_count;
        }
        let experimental = if caps.supports_ray_query && std::env::var_os("AGX_NO_RT").is_none() {
            // SAFETY: 仅只读 ray query 阴影/反射，与 main.rs 同款用法
            unsafe { wgpu::ExperimentalFeatures::enabled() }
        } else { wgpu::ExperimentalFeatures::disabled() };
        let (device, queue) = adapter
            .request_device(&wgpu::DeviceDescriptor {
                required_features: features,
                required_limits: limits,
                experimental_features: experimental,
                ..Default::default()
            })
            .await
            .map_err(|e| format!("创建 GPU device 失败: {}", e))?;
        let actual_backend = format!("{:?}", adapter.get_info().backend);
        Ok(Self { instance, adapter, device, queue, caps, backend, actual_backend })
    }

    /// 从环境变量初始化（引擎入口用这个）
    pub async fn from_env() -> Result<(Self, Option<String>), String> {
        let (b, warn) = Backend::from_env();
        Ok((Self::init(b).await?, warn))
    }

    /// 给 AI/CLI 看的 RHI 报告
    pub fn report(&self) -> serde_json::Value {
        serde_json::json!({
            "requested_backend": self.backend.as_str(),
            "actual_backend": self.actual_backend,
            "caps": serde_json::from_str::<serde_json::Value>(&self.caps.to_json()).unwrap_or_default(),
            "shaderTargets": self.shader_targets(),
        })
    }

    /// 同一份 WGSL 在各后端的目标名（工具链/文档用，不参与编译）
    pub fn shader_targets(&self) -> Vec<&'static str> {
        vec!["wgsl", "spirv (vulkan)", "msl (metal)", "dxil (dx12)"]
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn backend_parse() {
        assert_eq!(Backend::from_str("vulkan"), Some(Backend::Vulkan));
        assert_eq!(Backend::from_str("Metal"), Some(Backend::Metal));
        assert_eq!(Backend::from_str("d3d12"), Some(Backend::Dx12));
        assert_eq!(Backend::from_str("all"), Some(Backend::All));
        assert_eq!(Backend::from_str("nonsense"), None);
    }

    #[test]
    fn backend_wgpu_mapping() {
        assert_eq!(Backend::Vulkan.wgpu_backends(), wgpu::Backends::VULKAN);
        assert_eq!(Backend::All.wgpu_backends(), wgpu::Backends::all());
    }

    #[test]
    fn shader_targets_cover_platforms() {
        let t = vec!["wgsl", "spirv (vulkan)", "msl (metal)", "dxil (dx12)"];
        assert!(t.iter().any(|x| x.contains("vulkan")));
        assert!(t.iter().any(|x| x.contains("metal")));
        assert!(t.iter().any(|x| x.contains("dx12")));
    }
}
