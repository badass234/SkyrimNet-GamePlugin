#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD_DIR="${ROOT_DIR}/build-win64"
VCPKG_ROOT="${VCPKG_ROOT:-${HOME}/vcpkg}"
export XWIN_DIR="${XWIN_DIR:-/opt/xwin}"
TRIPLET="x64-windows-clang-xwin"

if [[ ! -f "${VCPKG_ROOT}/scripts/buildsystems/vcpkg.cmake" ]]; then
    echo "Error: VCPKG_ROOT=${VCPKG_ROOT} does not contain scripts/buildsystems/vcpkg.cmake"
    exit 1
fi
if [[ ! -f "${ROOT_DIR}/vcpkg-configuration.json" ]]; then
    echo "Run tools/setup_vcpkg_registry.sh first."
    exit 1
fi

cmake -B "${BUILD_DIR}" -S "${ROOT_DIR}" -G Ninja \
    -DCMAKE_BUILD_TYPE=RelWithDebInfo \
    -DCMAKE_TOOLCHAIN_FILE="${VCPKG_ROOT}/scripts/buildsystems/vcpkg.cmake" \
    -DVCPKG_CHAINLOAD_TOOLCHAIN_FILE="${ROOT_DIR}/skse_plugin/cmake/toolchain-clang-cl-xwin.cmake" \
    -DVCPKG_OVERLAY_TRIPLETS="${ROOT_DIR}/triplets" \
    -DVCPKG_TARGET_TRIPLET="${TRIPLET}" \
    -DVCPKG_INSTALL_OPTIONS="--allow-unsupported" \
    -DCMAKE_MAKE_PROGRAM=ninja \
    -DSKYLIVE_BUILD_SKSE_DLL=ON

cmake --build "${BUILD_DIR}" --target SkyLiveSKSE
echo "Built Win64 plugin: ${BUILD_DIR}/skse_plugin/SkyLiveSKSE.dll"
