#!/usr/bin/env bash
set -eu
here="$(cd "$(dirname "$0")" && pwd)"
py=python3
if ! command -v python3 >/dev/null; then echo "Install Python 3.10+ and python-requests first."; exit 1; fi
if ! python3 -c 'import requests,PIL.Image,pypdfium2' 2>/dev/null; then
    py="$here/.agent-venv/bin/python"
    if [[ ! -x "$py" ]]; then python3 -m venv "$here/.agent-venv"; fi
    "$py" -c 'import requests,PIL.Image,pypdfium2' 2>/dev/null || "$py" -m pip install 'requests>=2.31,<3' pillow 'pypdfium2>=5,<6'
fi
exec "$py" "$here/start_agent.py" "$@"
