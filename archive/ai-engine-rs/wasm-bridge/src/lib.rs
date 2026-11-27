//! WebAssembly C ABI 桥接：让 JS/Node 能驱动引擎并取回状态哈希。
//!
//! 不用 wasm-bindgen —— 只用稳定的 C ABI，通过线性内存传字符串。
//! 这样产物是标准 wasm 模块，任何 WebAssembly 运行时都能加载。

use ai_engine_rs::engine::Engine;
use ai_engine_rs::platformer::Inputs;
use std::cell::RefCell;

thread_local! {
    static ENGINE: RefCell<Option<Engine>> = const { RefCell::new(None) };
}

/// 用种子重置引擎。pattern: 0=idle, 1=right, 2=jump_cycle, 3=mixed
#[no_mangle]
pub extern "C" fn engine_init(seed: i64) {
    ENGINE.with(|cell| {
        *cell.borrow_mut() = Some(Engine::new(seed));
    });
}

/// 推进一帧，inputs 位掩码: bit0=left, bit1=right, bit2=jump
#[no_mangle]
pub extern "C" fn engine_step(input_mask: i32) {
    ENGINE.with(|cell| {
        if let Some(engine) = cell.borrow_mut().as_mut() {
            let inputs = Inputs {
                left: input_mask & 1 != 0,
                right: input_mask & 2 != 0,
                jump: input_mask & 4 != 0,
            };
            engine.step(inputs);
        }
    });
}

/// 把当前状态哈希的 64 个 ASCII 字节写到 out_ptr 指向的线性内存。
/// JS 侧需先分配至少 64 字节可写空间。返回实际写入长度。
#[no_mangle]
pub extern "C" fn engine_hash(out_ptr: *mut u8) -> i32 {
    let hash = ENGINE.with(|cell| {
        cell.borrow()
            .as_ref()
            .map(|e| e.state_hash())
            .unwrap_or_default()
    });
    let bytes = hash.as_bytes();
    if out_ptr.is_null() {
        return 0;
    }
    unsafe {
        std::ptr::copy_nonoverlapping(bytes.as_ptr(), out_ptr, bytes.len().min(64));
    }
    bytes.len().min(64) as i32
}

/// 返回当前 tick
#[no_mangle]
pub extern "C" fn engine_tick() -> i64 {
    ENGINE.with(|cell| {
        cell.borrow()
            .as_ref()
            .map(|e| e.world.tick)
            .unwrap_or(-1)
    })
}

/// 返回当前状态: 0=running, 1=won, 2=dead
#[no_mangle]
pub extern "C" fn engine_status() -> i32 {
    ENGINE.with(|cell| {
        cell.borrow()
            .as_ref()
            .map(|e| match e.world.status.as_str() {
                "running" => 0,
                "won" => 1,
                _ => 2,
            })
            .unwrap_or(-1)
    })
}

/// 分配一块 wasm 线性内存（用于传字符串），返回指针。
#[no_mangle]
pub extern "C" fn wasm_alloc(size: i32) -> *mut u8 {
    let mut buf = Vec::<u8>::with_capacity(size.max(0) as usize);
    let ptr = buf.as_mut_ptr();
    std::mem::forget(buf);
    ptr
}
