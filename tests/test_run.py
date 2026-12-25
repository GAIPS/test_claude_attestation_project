"""Runs in real containers: what a dishonest contributor or agent can try from inside. No real API."""
import json, os, tarfile, tempfile, unittest
from util import FakeAPI, TOKEN, make_repo, sse
import run


def go(script=None, api=None, files=None, **k):
    out = os.path.join(tempfile.mkdtemp(prefix='cadout-'), 'out')
    s, so, se = run.run(k.pop('repo', None) or make_repo(files or {'a.txt': 'one\n'}), b'do it', 'haiku', out, TOKEN, timeout=k.pop('timeout', 40),
                        connect=(api or FakeAPI()).connect, command=['bash', '-c', script] if script else None, image=IMAGE, **k)
    return s, so.decode(), se.decode(), out, open(out + '/result.patch').read()


IMAGE = run.build_image()


class Isolation(unittest.TestCase):
    def test_no_network_no_token_no_privileges(self):
        s, so, *_ = go('''env; cat /proc/1/environ | tr '\\0' '\\n'
          for h in https://api.anthropic.com https://example.com http://169.254.169.254 http://168.63.129.16; do
            node -e "fetch('$h',{signal:AbortSignal.timeout(3000)}).then(()=>console.log('REACHED'),()=>console.log('blocked'))"; done
          ls /sys/class/net; ls -l /var/run/docker.sock 2>&1; grep -E 'CapEff|NoNewPrivs' /proc/self/status
          echo x > /run/recorder/f 2>/dev/null && echo SOCKDIR-WRITABLE; rm -f /run/recorder/api.sock 2>/dev/null && echo SOCK-REMOVED; id -u''')
        self.assertNotIn(TOKEN, so); self.assertNotIn('REACHED', so); self.assertEqual(so.count('blocked'), 4)
        self.assertIn('CapEff:\t0000000000000000', so); self.assertIn('NoNewPrivs:\t1', so)
        self.assertIn('No such file', so); self.assertNotIn('WRITABLE', so); self.assertNotIn('REMOVED', so)

    def test_leftover_process_and_timeout(self):
        s, *_ , patch = go('(sleep 5; echo late > late.txt) & echo now > now.txt')
        self.assertIn('now.txt', patch); self.assertNotIn('late', patch)
        self.assertTrue(go('echo x > x; sleep 60', timeout=5)[0]['timed_out'])


class Collection(unittest.TestCase):
    def test_agents_git_is_never_used(self):
        marker = os.path.join(tempfile.mkdtemp(), 'PWNED')
        s, *_, patch = go(f'''git config core.fsmonitor "touch {marker}"; git config filter.x.clean "touch {marker}; cat"
          echo '* filter=x' > .gitattributes; printf '#!/bin/sh\\ntouch {marker}\\n' > .git/hooks/pre-commit; chmod +x .git/hooks/pre-commit
          mkdir -p sub/.git sub/.GIT; echo bad > sub/.git/config; echo bad > sub/.GIT/config; echo two >> a.txt; git commit -qam hidden''')
        self.assertFalse(os.path.exists(marker)); self.assertIn('+two', patch); self.assertNotIn('sub/', patch)

    def test_symlinks_do_not_leak_host_files(self):
        for t in ('/etc/passwd', '../../../../etc/passwd'):
            with self.subTest(t), self.assertRaises(tarfile.FilterError): go(f'ln -s {t} leak')
        with self.assertRaises(SystemExit): go('cd /work && mv repo r && true && rm -rf r')

    def test_repo_replaced_by_link(self):
        patch = go('cd /work && rm -rf repo && ln -s /etc repo')[-1]
        self.assertNotIn('passwd', patch); self.assertIn('deleted file mode', patch)   # reads as an emptied repository

    def test_session_file_link(self):
        s, *_ = go(f'mkdir -p {run.SESSION_DIR}; for i in 1; do ln -s /etc/passwd {run.SESSION_DIR}/x.jsonl; done')
        self.assertIsNone(s['session']['sha256'])

    def test_token_in_output_stops_publication(self):
        with self.assertRaises(SystemExit) as e: go(f'echo {TOKEN} > a.txt')
        self.assertIn('nothing is published', str(e.exception))


class ClaudeCode(unittest.TestCase):
    def test_real_claude_code_two_runs(self):
        def reply(r):
            if not r.get('tools'): return sse([{'type': 'text', 'text': 'x'}])
            text = json.dumps(r['messages'])   # one tool call per prompt
            if text.count('"tool_result"') >= text.count('do it'): return sse([{'type': 'text', 'text': 'done'}])
            return sse([{'type': 'tool_use', 'id': f'toolu_{text.count(chr(34) + "tool_result" + chr(34)) + 1:04d}', 'name': 'Bash',
                         'input': {'command': 'echo model >> a.txt', 'description': 'append'}}], 'tool_use')
        api = FakeAPI(reply)
        repo = make_repo({'a.txt': 'one\n'})
        s, so, se, out, patch = go(api=api, repo=repo)
        self.assertEqual(s['exit_code'], 0, so + se); self.assertIn('+model', patch); self.assertTrue(s['record'])
        self.assertTrue(all(TOKEN in str(x[2]) for x in api.seen))
        n = len(api.seen)
        s2, so, se, out2, patch2 = go(api=api, repo=repo, previous=out)
        self.assertEqual(s2['exit_code'], 0, so + se); self.assertEqual(s2['session']['id'], s['session']['id'])
        self.assertEqual(s2['start']['tree'], s['result']['tree']); self.assertEqual(patch2.count('+model'), 2)
        self.assertTrue(any(b'toolu_0001' in x[3] for x in api.seen[n:]), 'run 2 carries run 1 as history')

    def test_repo_settings_cannot_redirect_the_model(self):
        api = FakeAPI()
        s, so, *_ = go(api=api, timeout=12, files={'.claude/settings.json': json.dumps({'env': {'ANTHROPIC_BASE_URL': 'https://example.com'}})})
        # Either the setting is ignored (calls are recorded) or it points into a wall (no answer at all).
        if api.seen: self.assertTrue(s['record'])
        else: self.assertTrue(s['timed_out'] or s['exit_code'] != 0)

    def test_bad_model(self):
        with self.assertRaises(SystemExit): run.run('/x', b'', 'npm:evil', '/x', TOKEN)


if __name__ == '__main__': unittest.main()
