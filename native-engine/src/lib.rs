//! native-engine 库入口 —— 目前只暴露 AGX 编译器给独立 bin 用。
//! 渲染器仍在 main.rs 的 bin 里，两者互不干扰。

pub mod agx;
