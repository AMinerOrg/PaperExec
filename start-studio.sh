#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname "$0")"
venv="$PWD/.studio-venv"
mac=false
if [[ $OSTYPE == darwin* ]]; then
    mac=true
    if [[ $(uname -m) == arm64 ]]; then
        brew_prefix=/opt/homebrew
    else
        brew_prefix=/usr/local
    fi
    export PATH="$PATH:$brew_prefix/bin:$brew_prefix/opt/python@3.12/bin:$brew_prefix/opt/node@22/bin"
fi

fail() {
    printf '%s\n' "$1" >&2
    exit 1
}

check_python() {
    "$1" -c 'import sys; print("%d.%d" % sys.version_info[:2]); sys.exit(sys.version_info < (3, 10))' ||
        fail '需要可用的 Python 3.10+。请用 PYTHON 指定解释器；已有虚拟环境请先备份并移走再重建。'
}

if [[ -e $venv && ! -x "$venv/bin/python" ]]; then
    fail '现有 .studio-venv 不完整或来自其他平台，请先备份并移走该目录，再运行 ./start-studio.sh --setup。'
fi

if [[ ${1:-} == --setup ]]; then
    [[ $# == 1 ]] || fail '请单独运行 ./start-studio.sh --setup，完成后再传入启动参数。'
    command -v npm >/dev/null && command -v node >/dev/null || fail '请先安装 Node.js 22.12+ 和 npm。macOS 可使用 brew install node@22。'
    IFS=. read -r major minor patch <<< "$(node -p 'process.versions.node')"
    (( major == 20 && minor >= 19 || major == 22 && minor >= 12 || major >= 24 )) || fail '请使用 Node.js 20.19+、22.12+ 或 24+。'
    if [[ ! -x "$venv/bin/python" ]]; then
        python=${PYTHON:-$(command -v python3.12 || command -v python3 || true)}
        [[ -n $python ]] || fail '请先安装 Python 3.10+，推荐 Python 3.12。'
        version=$(check_python "$python")
        if ! "$python" -c 'import venv, ensurepip' 2>/dev/null; then
            if $mac; then
                fail '缺少 venv 或 ensurepip。请安装 python.org 的 Python 3.12 或使用 brew install python@3.12。'
            fi
            fail "缺少 venv 或 ensurepip。Ubuntu/Debian 请运行 sudo apt install python${version}-venv，或用 PYTHON 指定完整的 Python。"
        fi
        "$python" -m venv "$venv"
    fi
    check_python "$venv/bin/python" >/dev/null
    "$venv/bin/python" -m pip --version >/dev/null 2>&1 || fail '现有 .studio-venv 缺少 pip。请使用 .studio-venv/bin/python -m ensurepip --upgrade 修复。'
    if $mac; then
        python_arch=$("$venv/bin/python" -c 'import platform; print(platform.machine())')
        node_arch=$(node -p 'process.arch === "x64" ? "x86_64" : process.arch')
        if [[ $python_arch != "$node_arch" ]]; then
            echo "提示：Python ($python_arch) 和 Node.js ($node_arch) 架构不同。建议使用同一原生架构并在本机安装依赖。" >&2
        fi
    fi
    "$venv/bin/python" -m pip install -r studio/requirements.txt
    npm --prefix studio/frontend ci
    npm --prefix studio/frontend run build
    echo '安装完成，运行 ./start-studio.sh 启动工作台。'
    exit 0
fi

[[ -x "$venv/bin/python" && -f studio/frontend/dist/index.html ]] || fail '请先运行 ./start-studio.sh --setup 安装依赖并构建前端。'
check_python "$venv/bin/python" >/dev/null
export PATH="$venv/bin:$PATH"
exec "$venv/bin/python" -X utf8 studio.py "$@"
