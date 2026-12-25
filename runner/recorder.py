"""recorder: the agent's only way out. Listens on a Unix socket, adds the contributor's credential,
forwards model calls to the API over TLS and records every exchange, including failed ones.

The agent runs in a container without network and without the credential; it reaches this socket and
nothing else. So an unrecorded model call is impossible, and there is no token for it to leak.

One JSON file per exchange: id, started, ended, method, path, request_headers, request_body, status,
response_headers, response_body, complete, error. Only headers on an allowlist are recorded, never a
credential, and the account id in metadata.user_id is replaced. Records are meant to be public.
"""
import http.client, json, os, socketserver, ssl, threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler

API_HOST = 'api.anthropic.com'
ROUTES = {('POST', '/v1/messages'), ('POST', '/v1/messages/count_tokens'), ('HEAD', '/api/hello'), ('GET', '/api/hello')}
QUERIES = {'', 'beta=true'}
MAX_BODY = 64 << 20
MAX_EXCHANGES = 400  # per run: a runaway agent must not burn the contributor's plan
FORWARD_DROP = {'host', 'connection', 'keep-alive', 'proxy-connection', 'transfer-encoding', 'content-length',
                'accept-encoding', 'te', 'upgrade', 'expect', 'authorization', 'proxy-authorization', 'x-api-key', 'cookie'}
RECORD_REQ = {'user-agent', 'anthropic-version', 'anthropic-beta', 'content-type', 'x-claude-code-session-id', 'x-app'}
RECORD_RESP = {'content-type', 'date', 'request-id', 'retry-after'}
HIDDEN = '[removed by the recorder]'


def now(): return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def tls_connection():
    return http.client.HTTPSConnection(API_HOST, 443, timeout=900, context=ssl.create_default_context())


def public_body(raw):
    """The request body as recorded: verbatim, except the account/device id in metadata.user_id."""
    text = raw.decode('utf-8', 'backslashreplace')
    try:
        body = json.loads(text)
        if not (isinstance(body, dict) and isinstance(body.get('metadata'), dict) and 'user_id' in body['metadata']):
            return text
        body['metadata']['user_id'] = HIDDEN
        return json.dumps(body, ensure_ascii=False, separators=(',', ':'))
    except ValueError:
        return text


class Recorder(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, sock, out, token, connect=tls_connection, max_exchanges=MAX_EXCHANGES):
        self.max_exchanges = max_exchanges
        os.makedirs(out, mode=0o700, exist_ok=True)
        self.out, self.token, self.connect = out, token, connect
        self.lock, self.n, self.pending = threading.Condition(), 0, 0
        super().__init__(sock, Handler)
        os.chmod(sock, 0o666)  # the container's user is not ours; the socket's directory is what it is given

    def begin(self):
        with self.lock:
            self.n += 1; self.pending += 1
            return f'{self.n:05d}'

    def end(self, rec):
        try:
            text = json.dumps(rec, ensure_ascii=False, indent=1)
            if self.token and self.token in text:  # cannot happen by design; never write it if it does
                text = text.replace(self.token, HIDDEN)
            tmp = os.path.join(self.out, rec['id'] + '.tmp')
            with open(tmp, 'w', encoding='utf-8', errors='backslashreplace') as f: f.write(text)
            os.replace(tmp, os.path.join(self.out, rec['id'] + '.json'))
        finally:
            with self.lock:
                self.pending -= 1; self.lock.notify_all()

    def wait_idle(self, timeout):
        with self.lock: return self.lock.wait_for(lambda: self.pending == 0, timeout)


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *a): pass
    def address_string(self): return 'agent'

    def refuse(self, rec, status, why):
        rec.update(status=status, error=why, complete=False)
        b = json.dumps({'type': 'error', 'error': {'type': 'recorder', 'message': why}}).encode()
        try:
            self.send_response(status); self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(b))); self.end_headers()
            if self.command != 'HEAD': self.wfile.write(b)
        except OSError: pass

    def body(self):
        if self.headers.get('transfer-encoding'): raise ValueError('chunked requests are not supported')
        n = int(self.headers.get('content-length') or 0)
        if not 0 <= n <= MAX_BODY: raise ValueError('request too large')
        b = self.rfile.read(n)
        if len(b) != n: raise ValueError('request cut short')
        return b

    def go(self):
        self.close_connection = True
        srv = self.server
        rec = {'id': srv.begin(), 'started': now(), 'method': self.command, 'path': self.path, 'host': API_HOST,
               'request_headers': {k.lower(): v for k, v in self.headers.items() if k.lower() in RECORD_REQ},
               'request_body': '', 'status': None, 'response_headers': {}, 'response_body': '', 'complete': False,
               'error': None}
        got, conn = bytearray(), None
        try:
            path, _, query = self.path.partition('?')
            try: raw = self.body()
            except ValueError as e: return self.refuse(rec, 400, str(e))
            rec['request_body'] = public_body(raw)
            if (self.command, path) not in ROUTES or query not in QUERIES:
                return self.refuse(rec, 403, 'only model calls are allowed')
            if int(rec['id']) > srv.max_exchanges:
                return self.refuse(rec, 403, 'this run reached its limit of model calls')
            hdr = {k: v for k, v in self.headers.items() if k.lower() not in FORWARD_DROP}
            hdr.update({'Authorization': 'Bearer ' + srv.token, 'Accept-Encoding': 'identity', 'Connection': 'close'})
            try:
                conn = srv.connect()
                conn.request(self.command, self.path, body=raw if self.command == 'POST' else None, headers=hdr)
                r = conn.getresponse()
            except Exception as e:
                return self.refuse(rec, 502, f'upstream: {type(e).__name__}')
            rec['status'] = r.status
            rec['response_headers'] = {k.lower(): v for k, v in r.getheaders() if k.lower() in RECORD_RESP}
            client = True
            try:
                self.send_response(r.status)
                for k, v in r.getheaders():
                    if k.lower() in RECORD_RESP: self.send_header(k, v)
                self.send_header('Connection', 'close'); self.end_headers()
            except OSError: client = False
            while True:  # read to the end even if the agent hangs up: the record must hold the whole answer
                chunk = r.read1(65536)
                if not chunk: break
                got += chunk
                if client:
                    try: self.wfile.write(chunk); self.wfile.flush()
                    except OSError: client = False
            rec['complete'] = not r.length   # None (no length) or 0 left
            if not client: rec['error'] = 'the agent closed the connection early'
        except Exception as e:
            rec['error'] = f'{type(e).__name__} while forwarding'
        finally:
            if conn: conn.close()
            rec.update(response_body=got.decode('utf-8', 'backslashreplace'), ended=now())
            srv.end(rec)
    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = go
