#!/bin/sh
set -eu

script_dir=$(CDPATH='' cd "$(dirname "$0")" && pwd -P)
data=${XDG_DATA_HOME:-"$HOME/.local/share"}/ustc-report-slayer
for python in "$data/venv/bin/python" "$script_dir/.venv/bin/python" python3 python3.14 python3.13 python3.12; do
    if command -v "$python" >/dev/null 2>&1 &&
        "$python" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
        exec "$python" -B "$script_dir/ustc-academic-report-edge.py" stop-all
    fi
done
printf '%s\n' '没有找到本项目的 Python 环境。若服务是通过其他 Python 启动的，请用同一解释器运行 stop-all。' >&2
exit 1
