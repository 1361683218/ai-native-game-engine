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

echo "[5/5] aarch64-linux-musl 静态编译"
RUST_LLD=$(find "$HOME/.rustup" -name rust-lld -type f | head -1)
mkdir -p /tmp/aarch64-lld-bin
ln -sf "$RUST_LLD" /tmp/aarch64-lld-bin/ld.lld
RUSTFLAGS="-C linker=clang -C link-arg=--target=aarch64-linux-musl -C link-arg=-B/tmp/aarch64-lld-bin -C link-arg=-fuse-ld=lld" \
  cargo build --release --target aarch64-unknown-linux-musl 2>&1 | tail -1
file target/aarch64-unknown-linux-musl/release/ai-engine-rs
echo

if command -v qemu-aarch64 >/dev/null 2>&1; then
  echo "[6/6] aarch64-linux 运行时验证 (qemu)"
  qemu-aarch64 target/aarch64-unknown-linux-musl/release/ai-engine-rs 2>&1 | grep -E "结果:|FAIL" || true
else
  echo "[6/6] qemu-aarch64 未安装，跳过运行时验证"
  echo "      安装: brew install qemu"
fi
echo

echo "=== 全部完成 ==="
