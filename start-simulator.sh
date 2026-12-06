#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export MISHKA_HARDWARE_MODE=simulator
export MISHKA_ALLOW_DEGRADED_HARDWARE=true
export MISHKA_USB_BEST_EFFORT=true
exec "$ROOT/start.sh" "$@"
