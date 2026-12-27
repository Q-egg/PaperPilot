#!/bin/zsh
set -eu
cd "$(dirname "$0")"
if [[ -x paper/bin/python ]]; then
  exec paper/bin/python app.py
fi
if [[ -n ${PYTHON:-} ]]; then
  exec "$PYTHON" app.py
fi
if command -v python3.11 >/dev/null; then
  exec python3.11 app.py
fi
exec python3 app.py
