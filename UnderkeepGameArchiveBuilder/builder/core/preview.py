"""Local-only preview. Plugins may supply specialized media/cache handlers."""
import argparse
from contextlib import closing, contextmanager
import errno
from functools import partial
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
import sys
from threading import Thread
import webbrowser

PROBE_PATH = '/.well-known/archivebuilder-preview'
PROBE_HEADER = 'X-ArchiveBuilder-Preview'


class Server(ThreadingHTTPServer):
    # Page navigation can queue more local asset requests than the default backlog of five.
    request_queue_size = 128
    allow_reuse_address = False
    allow_reuse_port = False
    preview_id = None

    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(SimpleHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, '.js': 'text/javascript',
                      '.css': 'text/css', '.json': 'application/json',
                      '.mp4': 'video/mp4', '.m4a': 'audio/mp4'}

    def do_HEAD(self):
        identity = getattr(self.server, 'preview_id', None)
        if not identity or self.path != PROBE_PATH:
            return super().do_HEAD()
        # Do not pass the private probe through site-specific asset and cache handlers.
        self.send_response_only(204)
        self.send_header(PROBE_HEADER, identity)
        self.send_header('Cache-Control', 'no-store')
        super().end_headers()

    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            pass


@contextmanager
def local_server(folder, handler=Handler):
    """Serve a staging tree on a private loopback port, including during browser tests."""
    with Server(('127.0.0.1', 0), partial(handler, directory=str(folder))) as http:
        worker = Thread(target=http.serve_forever, daemon=True)
        worker.start()
        try:
            yield f'http://127.0.0.1:{http.server_port}/'
        finally:
            http.shutdown()
            worker.join()


def port_in_use(error, address):
    if error.errno == errno.EADDRINUSE:
        return True
    # Winsock can report WSAEACCES for an exclusive listener on a wildcard address.
    if getattr(error, 'winerror', None) == 10013:
        try:
            with socket.create_connection(address, timeout=0.3):
                return True
        except OSError:
            pass
    return False


def same_preview(address, identity):
    # Talk directly to the listener. Never follow redirects or use a system proxy.
    try:
        with closing(HTTPConnection(*address, timeout=1)) as conn:
            conn.request('HEAD', PROBE_PATH, headers={'Connection': 'close'})
            with conn.getresponse() as response:
                return response.status == 204 and response.getheader(PROBE_HEADER) == identity
    except (HTTPException, OSError):
        return False


def preview_id(project, folder):
    paths = (os.fsencode(os.path.normcase(p.resolve())) for p in (project, folder))
    return sha256(b'\0'.join(paths)).hexdigest()


def serve(folder, args, plugin, *, project):
    if hasattr(plugin, 'preview_folder'):
        folder = plugin.preview_folder(folder)
    folder = folder.resolve()
    if not (folder / 'index.html').is_file():
        raise ValueError(f'找不到 {folder / "index.html"}')
    identity = preview_id(project, folder)
    host = '127.0.0.1'
    address = (host, args.port)
    with Server(address, Handler, bind_and_activate=False) as server:
        try:
            server.server_bind()
        except OSError as error:
            if not args.port or not port_in_use(error, address):
                raise
            if not same_preview(address, identity):
                raise ValueError(f'連接埠 {args.port} 已使用，無法確認是同一個網站。'
                                 '請用 --port 0 自動選擇可用的連接埠。') from None
            url = f'http://{host}:{args.port}/'
            print(url, flush=True)
            if not args.no_browser:
                webbrowser.open(url)
            return

        factory = getattr(plugin, 'preview_handler', None)
        server.RequestHandlerClass = factory(folder) if factory else partial(Handler, directory=str(folder))
        server.preview_id = identity
        server.server_activate()
        url = f'http://{host}:{server.server_port}/'
        print(url, flush=True)
        if not args.no_browser:
            Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def preview_cli(root, site, plugin, argv, *, base):
    parser = argparse.ArgumentParser(description=site['title'], allow_abbrev=False)
    parser.add_argument('folder', type=Path, nargs='?')
    parser.add_argument('--site', type=Path)
    parser.add_argument('--port', type=int, default=site['port'])
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args(argv)
    if args.site and args.folder or not 0 <= args.port <= 65535:
        parser.error('請只指定一個網站目錄，連接埠範圍為 0–65535')
    folder = args.site or args.folder or root.parent / site['name']
    return serve((base / folder).resolve(), args, plugin, project=root)


def preview_script():
    """Preserve paths relative to the caller for old tools/preview_site.py commands."""
    from . import require_python
    require_python()
    from .cli import read_config
    import game
    root = Path(__file__).resolve().parents[2]
    try:
        preview_cli(root, read_config(root)['site'], game, sys.argv[1:], base=Path.cwd())
    except (OSError, ValueError) as exc:
        raise SystemExit(f'ArchiveBuilder: {exc}') from None
