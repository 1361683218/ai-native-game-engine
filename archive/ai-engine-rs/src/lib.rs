//! AI 原生游戏引擎内核 (Rust)
//!
//! 与 Python 版 ai-engine 共享同一状态协议，通过状态哈希做跨语言一致性验证。

pub mod engine;
pub mod levelgen;
pub mod mcp;
pub mod pipeline;
pub mod playability;
pub mod platformer;
pub mod render;
pub mod rng;
pub mod state;
pub mod tools;
pub mod verify;

pub use engine::Engine;
pub use state::World;
