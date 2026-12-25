#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
APP_DIR="${REPO_ROOT}/Stellaris Council.app"
CONTENTS="${APP_DIR}/Contents"
MACOS_DIR="${CONTENTS}/MacOS"
RES_DIR="${CONTENTS}/Resources"

echo "[1/3] Generating icon (StellarisCouncil.icns)..."
TMP_ICON_DIR="$(mktemp -d)"
ICONSET="${TMP_ICON_DIR}/StellarisCouncil.iconset"
mkdir -p "${ICONSET}"
python3 "${SCRIPT_DIR}/generate_icon.py" "${TMP_ICON_DIR}/icon_512.png"
for sz in 16 32 64 128 256 512; do
    sips -z "${sz}" "${sz}" "${TMP_ICON_DIR}/icon_512.png" --out "${ICONSET}/icon_${sz}x${sz}.png" >/dev/null
    sz2=$((sz * 2))
    if [[ "${sz2}" -le 1024 ]]; then
        sips -z "${sz2}" "${sz2}" "${TMP_ICON_DIR}/icon_512.png" --out "${ICONSET}/icon_${sz}x${sz}@2x.png" >/dev/null
    fi
done

echo "[2/3] Creating bundle structure & Info.plist..."
rm -rf "${APP_DIR}"
mkdir -p "${MACOS_DIR}" "${RES_DIR}"
iconutil -c icns "${ICONSET}" -o "${RES_DIR}/StellarisCouncil.icns"
rm -rf "${TMP_ICON_DIR}"

cat > "${CONTENTS}/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleExecutable</key>
  <string>StellarisCouncil</string>
  <key>CFBundleIconFile</key>
  <string>StellarisCouncil.icns</string>
  <key>CFBundleIdentifier</key>
  <string>org.metayyt.stellaris-council</string>
  <key>CFBundleName</key>
  <string>Stellaris Council</string>
  <key>CFBundleDisplayName</key>
  <string>Stellaris Council</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>0.2.0</string>
  <key>CFBundleVersion</key>
  <string>0.2.0</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>NSMicrophoneUsageDescription</key>
  <string>Stellaris Council 使用麦克风将你的语音指令转为文字，直接指挥帝国议会 AI。</string>
  <key>NSSpeechRecognitionUsageDescription</key>
  <string>Stellaris Council 使用 macOS 语音识别（优先本地离线识别）转录你的帝国指挥指令。</string>
  <key>NSAppTransportSecurity</key>
  <dict>
    <key>NSAllowsLocalNetworking</key>
    <true/>
  </dict>
</dict>
</plist>
PLIST

echo "[3/3] Compiling StellarisCouncil (arm64 Cocoa + WebKit + Speech)..."
clang++ \
  -arch arm64 \
  -std=c++17 \
  -O2 \
  -fobjc-arc \
  -Wall -Wextra \
  -framework Cocoa \
  -framework WebKit \
  -framework Speech \
  -framework AVFoundation \
  -o "${MACOS_DIR}/StellarisCouncil" \
  "${SCRIPT_DIR}/StellarisCouncilApp.mm"

codesign --force --deep --sign - "${APP_DIR}" >/dev/null 2>&1 || true
echo "Built app bundle: ${APP_DIR}"
ls -lh "${MACOS_DIR}/StellarisCouncil" "${RES_DIR}/StellarisCouncil.icns"
