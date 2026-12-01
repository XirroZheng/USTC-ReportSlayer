#!/bin/sh
set -eu
umask 077

script_dir=$(CDPATH='' cd "$(dirname "$0")" && pwd -P)
data=${XDG_DATA_HOME:-"$HOME/.local/share"}/ustc-report-slayer
if [ "$#" -eq 0 ]; then
    set -- start
fi

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

system=$(uname -s)
arch=$(uname -m)
platform=$system
case "$system" in
    Darwin) platform=macOS ;;
    Linux)
        if [ -n "${WSL_DISTRO_NAME:-}" ] || grep -iq microsoft /proc/sys/kernel/osrelease; then
            platform=WSL
        fi
        case "$1" in
            start|check|run|run-tabs)
                if [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
                    fail "$platform 当前没有图形会话。请在 Linux 桌面或启用 WSLg 的 Ubuntu 终端运行。"
                fi
                ;;
        esac
        ;;
    *) fail "当前系统 $system 不在支持范围内。请使用 macOS、Linux 或 WSL。" ;;
esac

as_admin() {
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
    elif command -v sudo >/dev/null 2>&1; then
        sudo "$@"
    else
        fail '安装系统依赖需要管理员权限。'
    fi
}

ensure_curl() {
    command -v curl >/dev/null 2>&1 && return
    if command -v apt-get >/dev/null 2>&1; then
        as_admin apt-get update
        as_admin apt-get install -y --no-remove curl ca-certificates
    elif command -v dnf >/dev/null 2>&1; then
        as_admin dnf install -y curl ca-certificates
    elif command -v zypper >/dev/null 2>&1; then
        as_admin zypper --non-interactive install curl ca-certificates
    else
        fail '当前环境缺少 curl，无法下载依赖。'
    fi
}

download_uv() {
    case "$system:$arch" in
        Darwin:arm64)
            target=aarch64-apple-darwin
            digest=e419bf07533bdbf48795fc793601c834dd79db57a8c49ce8e25cfe3a8639958d ;;
        Darwin:x86_64)
            target=x86_64-apple-darwin
            digest=153e03197588204c04fc4c81cc4bafbfa4280222a385e4ee36a87aeec0ae63b4 ;;
        Linux:x86_64)
            target=x86_64-unknown-linux-gnu
            digest=bf65ac1a0af10f92c522d91ac096c7c0a39657647b155577e7836c2cbbb4526c ;;
        Linux:aarch64|Linux:arm64)
            target=aarch64-unknown-linux-gnu
            digest=14590f644805a6234ffe071154340669e38137f38e60aa9629690119704107d2 ;;
        *) fail "当前架构 $arch 没有内置 Python 下载途径。" ;;
    esac
    ensure_curl
    mkdir -p "$data"
    archive=$(mktemp "$data/uv-archive.XXXXXXXX")
    binary=$(mktemp "$data/uv-binary.XXXXXXXX")
    trap 'rm -f "$archive" "$binary"' EXIT
    trap 'exit 1' HUP INT TERM
    printf '%s\n' '正在下载 Python 引导工具。'
    curl -fsSL --retry 3 --retry-all-errors --connect-timeout 15 --max-time 180 --proto '=https' --proto-redir '=https' \
        -o "$archive" "https://github.com/astral-sh/uv/releases/download/0.13.10/uv-$target.tar.gz"
    if command -v sha256sum >/dev/null 2>&1; then
        actual=$(sha256sum "$archive")
    else
        actual=$(shasum -a 256 "$archive")
    fi
    [ "${actual%% *}" = "$digest" ] || fail 'Python 引导工具的 SHA-256 校验失败。'
    tar -xOzf "$archive" "uv-$target/uv" > "$binary"
    chmod 700 "$binary"
    mv -f "$binary" "$data/uv"
    rm -f "$archive"
    trap - EXIT HUP INT TERM
}

printf '检测到 %s（%s）。\n' "$platform" "$arch"
venv_python=$data/venv/bin/python
python=
if [ -x "$venv_python" ] &&
    "$venv_python" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null &&
    "$venv_python" -m pip --version >/dev/null 2>&1; then
    python=$venv_python
else
    for candidate in python3 python3.14 python3.13 python3.12; do
        if command -v "$candidate" >/dev/null 2>&1 &&
            "$candidate" -c 'import importlib.util as u, sys; sys.exit(not (sys.version_info >= (3, 12) and u.find_spec("ensurepip")))' 2>/dev/null; then
            python=$candidate
            break
        fi
    done
fi
if [ -z "$python" ]; then
    uv=$(command -v uv || true)
    if [ -z "$uv" ]; then
        uv=$data/uv
        [ -x "$uv" ] || download_uv
    fi
    export UV_PYTHON_INSTALL_DIR="$data/python"
    export UV_HTTP_RETRIES=5
    printf '%s\n' '正在准备项目专用的 Python 3.12。'
    "$uv" --no-config python install 3.12 --no-bin
    python=$("$uv" --no-config python find --managed-python 3.12)
fi

exec "$python" - "$data" "$script_dir/ustc-academic-report-edge.py" "$@" <<'PY'
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
import venv


CATALOG = 'https://edgeupdates.microsoft.com/api/products?view=enterprise'
PLAYWRIGHT_VERSION = '1.65.2'
EDGE_HOSTS = {'packages.microsoft.com', 'msedge.sf.dl.delivery.mp.microsoft.com'}


def package_manager(system):
    if system == 'Darwin':
        return 'MacOS', 'universal', 'pkg', ['/usr/sbin/installer', '-pkg']
    machine = platform.machine()
    if machine not in ('x86_64', 'amd64'):
        raise SystemExit(f'微软目前未提供此 Linux 架构（{machine}）的 Edge 稳定版。')
    if shutil.which('apt-get'):
        return 'Linux', 'x64', 'deb', ['apt-get', 'install', '-y', '--no-remove']
    if shutil.which('dnf'):
        return 'Linux', 'x64', 'rpm', ['dnf', 'install', '-y']
    if shutil.which('zypper'):
        return 'Linux', 'x64', 'rpm', ['zypper', '--non-interactive', 'install']
    raise SystemExit('无法识别此 Linux 发行版的 Edge 安装工具。')


def curl(url, *, file=None):
    command = ['curl', '-fsSL', '--retry', '3', '--retry-all-errors', '--connect-timeout', '15', '--max-time', '360',
               '--proto', '=https', '--proto-redir', '=https']
    if file is not None:
        command += ['-o', file]
    return subprocess.check_output([*command, url])


def stable_artifact(catalog, os_name, architecture, extension):
    matches = [
        (tuple(map(int, release['ProductVersion'].split('.'))), artifact)
        for product in catalog if product['Product'] == 'Stable'
        for release in product['Releases']
        if release['Platform'] == os_name and release['Architecture'] == architecture
        for artifact in release['Artifacts']
        if artifact['ArtifactName'] == extension and artifact['HashAlgorithm'].upper() == 'SHA256'
    ]
    if not matches:
        raise SystemExit('微软目录中没有适合当前系统的 Edge 稳定版安装包。')
    return max(matches, key=lambda item: item[0])[1]


def install_edge(system, executable):
    if os.access(executable, os.X_OK):
        return
    os_name, arch, extension, install = package_manager(system)
    admin = []
    if os.geteuid() != 0:
        if not shutil.which('sudo'):
            raise SystemExit('安装 Microsoft Edge 需要管理员权限。')
        admin = ['sudo']
    if not shutil.which('curl'):
        if install[0] == 'apt-get':
            subprocess.run([*admin, 'apt-get', 'update'], check=True)
        if system == 'Darwin':
            raise SystemExit('当前 macOS 会话无法使用 curl。')
        subprocess.run([*admin, *install, 'curl', 'ca-certificates'], check=True)
    print('正在从微软下载 Microsoft Edge 稳定版。安装可能需要管理员密码。', flush=True)
    artifact = stable_artifact(json.loads(curl(CATALOG)), os_name, arch, extension)
    url = urlsplit(artifact['Location'])
    if url.scheme != 'https' or url.hostname not in EDGE_HOSTS:
        raise SystemExit('微软安装包的下载地址不在预期范围内。')
    with tempfile.TemporaryDirectory(prefix='ustc-edge-') as directory:
        package = Path(directory) / f'microsoft-edge-stable.{extension}'
        curl(url.geturl(), file=package)
        with package.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if digest != artifact['Hash'].lower():
            raise SystemExit('Microsoft Edge 安装包的 SHA-256 校验失败。')
        if install[0] == 'apt-get':
            subprocess.run([*admin, 'apt-get', 'update'], check=True)
        if system == 'Darwin':
            install += [package, '-target', '/']
        else:
            install += [package]
        subprocess.run([*admin, *install], check=True)
    if not os.access(executable, os.X_OK):
        raise SystemExit('安装命令已结束，但未找到 Playwright 使用的 Edge 稳定版。')


def prepare(data, command):
    data.mkdir(mode=0o700, parents=True, exist_ok=True)
    environment = data / 'venv'
    python = environment / 'bin' / 'python'
    with (data / 'setup.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not python.is_file() or subprocess.run(
            [python, '-m', 'pip', '--version'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ).returncode:
            print('正在创建独立 Python 环境。', flush=True)
            venv.EnvBuilder(with_pip=True, upgrade=python.exists()).create(environment)
        if command in ('setup', 'start', 'check', 'run', 'run-tabs'):
            verify = (
                'from importlib.metadata import version; import sys; import playwright.sync_api; '
                'sys.exit(version("playwright") != sys.argv[1])'
            )
            if subprocess.run(
                [python, '-B', '-c', verify, PLAYWRIGHT_VERSION], stderr=subprocess.DEVNULL,
            ).returncode:
                subprocess.run([python, '-m', 'pip', 'install', f'playwright=={PLAYWRIGHT_VERSION}'], check=True)
            system = platform.system()
            edge = ('/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge'
                    if system == 'Darwin' else '/opt/microsoft/msedge/msedge')
            install_edge(system, edge)
    return python


if __name__ == '__main__':
    data, script, command, *args = sys.argv[1:]
    try:
        python = prepare(Path(data), command)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
        raise SystemExit(f'安装依赖失败（{type(error).__name__}），请检查上方输出和网络。') from None
    if command == 'setup':
        print('Python、Playwright 和 Microsoft Edge 已准备就绪。')
    else:
        os.execv(python, [str(python), '-B', script, command, *args])
PY
