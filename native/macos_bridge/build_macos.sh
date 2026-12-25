#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
BUILD_DIR="${SCRIPT_DIR}/build"
OUT_DYLIB="${BUILD_DIR}/libstellaris_bridge.dylib"

echo "[1/2] Generating macOS arm64 SDK header from installed Stellaris binary..."
python3 "${REPO_ROOT}/tools/dump_macos_sdk.py" --out-dir "${SCRIPT_DIR}"

echo "[2/2] Compiling libstellaris_bridge.dylib (arm64, zero external deps)..."
mkdir -p "${BUILD_DIR}"
clang++ \
  -arch arm64 \
  -std=c++17 \
  -O2 \
  -dynamiclib \
  -fPIC \
  -Wall -Wextra -Wno-unused-function \
  -framework Foundation \
  -framework AppKit \
  -framework OpenGL \
  -o "${OUT_DYLIB}" \
  "${SCRIPT_DIR}/stellaris_bridge.mm"

echo "Built: ${OUT_DYLIB}"
ls -lh "${OUT_DYLIB}"
