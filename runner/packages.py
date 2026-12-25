"""packages: package registries for the agent, read-only and recorded. A project turns them on per
environment. Everything else on the network stays unreachable.

Each download is listed with its URL and SHA-256 (the files themselves are public, so they are not kept).
"""
import hashlib, http.client, os, re, socketserver, ssl, threading
from http.server import BaseHTTPRequestHandler

LOCAL = 'http://127.0.0.1:8788'
# local prefix -> (registry, host, path there)
ROUTES = {'/pypi/simple/': ('pypi', 'pypi.org', '/simple/'), '/pypi-files/': ('pypi', 'files.pythonhosted.org', '/'),
          '/npm/': ('npm', 'registry.npmjs.org', '/')}
REGISTRIES = ('pypi', 'npm')
ENV = {'pypi': {'PIP_INDEX_URL': LOCAL + '/pypi/simple/', 'UV_DEFAULT_INDEX': LOCAL + '/pypi/simple/', 'PIP_DISABLE_PIP_VERSION_CHECK': '1'},
       'npm': {'npm_config_registry': LOCAL + '/npm/', 'npm_config_audit': 'false', 'npm_config_fund': 'false', 'npm_config_update_notifier': 'false'}}
SAFE = re.compile(r'(?:[\w.~!+@-]|%2[fF]|%40|/)*')
MAX_FILE, MAX_DOWNLOADS = 500 << 20, 3000


def tls(host): return http.client.HTTPSConnection(host, 443, timeout=120, context=ssl.create_default_context())


class Packages(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, sock, registries, connect=tls):
        self.registries, self.connect, self.log, self.lock = tuple(registries), connect, [], threading.Lock()
        super().__init__(sock, Handler); os.chmod(sock, 0o666)

    def note(self, **k):
        with self.lock:
            self.log.append(k); return len(self.log) <= MAX_DOWNLOADS


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def address_string(self): return 'agent'

    def refuse(self, code, url=None):
        self.server.note(url=(url or self.path)[:500], status=code, sha256=None, bytes=0, refused=True)
        self.send_response(code); self.send_header('Content-Length', '0'); self.end_headers()

    def do_GET(self):
        srv = self.server
        prefix = next((p for p in ROUTES if self.path.startswith(p)), None)
        rest = self.path[len(prefix):] if prefix else ''
        if not prefix or ROUTES[prefix][0] not in srv.registries or not SAFE.fullmatch(rest) or '..' in rest: return self.refuse(403)
        registry, host, base = ROUTES[prefix]
        url, conn = f'https://{host}{base}{rest}', srv.connect(host)
        entry = {'url': url, 'status': None, 'sha256': None, 'bytes': 0}
        if not srv.note(**entry): return self.send_error(429)
        try:
            conn.request('GET', base + rest, headers={'Accept': self.headers.get('Accept', '*/*'), 'Accept-Encoding': 'identity',
                                                      'User-Agent': 'certified-agent', 'Connection': 'close'})
            r = conn.getresponse(); entry['status'] = r.status
            index = prefix == '/pypi/simple/'
            h, size, held = hashlib.sha256(), 0, b''
            self.send_response(r.status)
            self.send_header('Content-Type', r.getheader('Content-Type', 'application/octet-stream'))
            loc = r.getheader('Location') or ''
            if index and loc.startswith('/simple/'): self.send_header('Location', '/pypi' + loc)
            self.send_header('Connection', 'close')
            if r.length is not None and not index: self.send_header('Content-Length', str(r.length))
            self.end_headers()
            while chunk := r.read1(1 << 18):
                h.update(chunk); size += len(chunk)
                if size > MAX_FILE: raise ValueError('file too large')
                if index: held += chunk
                else: self.wfile.write(chunk)
            if index: self.wfile.write(held.replace(b'https://files.pythonhosted.org/', LOCAL.encode() + b'/pypi-files/'))
            entry.update(sha256=h.hexdigest(), bytes=size)
        except Exception as e:
            entry['error'] = type(e).__name__
        finally:
            conn.close()
            with srv.lock:
                for i in range(len(srv.log) - 1, -1, -1):   # replace the placeholder with the outcome
                    if srv.log[i]['url'] == url and srv.log[i]['status'] is None: srv.log[i] = entry; break
    def do_POST(self): self.refuse(403)
    do_PUT = do_DELETE = do_PATCH = do_HEAD = do_POST
