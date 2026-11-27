"""打包器：把场景清单 + 引擎运行时打成单个 HTML。

three.js 走 CDN importmap（双击可开，需联网）；引擎代码内联。
这样产物是一个 HTML + 场景数据，AI 可直接截图自测。

运行: python3 tools/build.py <scene.json> <output.html>
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / "runtime"

THREE_CDN = "https://unpkg.com/three@0.169.0/build/three.module.js"
THREE_ADDONS = "https://unpkg.com/three@0.169.0/examples/jsm/"


def build(scene_path: Path, output: Path) -> Path:
    scene = json.loads(scene_path.read_text(encoding="utf-8"))
    template = (RUNTIME / "index.template.html").read_text(encoding="utf-8")

    presets_js = (RUNTIME / "presets.js").read_text(encoding="utf-8")
    engine_js = (RUNTIME / "engine.js").read_text(encoding="utf-8")

    # 去掉 presets.js 的 export（内联到同一个 module 里）
    presets_js = presets_js.replace("export const ATMOSPHERES", "const ATMOSPHERES")
    presets_js = presets_js.replace("export const TERRAINS", "const TERRAINS")
    presets_js = presets_js.replace("export const WATERS", "const WATERS")
    presets_js = presets_js.replace("export const FOLIAGE", "const FOLIAGE")
    presets_js = presets_js.replace("export const POSTFX", "const POSTFX")
    presets_js = presets_js.replace("export const FEEL", "const FEEL")
    presets_js = presets_js.replace("export function getPreset", "function getPreset")
    presets_js = presets_js.replace("export function listPresets", "function listPresets")

    # engine.js 的导出改成普通声明（同 module 内可见）
    engine_js = engine_js.replace("export class WebGameEngine", "class WebGameEngine")
    engine_js = engine_js.replace("export function createEngine", "function createEngine")
    engine_js = engine_js.replace("export { listPresets, getPreset };", "")

    # engine.js 里对 presets 的 import 删掉（已内联）
    engine_js = engine_js.replace("import { getPreset, listPresets } from './presets.js';", "")

    # 把引擎代码前置到主 module 脚本内（同一作用域才能共享变量）
    template = template.replace(
        "import { createEngine, listPresets } from './engine.js';",
        presets_js + "\n" + engine_js
    )

    replacements = {
        "__TITLE__": scene.get("title", "Untitled Game"),
        "__GOAL__": scene.get("goal", "探索世界"),
        "__CONTROLS__": scene.get("controls", "WASD 移动"),
        "__SCENE_JSON__": json.dumps(scene, ensure_ascii=False),
        "__THREE_CDN__": THREE_CDN,
        "__THREE_ADDONS__": THREE_ADDONS,
    }
    for k, v in replacements.items():
        template = template.replace(k, v)

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(template, encoding="utf-8")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="打包场景为单 HTML")
    parser.add_argument("scene", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if not args.scene.exists():
        print(f"场景文件不存在: {args.scene}", file=sys.stderr)
        sys.exit(1)
    out = build(args.scene, args.output)
    print(f"打包完成: {out} ({out.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
