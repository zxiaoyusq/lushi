#!/bin/bash
set -euo pipefail
cd -- "$(dirname -- "$0")"

if [ ! -x .venv/bin/python ]; then
    printf '%s\n' '请先用带 Tk 的 Python 3.11 创建 .venv 并安装 requirements-macos.txt，详见 docs/macos.md。' >&2
    exit 1
fi

exec .venv/bin/python run.py "$@"
