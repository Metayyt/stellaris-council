#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
BUILD_DIR="${SCRIPT_DIR}/build"
OUT="${BUILD_DIR}/libstellaris_fastparse.dylib"

mkdir -p "${BUILD_DIR}"
clang++ \
  -arch arm64 \
  -std=c++17 \
  -O3 \
  -shared \
  -fPIC \
  -Wall -Wextra \
  -o "${OUT}" \
  "${SCRIPT_DIR}/stellaris_fastparse.cpp"

codesign --force --sign - "${OUT}" >/dev/null 2>&1 || true
echo "Built ${OUT}"
ls -lh "${OUT}"
