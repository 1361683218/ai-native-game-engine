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

pub mod adaptive;
pub mod agx;
pub mod capabilities;
pub mod clusters;
pub mod geometry;
pub mod gltf;
pub mod math;
pub mod particles;
pub mod profiler;
pub mod raytracing;
pub mod renderer;
pub mod scene;
pub mod window;
