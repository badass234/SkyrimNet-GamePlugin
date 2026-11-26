#!/usr/bin/env bash
# Generates src/skylive/vcpkg-configuration.json with CURRENT baselines
# (default vcpkg registry = local ~/vcpkg HEAD; Color-Glass registry = remote HEAD).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VCPKG_ROOT="${VCPKG_ROOT:-${HOME}/vcpkg}"

DEFAULT_BASELINE="$(git -C "${VCPKG_ROOT}" rev-parse HEAD)"
CG_BASELINE="$(git ls-remote https://gitlab.com/colorglass/vcpkg-colorglass HEAD | cut -f1)"

if [[ -z "${DEFAULT_BASELINE}" || -z "${CG_BASELINE}" ]]; then
    echo "Error: could not resolve baselines (network or git problem)."
    exit 1
fi

cat > "${ROOT_DIR}/vcpkg-configuration.json" <<EOF
{
  "default-registry": {
    "kind": "git",
    "repository": "https://github.com/microsoft/vcpkg",
    "baseline": "${DEFAULT_BASELINE}"
  },
  "registries": [
    {
      "kind": "git",
      "repository": "https://gitlab.com/colorglass/vcpkg-colorglass",
      "baseline": "${CG_BASELINE}",
      "packages": [
        "articuno",
        "bethesda-skyrim-scripts",
        "commonlibsse-ng",
        "gluino",
        "script-extender-common",
        "skse"
      ]
    }
  ]
}
EOF
echo "default baseline: ${DEFAULT_BASELINE}"
echo "colorglass baseline: ${CG_BASELINE}"
