#!/usr/bin/env bash
# Runs tests/linux/e2e.sh in a privileged Docker container (it needs a TUN device and network
# namespaces). Pass a folder holding a Linux sing-box for the container's architecture, or leave it
# out to download sing-box $SINGBOX_VERSION into build/ once:
#   tests/linux/run-e2e.sh [~/Downloads/sing-box-1.14.8-linux-arm64]
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VERSION="${SINGBOX_VERSION:-1.14.8}"
if [[ $# -ge 1 ]]; then
  SB_DIR="$(cd "$1" && pwd)"
else
  case "$(docker version --format '{{.Server.Arch}}')" in
    arm64|aarch64) ARCH=arm64 ;;
    *) ARCH=amd64 ;;
  esac
  SB_DIR="$ROOT/build/sing-box-$VERSION-linux-$ARCH"
  if [[ ! -x "$SB_DIR/sing-box" ]]; then
    mkdir -p "$ROOT/build"
    echo "Downloading sing-box $VERSION for linux-$ARCH"
    curl -fsSL "https://github.com/SagerNet/sing-box/releases/download/v$VERSION/sing-box-$VERSION-linux-$ARCH.tar.gz" \
      | tar -xz -C "$ROOT/build"
  fi
fi
docker build -q -t splitnet-linux-test "$ROOT/tests/linux" >/dev/null
docker run --rm --privileged -v "$ROOT:/src:ro" -v "$SB_DIR:/opt/sing-box:ro" \
  splitnet-linux-test bash /src/tests/linux/e2e.sh
