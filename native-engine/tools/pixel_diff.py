#!/usr/bin/env python3
"""像素级差异分析：用于判断优化是否视觉等价（比 SHA256 更宽容）。

用法：
  python3 tools/pixel_diff.py /tmp/ref.png /tmp/new.png
  python3 tools/pixel_diff.py --dir /tmp/bloom_ref /tmp/bloom_new
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from PIL import Image


def diff(a: Path, b: Path) -> dict:
    ia = np.asarray(Image.open(a).convert("RGB"), dtype=np.int16)
    ib = np.asarray(Image.open(b).convert("RGB"), dtype=np.int16)
    if ia.shape != ib.shape:
        return {"error": f"尺寸不同 {ia.shape} vs {ib.shape}"}
    d = np.abs(ia - ib)
    n = d.size
    return {
        "exact_ratio": float((d == 0).mean()),
        "mean_abs": float(d.mean()),
        "max_abs": int(d.max()),
        "p99": float(np.percentile(d, 99)),
        "changed_ratio_2": float((d > 2).mean()),
        "changed_ratio_8": float((d > 8).mean()),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("a")
    ap.add_argument("b")
    ap.add_argument("--dir", action="store_true")
    args = ap.parse_args()
    if args.dir:
        da, db = Path(args.a), Path(args.b)
        for f in sorted(da.glob("*.png")):
            g = db / f.name
            if not g.exists():
                print(f"{f.name}: 缺失")
                continue
            r = diff(f, g)
            print(f"{f.name:24s} " + " ".join(f"{k}={v:.4f}" if isinstance(v, float) else f"{k}={v}"
                                              for k, v in r.items()))
    else:
        r = diff(Path(args.a), Path(args.b))
        for k, v in r.items():
            print(f"{k}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
