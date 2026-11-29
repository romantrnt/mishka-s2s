#!/bin/sh
# Containers use the same canonical runtime entrypoint.
set -e

echo "=========================================="
echo "Mishka AI - starting container"
echo "=========================================="

# Select the checked-out application, never an alternate mock or legacy app.
ROOT="${MISHKA_ROOT:-$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)}"
CANONICAL="$ROOT/start.sh"
if [ ! -x "$CANONICAL" ]; then
    echo "Canonical launcher is missing: $CANONICAL" >&2
    exit 1
fi
exec "$CANONICAL"
