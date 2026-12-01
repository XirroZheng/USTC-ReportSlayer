#!/bin/sh
set -eu
umask 077

script_dir=$(CDPATH='' cd "$(dirname "$0")" && pwd -P)
if [ "$#" -eq 0 ]; then
    set -- start
fi

for python in python3 python3.14 python3.13 python3.12; do
    if command -v "$python" >/dev/null 2>&1 &&
        "$python" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
        exec "$python" - "$script_dir/ustc-academic-report-edge.py" "$@" <<'PY'
import fcntl
import os
from pathlib import Path
import subprocess
import sys
import venv

version = '1.65.2'
data = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local' / 'share') / 'ustc-report-slayer'
data.mkdir(mode=0o700, parents=True, exist_ok=True)
environment = data / 'venv'
python = environment / 'bin' / 'python'

with (data / 'setup.lock').open('a') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    if not python.is_file() or subprocess.run(
        [python, '-m', 'pip', '--version'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode:
        print('正在创建独立 Python 环境。', flush=True)
        try:
            venv.EnvBuilder(with_pip=True).create(environment)
        except (OSError, subprocess.SubprocessError):
            raise SystemExit('无法创建 Python 环境。Ubuntu 或 WSL 请先安装 python3-venv。') from None
    verify = (
        'from importlib.metadata import version; import sys; import playwright.sync_api; '
        'sys.exit(version("playwright") != sys.argv[1])'
    )
    if subprocess.run([python, '-B', '-c', verify, version], stderr=subprocess.DEVNULL).returncode:
        subprocess.run([python, '-m', 'pip', 'install', f'playwright=={version}'], check=True)

os.execv(python, [str(python), '-B', *sys.argv[1:]])
PY
    fi
done

printf '%s\n' '需要 Python 3.12 或更新版本。安装 Python 后重新运行 ./start.sh。' >&2
exit 1
