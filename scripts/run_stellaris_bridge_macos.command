#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# Stellaris Council — Zero-Resign macOS Apple Silicon Bridge Launcher
# Injects libstellaris_bridge.dylib (and optionally libstellaris_mt.dylib if
# installed) via DYLD_INSERT_LIBRARIES without touching stellaris.app.
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
USE_MT="auto"
DRY_RUN=0
PASS_ARGS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --with-mt) USE_MT="yes"; shift ;;
        --no-mt) USE_MT="no"; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        --) shift; PASS_ARGS+=("$@"); break ;;
        *) PASS_ARGS+=("$1"); shift ;;
    esac
done

BRIDGE_DYLIB="${REPO_ROOT}/native/macos_bridge/build/libstellaris_bridge.dylib"
if [[ ! -f "${BRIDGE_DYLIB}" ]]; then
    echo "[INFO] libstellaris_bridge.dylib not built yet; building now..."
    bash "${REPO_ROOT}/native/macos_bridge/build_macos.sh"
fi

MT_DYLIB="${HOME}/Library/Application Support/Stellaris_MT/libstellaris_mt.dylib"
DYLIBS=("${BRIDGE_DYLIB}")
if [[ "${USE_MT}" == "yes" || ( "${USE_MT}" == "auto" && -f "${MT_DYLIB}" ) ]]; then
    if [[ -f "${MT_DYLIB}" ]]; then
        DYLIBS+=("${MT_DYLIB}")
        if [[ -f "${HOME}/Library/Application Support/Stellaris_MT/stellaris_mt.ini" ]]; then
            export MTS_CONFIG_PATH="${HOME}/Library/Application Support/Stellaris_MT/stellaris_mt.ini"
        fi
    else
        echo "[WARN] --with-mt requested but ${MT_DYLIB} not found." >&2
    fi
fi

JOINED_DYLIBS="$(IFS=:; echo "${DYLIBS[*]}")"
SOCK_PATH="${STELLARIS_BRIDGE_SOCK:-/tmp/stellaris_council_$(id -u).sock}"
APP_PATH="${STELLARIS_APP:-${HOME}/Library/Application Support/Steam/steamapps/common/Stellaris/stellaris.app}"
STELLARIS_BIN="${APP_PATH}/Contents/MacOS/stellaris"
GAME_DIR="$(dirname "${APP_PATH}")"

P_CORES="$(sysctl -n hw.perflevel0.physicalcpu 2>/dev/null || sysctl -n hw.physicalcpu 2>/dev/null || echo 4)"

echo "=== Stellaris Council Native macOS Bridge Launcher ==="
echo "  Binary : ${STELLARIS_BIN}"
echo "  Inject : ${JOINED_DYLIBS}"
echo "  Socket : ${SOCK_PATH}"
echo "  Threads: -threads=${P_CORES}"

if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "  (dry-run: not launching game)"
    exit 0
fi

if [[ ! -x "${STELLARIS_BIN}" ]]; then
    echo "[FAIL] Stellaris binary not executable: ${STELLARIS_BIN}" >&2
    exit 1
fi

cd "${GAME_DIR}"
export STELLARIS_BRIDGE_SOCK="${SOCK_PATH}"
export DYLD_INSERT_LIBRARIES="${JOINED_DYLIBS}"
exec "${STELLARIS_BIN}" -NSAppSleepDisabled YES "-threads=${P_CORES}" "${PASS_ARGS[@]}"
