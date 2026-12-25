"""Project-defined environments: custom images, registries, project tests. Registry tests use the real PyPI and npm."""
import json, os, shutil, subprocess, tempfile, threading, unittest
from util import FakeAPI, ROOT, TOKEN, make_repo
import packages, run, verify


def project(change=None):
    files, top = {}, os.path.join(ROOT, 'examples', 'project')
    for d, _, fs in os.walk(top):
        for f in fs: files[os.path.relpath(os.path.join(d, f), top)] = run.read(os.path.join(d, f)).decode()
    if change: change(files)
    return make_repo(files)


def go(script, name='default', repo=None, **k):
    out = os.path.join(tempfile.mkdtemp(prefix='cadenv-'), 'out')
    s, so, se = run.run(repo or project(), b'p', 'haiku', out, TOKEN, timeout=80, connect=FakeAPI().connect,
                        command=['bash', '-c', script], environment_name=name, **k)
    return s, so.decode() + se.decode(), out


class Python(unittest.TestCase):
    def test_packages_are_allowed_and_recorded(self):
        s, o, out = go('python -m pip install -q six==1.17.0 && python -c "import six; print(six.__version__)"; '
                       'curl -m 3 https://pypi.org; python - <<X\nimport urllib.request as u\n'
                       'for x in ("http://127.0.0.1:8788/npm/left-pad","http://127.0.0.1:8788/pypi/simple/../../x","https://pypi.org/simple/six/"):\n'
                       '  try: u.urlopen(x, timeout=3); print("REACHED", x)\n  except Exception as e: print("refused")\nX')
        self.assertIn('1.17.0', o); self.assertEqual(o.count('refused'), 3, o); self.assertNotIn('REACHED', o)
        got = [d for d in s['downloads'] if d['url'].endswith('.whl')]
        self.assertEqual(got[0]['sha256'], '4721f391ed90541fddacab5acf947aa0d3dc7d27b2e1e8eda2be8970586c3274')
        self.assertEqual(s['test']['exit_code'], 0, open(out + '/test-output.txt').read())


class ProjectTests(unittest.TestCase):
    def test_failing_test_cannot_be_hidden(self):
        s, _, out = go("echo 'def slug(t): return t' > python/slug.py; echo 'python/test_slug.py export-ignore' > .gitattributes; echo 'python/test_slug.py' > .gitignore")
        self.assertEqual(s['test']['exit_code'], 1, open(out + '/test-output.txt').read())

    def test_agent_cannot_change_its_environment(self):
        repo = project()
        s, _, out = go('echo \'{"environments":{"default":{"test":"true","packages":["npm"]}}}\' > .github/certified-agent.json; echo x > /opt/marker || echo RO', repo=repo)
        self.assertEqual(s['environment']['test'], 'python -m pytest -q python')
        s2, o, _ = go('env | grep -c npm_config; ls /opt', repo=repo, previous=self.with_session(out))
        self.assertEqual(s2['environment'], s['environment']); self.assertTrue(o.startswith('0'))

    def with_session(self, out):   # these runs use bash instead of Claude Code, so add the session file it would leave
        st = json.loads(run.read(out + '/statement.json')); open(out + '/session.jsonl', 'w').write('{}\n')
        st['session']['sha256'] = run.sha256(b'{}\n'); open(out + '/statement.json', 'w').write(json.dumps(st)); return out

    def test_verifier_uses_the_projects_tests(self):
        policy = {**json.loads(run.read(ROOT + '/examples/project/.github/certified-agent.json')), 'models': ['claude-'], 'signer_digests': []}
        repo = project(); s, _, out = go('echo "# x" >> python/test_slug.py', repo=repo)
        git = lambda *a: subprocess.run(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@localhost', *a], check=True)
        git('checkout', '-q', '-b', 'pr'); git('apply', '--index', out + '/result.patch'); git('commit', '-qm', 'x')
        def check(change=lambda s: None, p=policy):
            d = shutil.copytree(out, tempfile.mkdtemp() + '/r'); st = json.loads(run.read(d + '/statement.json')); change(st)
            with open(d + '/statement.json', 'w') as f: json.dump(st, f)
            r = verify.verify(repo, 'main', 'pr', p, 'c/r', [d], attestation=lambda *a: None); return ' '.join(r['errors']), ' '.join(r['review'])
        e, v = check(); self.assertNotIn('test', e); self.assertIn('always reviews', v)
        self.assertIn('tests fail', check(lambda s: s['test'].update(exit_code=1))[0])
        self.assertIn('did not run', check(lambda s: s.update(test=None))[0])
        self.assertIn('did not run', check(lambda s: s['test'].update(command='true'))[0])
        self.assertIn('unknown environment', check(lambda s: s['environment'].update(name='mine'))[0])


class Node(unittest.TestCase):
    def test_npm(self):
        s, o, out = go('cd /tmp && npm install --silent left-pad@1.3.0 && node -e "console.log(require(\'left-pad\')(1,3))"', 'node')
        self.assertIn('  1', o); self.assertTrue(any(d['url'].endswith('left-pad-1.3.0.tgz') for d in s['downloads']))
        self.assertEqual(s['test']['exit_code'], 0, open(out + '/test-output.txt').read())


class Config(unittest.TestCase):
    def bad(self, text, name='default', change=None):
        with self.assertRaises(SystemExit) as e: go('true', name, project(change))
        self.assertIn(text, str(e.exception))
    def test_mistakes_are_explained(self):
        def cfg(**e): return lambda f: f.update({'.github/certified-agent.json': json.dumps({'environments': {'default': e}})})
        self.bad('no environment', 'other'); self.bad('unknown keys', change=cfg(tests='x')); self.bad('packages can be', change=cfg(packages=['docker']))
        self.bad('bad dockerfile', change=cfg(dockerfile='../x')); self.bad('bad dockerfile', change=cfg(dockerfile='/etc/passwd')); self.bad('is not a file', change=cfg(dockerfile='nope'))
    def test_check_environment(self):
        self.assertEqual(run.check_environment(project(), 'default'), 0)
        self.assertEqual(run.check_environment(project(lambda f: f.update({'python/slug.py': 'slug = str\n'})), 'default'), 1)


if __name__ == '__main__': unittest.main()
