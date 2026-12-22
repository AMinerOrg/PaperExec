import argparse
from contextlib import suppress
import errno
from pathlib import Path
import socket
import sys
import webbrowser


DEFAULT_PORT = 8765


def bind_listener(listener, requested_port):
    if requested_port is not None:
        listener.bind(('127.0.0.1', requested_port))
        return
    for port in range(DEFAULT_PORT, DEFAULT_PORT + 10):
        try:
            listener.bind(('127.0.0.1', port))
            return
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
    listener.bind(('127.0.0.1', 0))


def default_data_dir():
    return Path.home() / '.paperexec-studio'


def main():
    parser = argparse.ArgumentParser(description='PaperExec Studio')
    parser.add_argument('--port', type=int, help='指定端口，0 表示由系统分配；不指定时从 8765 开始自动选择')
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--data-dir', type=Path, default=default_data_dir())
    args = parser.parse_args()
    if sys.version_info < (3, 10):
        parser.error('Studio 需要 Python 3.10 或更高版本，推荐 Python 3.12。')
    if args.port is not None and not 0 <= args.port <= 65535:
        parser.error('--port 必须在 0 到 65535 之间')
    try:
        import uvicorn
        from studio.backend.server import DIST, create_app, headless_linux
    except ModuleNotFoundError as exc:
        parser.error(f'{exc}. Run python -m pip install -r studio/requirements.txt')
    if not (DIST / 'index.html').is_file():
        parser.error('Run npm --prefix studio/frontend ci and npm --prefix studio/frontend run build')
    args.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with socket.socket() as listener:
        try:
            bind_listener(listener, args.port)
            listener.listen()
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE and args.port:
                parser.error(f'端口 {args.port} 已被占用，请省略 --port 自动选择空闲端口，或使用 --port 0。')
            parser.error(f'无法启动本地服务：{exc}')
        port = listener.getsockname()[1]
        if args.port is None and port != DEFAULT_PORT:
            print(f'默认端口 {DEFAULT_PORT} 已被占用，已自动切换到 {port}。', flush=True)
        url = f'http://127.0.0.1:{port}'
        app = create_app(args.data_dir / 'studio.db', port)
        print(f'PaperExec Studio: {url}', flush=True)
        if not args.no_browser and not headless_linux():
            webbrowser.open(url)
        server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, proxy_headers=False,
                                                access_log=False, ws_max_size=1024 * 1024))
        with suppress(KeyboardInterrupt):
            server.run(sockets=[listener])


if __name__ == '__main__':
    main()
