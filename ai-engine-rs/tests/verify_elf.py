"""静态验证 aarch64-linux 产物的 ELF 结构。

运行: python3 tests/verify_elf.py
用途：没有 qemu-user 时，至少确认产物是有效的静态 AArch64 ELF。
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BINARY = ROOT / "target/aarch64-unknown-linux-musl/release/ai-engine-rs"


def main() -> None:
    if not BINARY.exists():
        print("请先编译: 见 tests/cross_platform.sh 第 5 步")
        sys.exit(1)

    data = BINARY.read_bytes()[:64]
    checks = []

    def check(name: str, ok: bool, detail: str) -> None:
        checks.append((name, ok, detail))

    check("ELF magic", data[:4] == b"\x7fELF", data[:4].hex())
    check("64-bit", data[4] == 2, str(data[4]))
    check("little endian", data[5] == 1, str(data[5]))
    check("EXEC 类型", struct.unpack_from("<H", data, 16)[0] == 2, str(struct.unpack_from("<H", data, 16)[0]))
    machine = struct.unpack_from("<H", data, 18)[0]
    check("AArch64 架构", machine == 183, f"machine={machine} (183=AArch64)")

    # 解析 program headers，确认 STATIC（无 PT_INTERP）
    phoff = struct.unpack_from("<Q", data, 32)[0]
    phentsize = struct.unpack_from("<H", data, 54)[0]
    phnum = struct.unpack_from("<H", data, 56)[0]
    full = BINARY.read_bytes()
    has_interp = False
    for i in range(phnum):
        off = phoff + i * phentsize
        if off + 56 > len(full):
            break
        p_type = struct.unpack_from("<I", full, off)[0]
        if p_type == 3:  # PT_INTERP
            has_interp = True
    check("静态链接（无 PT_INTERP）", not has_interp, f"phnum={phnum}")

    for name, ok, detail in checks:
        print(f"  {'PASS' if ok else 'FAIL'} {name}: {detail}")

    failed = [n for n, ok, _ in checks if not ok]
    print(f"\n结果: {len(checks) - len(failed)}/{len(checks)} 通过")
    print("说明：静态结构验证通过；运行时验证需 qemu-aarch64 或 aarch64 Linux 环境。")
    sys.exit(0 if not failed else 1)


if __name__ == "__main__":
    main()
