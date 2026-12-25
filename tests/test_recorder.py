import http.client, json, os, socket, tempfile, threading, unittest
from util import FakeAPI, TOKEN
import recorder


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path): super().__init__('localhost', timeout=20); self.p = path
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX); self.sock.connect(self.p)


class RecorderTest(unittest.TestCase):
    def start(self, api):
        d = tempfile.mkdtemp(prefix='cadrec-'); self.sock, self.out = d + '/s', d + '/out'
        self.rec = recorder.Recorder(self.sock, self.out, TOKEN, api.connect)
        threading.Thread(target=self.rec.serve_forever, daemon=True).start()
        self.addCleanup(self.rec.server_close); self.addCleanup(self.rec.shutdown)
    def ask(self, method='POST', path='/v1/messages?beta=true', body=None, headers={}):
        c = UnixHTTP(self.sock)
        c.request(method, path, body=json.dumps(body or {'messages': []}) if method == 'POST' else None, headers=headers)
        r = c.getresponse(); b = r.read(); c.close(); return r, b
    def records(self):
        self.assertTrue(self.rec.wait_idle(20))
        return [json.load(open(os.path.join(self.out, f))) for f in sorted(os.listdir(self.out))]

    def test_adds_token_and_never_records_it(self):
        api = FakeAPI(); self.start(api)
        r, b = self.ask(body={'messages': [], 'metadata': {'user_id': 'account-PRIVATE'}},
                        headers={'Authorization': 'Bearer placeholder', 'X-Api-Key': 'k', 'Cookie': 'c', 'X-Odd': 'odd-PRIVATE'})
        self.assertEqual(r.status, 200); self.assertIsNone(r.getheader('anthropic-organization-id'))
        h = {k.lower(): v for k, v in api.seen[0][2].items()}
        self.assertEqual(h['authorization'], 'Bearer ' + TOKEN); self.assertNotIn('x-api-key', h); self.assertNotIn('cookie', h)
        rec, = self.records(); text = json.dumps(rec)
        for s in (TOKEN, 'PRIVATE', 'placeholder'): self.assertNotIn(s, text)
        self.assertEqual(rec['response_body'].encode(), b); self.assertTrue(rec['complete'])

    def test_token_echoed_upstream_is_not_recorded(self):
        self.start(FakeAPI(lambda r: TOKEN.encode())); self.ask()
        self.assertNotIn(TOKEN, json.dumps(self.records()))

    def test_only_model_calls(self):
        api = FakeAPI(); self.start(api)
        for m, p in (('POST', '/v1/files'), ('GET', '/v1/models'), ('POST', '/v1/messages/batches'), ('POST', '/v1/messages/../files'),
                     ('POST', '/v1/messages?x=1'), ('GET', 'http://example.com/'), ('DELETE', '/v1/messages')):
            self.assertEqual(self.ask(m, p)[0].status, 403, p)
        self.assertEqual(api.seen, []); self.assertEqual(len(self.records()), 7)

    def test_truncated_response_is_recorded(self):
        self.start(FakeAPI(cut=True))
        try: self.ask()
        except http.client.HTTPException: pass
        rec, = self.records(); self.assertFalse(rec['complete']); self.assertIn('message_stop', rec['response_body'])

    def test_agent_hanging_up_does_not_lose_the_answer(self):
        go = threading.Event()
        self.start(FakeAPI(lambda r: (go.wait(10), b'x' * 5_000_000)[1]))
        s = socket.socket(socket.AF_UNIX); s.connect(self.sock)
        s.sendall(b'POST /v1/messages HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\n\r\n{}'); s.close(); go.set()
        import time; time.sleep(.3)
        rec, = self.records(); self.assertEqual(len(rec['response_body']), 5_000_000)
        self.assertIn('closed', rec['error'])

    def test_limit_of_model_calls(self):
        api = FakeAPI(); self.start(api); self.rec.max_exchanges = 2
        self.assertEqual([self.ask()[0].status for _ in range(4)], [200, 200, 403, 403]); self.assertEqual(len(api.seen), 2)

    def test_upstream_down_is_recorded(self):
        class Down:
            def connect(self): raise ConnectionRefusedError
        self.start(Down()); self.assertEqual(self.ask()[0].status, 502)
        self.assertEqual(self.records()[0]['status'], 502)


if __name__ == '__main__': unittest.main()
