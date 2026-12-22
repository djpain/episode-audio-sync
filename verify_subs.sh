#!/usr/bin/env bash
# Run verify_subs.py with the local Whisper venv and its pip CUDA libraries.
set -euo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
SITE="$ROOT/.venv-whisper/lib/python3.12/site-packages"
export LD_LIBRARY_PATH="$SITE/nvidia/cublas/lib:$SITE/nvidia/cudnn/lib:${LD_LIBRARY_PATH:-}"
exec "$ROOT/.venv-whisper/bin/python" "$ROOT/verify_subs.py" "$@"
