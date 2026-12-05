#!/usr/bin/env bash
# Verifies and builds the patched NVOC tools on Linux, and cross-compiles the
# Windows x64 executables with the GNU target. Used by CI and for local
# verification; Windows end users install the MSVC bundle from install.ps1.
#
#   scripts/build-native.sh [WORK_DIR]
#
# Requires git, rustup and (for the cross build) mingw-w64.
set -euo pipefail

TAG=v0.3.1-alpha.1
COMMIT=4c05f97576511f59c519953c9205bf9959ffb96b
NVAPI_GITLINK=369323ca603886db4d58a7c3fdd9c4ae8fd92eb1
TOOLCHAIN=1.95.0
INTERFACE="oc-optimize-nvoc/3 $COMMIT"
PROJECT="$(cd "$(dirname "$0")/.." && pwd)"
PATCH="$PROJECT/patches/nvoc-guarded-interface.patch"
WORK="${1:-$PROJECT/build/nvoc}"

rm -rf "$WORK"
mkdir -p "$(dirname "$WORK")"
git clone -q -c core.autocrlf=false --branch "$TAG" --recurse-submodules https://github.com/Skyworks-Neo/nvoc.git "$WORK"
cd "$WORK"
[ "$(git rev-parse HEAD)" = "$COMMIT" ] || { echo "Unexpected upstream revision" >&2; exit 1; }
[ "$(git ls-tree HEAD nvapi-rs | awk '{print $3}')" = "$NVAPI_GITLINK" ] || { echo "Unexpected nvapi-rs gitlink" >&2; exit 1; }
git apply --check "$PATCH"
git apply "$PATCH"

rustup toolchain install "$TOOLCHAIN" --profile minimal -c rustfmt -c clippy
cargo "+$TOOLCHAIN" fmt --all -- --check
cargo "+$TOOLCHAIN" clippy --locked -p nvoc-cli -p nvoc-auto-optimizer --all-targets -- -D warnings
cargo "+$TOOLCHAIN" test --locked -p nvoc-cli
cargo "+$TOOLCHAIN" build --locked --release -p nvoc-cli -p cli-stressor-cuda-rs --features cli-stressor-cuda-rs/vulkan
[ "$(./target/release/nvoc-cli --oc-optimize-interface)" = "$INTERFACE" ] || { echo "Interface marker mismatch" >&2; exit 1; }

# Black-box guard checks on the real executable. Rejections happen before any
# driver library is loaded, so they are meaningful without an NVIDIA GPU.
GPU=GPU-12345678-abcd-1234-abcd-1234567890ab
reject() {
    set +e
    OC_OPTIMIZE_GUARDED="$1" ./target/release/nvoc-cli --nvapi --gpu "$GPU" --output json --no-color "${@:2}" >/dev/null 2>err.txt
    local status=$?
    set -e
    if [ "$status" -ne 2 ] || ! grep -q "guarded mode rejected" err.txt; then
        echo "Guard accepted: $*" >&2
        exit 1
    fi
}
reject read-only set-public-vftable-point-offset 60 -30
reject supervised set-public-tgp-percent 109
reject supervised set-public-gpc-rail-volt-boost 100
reject supervised set-gpc-volt-lock 1200mV
reject supervised set-pstate-global-freq-offset --domain core --pstate P0 251
rm -f err.txt
echo "Guard rejections verified on the release executable"

if command -v x86_64-w64-mingw32-gcc >/dev/null; then
    rustup target add --toolchain "$TOOLCHAIN" x86_64-pc-windows-gnu
    cargo "+$TOOLCHAIN" build --locked --release --target x86_64-pc-windows-gnu \
        -p nvoc-cli -p cli-stressor-cuda-rs --features cli-stressor-cuda-rs/vulkan
    ls -l target/x86_64-pc-windows-gnu/release/*.exe
else
    echo "mingw-w64 not installed: skipped the Windows cross-compile check"
fi
