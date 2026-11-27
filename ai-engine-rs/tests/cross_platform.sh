#!/usr/bin/env bash
# 跨平台编译与验证：aarch64 原生 + wasm32 运行时。
# 运行: bash tests/cross_platform.sh
set -euo pipefail

cd "$(dirname "$0")/.."
echo "=== 跨平台验证 ==="
echo "host: $(rustc -vV | grep '^host:' | cut -d' ' -f2)"
echo

echo "[1/4] aarch64 原生编译 (host target)"
cargo build --release --target aarch64-apple-darwin 2>&1 | tail -1
file target/aarch64-apple-darwin/release/ai-engine-rs
echo

echo "[2/4] aarch64 原生验证"
./target/aarch64-apple-darwin/release/ai-engine-rs 2>&1 | grep -E "结果:|FAIL" || true
echo

echo "[3/4] wasm32 编译"
cargo build --release --target wasm32-unknown-unknown -p ai-engine-wasm-bridge 2>&1 | tail -1
file target/wasm32-unknown-unknown/release/ai_engine_wasm_bridge.wasm
echo

echo "[4/4] wasm32 运行时验证 (Node)"
node tests/wasm_parity.mjs
echo

echo "=== 全部完成 ==="
