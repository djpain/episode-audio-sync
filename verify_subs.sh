#!/usr/bin/env bash
# Run verify_subs.py with the project environment and the pip CUDA libraries.
set -euo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
exec "$ROOT/bin/python-whisper" "$ROOT/verify_subs.py" "$@"
