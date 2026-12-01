//! native-engine 库入口 —— 引擎核心全部在 lib 中，bin 只做 CLI 入口。
//!
//! 架构分层（依赖单向向下，无环）：
//!   math / scene       零依赖，纯数据与数学
//!   geometry / clusters / gltf / particles / adaptive / profiler / raytracing
//!                      依赖 math/scene 的独立算法模块，可单独迭代
//!   renderer           顶层编排：依赖上面所有模块
//!   window             winit 窗口，依赖 renderer/adaptive/capabilities
//!   agx                AGX 语言编译器 + VM，独立于渲染栈
//!
//! 把渲染核心从 bin 提到 lib 后，各模块可被独立编译检查、被测试和工具直接 import，
//! 这是"模块可单独迭代"的基础设施。

pub use engine_adaptive as adaptive;
pub use engine_agx as agx;
pub use engine_capabilities as capabilities;
pub use engine_clusters as clusters;
pub use engine_geometry as geometry;
pub use engine_gltf as gltf;
pub use engine_math as math;
pub use engine_particles as particles;
pub use engine_profiler as profiler;
pub use engine_raytracing as raytracing;
pub use engine_renderer as renderer;
pub use engine_scene as scene;
pub use engine_window as window;
