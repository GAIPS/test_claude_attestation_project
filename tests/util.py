import http.client, http.server, json, os, subprocess, sys, tempfile, threading
ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'runner'))
TOKEN = 'test-token-SECRET-0123456789abcdef'


def sse(blocks, stop='end_turn', n=[0]):
    n[0] += 1
    ev = [('message_start', {'message': {'id': f'msg_{n[0]}', 'type': 'message', 'role': 'assistant', 'model': 'claude-haiku-5-5',
           'content': [], 'stop_reason': None, 'stop_sequence': None, 'usage': {'input_tokens': 1, 'output_tokens': 1}}})]
    for i, b in enumerate(blocks):
        if b['type'] == 'text':
            start, delta = {'type': 'text', 'text': ''}, {'type': 'text_delta', 'text': b['text']}
        else:
            start, delta = {**b, 'input': {}}, {'type': 'input_json_delta', 'partial_json': json.dumps(b['input'])}
        ev += [('content_block_start', {'index': i, 'content_block': start}),
               ('content_block_delta', {'index': i, 'delta': delta}), ('content_block_stop', {'index': i})]
    ev += [('message_delta', {'delta': {'stop_reason': stop, 'stop_sequence': None}, 'usage': {'output_tokens': 1}}), ('message_stop', {})]
    return ''.join(f'event: {t}\ndata: {json.dumps({"type": t, **d})}\n\n' for t, d in ev).encode()


class FakeAPI:
    """A stand-in for the model API. reply(request_json) -> response bytes; seen: (method, path, headers, body)."""
    def __init__(self, reply=lambda r: sse([{'type': 'text', 'text': 'ok'}]), cut=False):
        self.seen = seen = []
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def go(self):
                b = self.rfile.read(int(self.headers.get('content-length') or 0))
                seen.append((self.command, self.path, dict(self.headers), b))
                o = reply(json.loads(b)) if self.command == 'POST' else b''
                self.send_response(200); self.send_header('Content-Type', 'text/event-stream')
                self.send_header('anthropic-organization-id', 'org-PRIVATE')
                self.send_header('Content-Length', str(len(o) + (100 if cut else 0))); self.end_headers(); self.wfile.write(o)
            do_GET = do_POST = do_HEAD = go
        self.srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
    def connect(self): return http.client.HTTPConnection('127.0.0.1', self.srv.server_port, timeout=20)


def make_repo(files):
    d = tempfile.mkdtemp(prefix='cadtest-')
    for p, t in files.items():
        os.makedirs(os.path.dirname(os.path.join(d, p)) or d, exist_ok=True)
        open(os.path.join(d, p), 'w').write(t)
    for c in (['init', '-q', '-b', 'main'], ['add', '-A'],
              ['-c', 'user.name=t', '-c', 'user.email=t@localhost', 'commit', '-q', '-m', 'base']):
        subprocess.run(['git', '-C', d, *c], check=True)
    return d
