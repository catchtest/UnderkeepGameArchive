"""Local-only preview. Plugins may supply specialized media/cache handlers."""
from contextlib import contextmanager
import errno
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import socket
from threading import Thread
import webbrowser


class Server(ThreadingHTTPServer):
    # Page navigation can queue more local asset requests than the default backlog of five.
    request_queue_size = 128
    allow_reuse_address = False
    allow_reuse_port = False

    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(SimpleHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, '.js': 'text/javascript',
                      '.css': 'text/css', '.json': 'application/json',
                      '.mp4': 'video/mp4', '.m4a': 'audio/mp4'}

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


def serve(folder, args, plugin):
    host = '127.0.0.1'
    address = (host, args.port)
    with Server(address, Handler, bind_and_activate=False) as server:
        try:
            server.server_bind()
        except OSError as error:
            if not args.port or not port_in_use(error, address):
                raise
            url = f'http://{host}:{args.port}/'
            print(url, flush=True)
            if not args.no_browser:
                webbrowser.open(url)
            return

        if hasattr(plugin, 'preview_folder'):
            folder = plugin.preview_folder(folder)
        if not (folder / 'index.html').is_file():
            raise ValueError(f'找不到 {folder / "index.html"}')
        factory = getattr(plugin, 'preview_handler', None)
        server.RequestHandlerClass = factory(folder) if factory else partial(Handler, directory=str(folder))
        server.server_activate()
        url = f'http://{host}:{server.server_port}/'
        print(url, flush=True)
        if not args.no_browser:
            Thread(target=webbrowser.open, args=(url,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
