#!/usr/bin/env bash
# 把 native-engine 打包成 macOS .app + .dmg
# 用法: bash tools/package_mac.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

NAME="NativeEngine"
BUNDLE_ID="com.aiengine.native"
APP="$ROOT/dist/${NAME}.app"
DMG="$ROOT/dist/${NAME}.dmg"

echo "==> 1/4 编译 release"
cargo build --release

echo "==> 2/4 创建 app bundle 结构"
rm -rf "$ROOT/dist"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

cp "$ROOT/target/release/native-engine" "$APP/Contents/MacOS/native-engine"

echo "==> 2.5/4 复制场景资源"
mkdir -p "$APP/Contents/Resources/scenes"
cp "$ROOT"/scenes/*.json "$APP/Contents/Resources/scenes/"
echo "==> 2.6/4 复制 glTF 模型资产"
cp -R "$ROOT/assets" "$APP/Contents/Resources/"

cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleExecutable</key><string>native-engine</string>
	<key>CFBundleIdentifier</key><string>${BUNDLE_ID}</string>
	<key>CFBundleName</key><string>${NAME}</string>
	<key>CFBundleDisplayName</key><string>${NAME}</string>
	<key>CFBundleVersion</key><string>0.2.0</string>
	<key>CFBundleShortVersionString</key><string>0.2.0</string>
	<key>CFBundlePackageType</key><string>APPL</string>
	<key>LSMinimumSystemVersion</key><string>11.0</string>
	<key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
EOF

echo "==> 3/4 签名（ad-hoc，本地运行足够）"
codesign --force --deep --sign - "$APP" 2>/dev/null || echo "  (签名跳过)"

echo "==> 4/4 生成 dmg"
hdiutil create -volname "$NAME" -srcfolder "$APP" -ov -format UDZO "$DMG" >/dev/null

echo "完成:"
echo "  app: $APP"
echo "  dmg: $DMG ($(du -h "$DMG" | cut -f1))"
