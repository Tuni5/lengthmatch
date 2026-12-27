"""The window: a page on 127.0.0.1 that is told about every change. The program ends when the last window is closed."""
import http.client
import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import webbrowser

from . import __version__
from .kicad_api import Busy
from .watch import Watch

NAME, PORT = 'lengthmatch ' + __version__, 8765
MOST = 20_000_000  # bytes of a table with package delays
GRACE = 6  # seconds without a window before the program ends, enough to reload the page
START = 60  # seconds for the first window to appear


class Hub:
    """The latest table and everyone who is looking at it."""

    def __init__(self):
        self.news = threading.Condition()
        self.data, self.version, self.viewers = None, 0, 0
        self.alone_since = time.time() + START - GRACE

    def publish(self, table):
        with self.news:
            self.data, self.version = json.dumps(table), self.version + 1
            self.news.notify_all()

    def wait(self, seen):
        with self.news:
            self.news.wait_for(lambda: self.version != seen, timeout=2)
            return self.data, self.version

    def join(self, change):
        with self.news:
            self.viewers += change
            self.alone_since = time.time()

    def abandoned(self):
        return not self.viewers and time.time() - self.alone_since > GRACE


class Handler(http.server.BaseHTTPRequestHandler):
    hub = page = watch = None

    def ours(self):
        """Another web page must not read the board through a fake host name."""
        return (self.headers.get('Host') or '').rsplit(':', 1)[0] in ('127.0.0.1', 'localhost')

    def do_POST(self):
        """The setup of the board, and the CSVs with package delays: look at one, keep it, show it, write it to the board, or select nets in KiCad. Only for our own page."""
        jobs, size = {'/delays': 'look_at', '/delays/keep': 'keep', '/delays/sheet': 'sheet', '/delays/write': 'write', '/setup': 'setup', '/select': 'select'}, int(self.headers.get('Content-Length') or 0)
        if not self.ours() or self.headers.get('Origin') != 'http://' + self.headers['Host'] or self.path not in jobs or size > MOST:
            return self.send_error(403)
        try:
            answer = {'ok': self.watch.call(getattr(Watch, jobs[self.path]), *json.loads(self.rfile.read(size)))}
        except Busy:
            answer = {'error': 'KiCad is busy. Finish the tool that is active there and try again.'}
        except Exception as e:
            answer = {'error': str(e) or type(e).__name__}
        self.reply(json.dumps(answer).encode(), 'application/json')

    def do_GET(self):
        if not self.ours():
            return self.send_error(403)
        if self.path == '/':
            self.reply(self.page, 'text/html; charset=utf-8')
        elif self.path == '/name':
            self.reply(NAME.encode(), 'text/plain')
        elif self.path == '/events':
            self.events()
        else:
            self.send_error(404)

    def reply(self, body, kind):
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def events(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.hub.join(1)
        seen = 0
        try:
            while True:
                data, version = self.hub.wait(seen)
                # the empty comment shows whether the window is still there
                self.wfile.write(('data: %s\n\n' % data if version != seen else ':\n\n').encode())
                self.wfile.flush()
                seen = version
        except OSError:
            pass
        finally:
            self.hub.join(-1)

    def log_message(self, *args):
        pass


class Server(http.server.ThreadingHTTPServer):
    allow_reuse_address = os.name != 'nt'  # on Windows this would let two programs share the port

    def handle_error(self, request, address):
        if not isinstance(sys.exc_info()[1], OSError):  # a closed window is not an error
            super().handle_error(request, address)


def running(port):
    """True if this program already answers on the port, in this version. An older one that is still open keeps running beside it."""
    try:
        c = http.client.HTTPConnection('127.0.0.1', port, timeout=1)
        c.request('GET', '/name')
        return c.getresponse().read(80) == NAME.encode()
    except (OSError, http.client.HTTPException):
        return False


def browsers():
    """Browsers that can show a page as a plain window without tabs and address bar."""
    if os.name == 'nt':
        for base in ('ProgramFiles', 'ProgramFiles(x86)', 'LocalAppData'):
            for exe in (r'Google\Chrome\Application\chrome.exe', r'Microsoft\Edge\Application\msedge.exe'):
                yield os.path.join(os.environ.get(base, ''), exe)
    elif sys.platform == 'darwin':
        for app in ('Google Chrome', 'Microsoft Edge', 'Chromium'):
            yield '/Applications/%s.app/Contents/MacOS/%s' % (app, app)
    else:
        for exe in ('google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser', 'microsoft-edge'):
            yield shutil.which(exe) or ''


def show(url):
    for exe in browsers():
        if os.path.isfile(exe):
            subprocess.Popen([exe, '--app=' + url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
    webbrowser.open(url)


def main(args):
    only = next((os.path.abspath(a) for a in args if a.endswith('.kicad_pcb')), None)
    window = '--no-window' not in args
    port = PORT
    if running(port):
        return show('http://127.0.0.1:%d' % port)
    with open(os.path.join(os.path.dirname(__file__), 'page.html'), 'rb') as f:
        Handler.page = f.read()
    Handler.hub = hub = Hub()
    try:
        server = Server(('127.0.0.1', port), Handler)
    except OSError:
        server = Server(('127.0.0.1', 0), Handler)  # something else has the port
    url = 'http://127.0.0.1:%d' % server.server_address[1]
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Handler.watch = Watch(only, hub.publish)
    Handler.watch.start()
    if window:
        show(url)
    else:
        print(url, flush=True)
    while not (window and hub.abandoned()):
        time.sleep(1)
