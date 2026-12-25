#!/usr/bin/env python3
"""run: one certified agent run on a trusted runner.

  CLAUDE_CODE_OAUTH_TOKEN=... run.py --base CHECKOUT --prompt FILE --model haiku --out DIR
                                     [--resume SESSION.jsonl --session ID]

Starts the recorder (this process, outside the container), runs Claude Code in a container with no
network and no credential, then collects the result. Nothing the agent leaves behind is executed:
files leave the container as a tar, and git runs with its own clean repository.

OUT gets statement.json (what is attested), result.patch, session.jsonl and record/*.json.
"""
import argparse, base64, hashlib, io, json, os, re, subprocess, sys, tarfile, tempfile, threading, uuid
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
import recorder  # noqa: E402

MODELS = ('haiku', 'sonnet', 'opus')
PLACEHOLDER = 'placeholder-the-recorder-adds-the-real-one'
SESSION_DIR = '/home/node/.claude/projects/-work-repo'
MAX_RESULT = 512 << 20
ENV = {'ANTHROPIC_BASE_URL': 'http://127.0.0.1:8787', 'CLAUDE_CODE_OAUTH_TOKEN': PLACEHOLDER,
       'DISABLE_AUTOUPDATER': '1', 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1'}


def read(path):
    with open(path, 'rb') as f: return f.read()


def sha256(b): return hashlib.sha256(b).hexdigest()


def sh(*a, **k):
    return subprocess.run(a, check=True, stdout=subprocess.PIPE, **k).stdout


def git(gitdir, *a, worktree=None, **k):
    env = {'PATH': os.environ['PATH'], 'HOME': '/nonexistent', 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_DIR': gitdir, 'GIT_ATTR_NOSYSTEM': '1'}
    if worktree: env['GIT_WORK_TREE'] = worktree
    return sh('git', *a, env=env, cwd=worktree or '/', **k)


def build_image():
    return sh('docker', 'build', '-q', os.path.join(HERE, 'image')).decode().strip()


def input_tar(repo, prompt, session, session_id):
    """/work/repo, /work/prompt.txt and the session file, all owned by the container's user."""
    buf = io.BytesIO()
    def own(t):
        t.uid = t.gid = 1000; t.uname = t.gname = ''
        return t
    with tarfile.open(fileobj=buf, mode='w') as t:
        def add(name, data):
            i = own(tarfile.TarInfo(name)); i.size = len(data); i.mode = 0o644
            t.addfile(i, io.BytesIO(data))
        t.add(repo, 'work/repo', filter=own)
        add('work/prompt.txt', prompt)
        if session is not None:
            parts = SESSION_DIR.strip('/').split('/')
            for n in range(3, len(parts) + 1):
                i = own(tarfile.TarInfo('/'.join(parts[:n]))); i.type = tarfile.DIRTYPE; i.mode = 0o755
                t.addfile(i)
            add(f'{SESSION_DIR.strip("/")}/{session_id}.jsonl', session)
    return buf.getvalue()


def copy_out(cid, path, limit=MAX_RESULT):
    """A path in the stopped container as tar bytes, or None if it is not there."""
    p = subprocess.Popen(['docker', 'cp', f'{cid}:{path}', '-'], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    with p.stdout: data = p.stdout.read(limit + 1)
    if len(data) > limit:
        p.kill(); p.wait()
        raise SystemExit(f'{path} is larger than {limit} bytes')
    return data if p.wait() == 0 else None


def unpack(tar, dest):
    """Unpack the agent's files. Skips every .git (it is the agent's); the 'data' filter refuses
    absolute paths, links that lead outside and special files."""
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        for m in t:
            parts = m.name.split('/')[1:]
            if not parts or any(re.sub(r'[ .]+$', '', p).lower() == '.git' for p in parts): continue
            if '..' in parts: raise SystemExit(f'bad path from the agent: {m.name!r}')
            t.extract(m.replace(name='/'.join(parts), deep=False), dest, filter='data')


def one_file(tar, limit=50 << 20):
    """The single regular file in a tar (never a link the agent planted)."""
    if not tar: return None
    with tarfile.open(fileobj=io.BytesIO(tar)) as t:
        m = t.next()
        return t.extractfile(m).read() if m and m.isreg() and m.size <= limit else None


def assert_no_token(out, token):
    forms = {token.encode(), base64.b64encode(token.encode()).rstrip(b'=')}
    for d, _, files in os.walk(out):
        for f in files:
            data = read(os.path.join(d, f))
            if any(x in data for x in forms):
                raise SystemExit(f'STOP: the login token appears in {f}; nothing is published')


def run(base, prompt, model, out, token, session=None, session_id=None, timeout=2700,
        connect=recorder.tls_connection, command=None, image=None):
    """command/connect/image are for the tests; main() never sets them."""
    if model not in MODELS: raise SystemExit(f'model must be one of {", ".join(MODELS)}')
    if (session is None) != (session_id is None): raise SystemExit('resuming needs the session file and its id')
    sid = str(uuid.UUID(session_id)) if session_id else str(uuid.uuid4())
    os.makedirs(out)
    recdir = os.path.join(out, 'record')
    image = image or build_image()
    with tempfile.TemporaryDirectory(prefix='cad-') as tmp:
        sockdir, clean, tree = (os.path.join(tmp, x) for x in ('sock', 'clean.git', 'tree'))
        os.mkdir(sockdir); os.chmod(sockdir, 0o755); os.mkdir(tree)
        sh('git', 'clone', '--quiet', '--bare', '--no-hardlinks', base, clean)
        start = sh('git', '-C', base, 'rev-parse', 'HEAD').decode().strip()
        start_tree = git(clean, 'rev-parse', start + '^{tree}').decode().strip()
        work = os.path.join(tmp, 'work')
        sh('git', 'clone', '--quiet', '--no-hardlinks', clean, work)
        sh('git', '-C', work, 'checkout', '--quiet', '-B', 'agent', start)
        sh('git', '-C', work, 'remote', 'remove', 'origin')
        rec = recorder.Recorder(os.path.join(sockdir, 'api.sock'), recdir, token, connect)
        threading.Thread(target=rec.serve_forever, daemon=True).start()
        resume = ['--resume', sid] if session is not None else ['--session-id', sid]
        cmd = command or ['claude', '-p', *resume, '--model', model, '--permission-mode', 'bypassPermissions',
                          '--output-format', 'json', '--max-turns', '100', '--setting-sources', 'project', '--strict-mcp-config']
        cid = sh('docker', 'create', '--network', 'none', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                 '--security-opt', 'label=disable', '--pids-limit', '1024', '--memory', '6g', '--init',
                 '-v', f'{sockdir}:/run/recorder:ro', *[x for k, v in ENV.items() for x in ('-e', f'{k}={v}')],
                 image, *cmd).decode().strip()
        try:
            sh('docker', 'cp', '-', f'{cid}:/', input=input_tar(work, prompt, session, sid))
            timed_out = False
            try:
                p = subprocess.run(['docker', 'start', '-a', cid], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=timeout)
                code, stdout, stderr = p.returncode, p.stdout, p.stderr
            except subprocess.TimeoutExpired as e:
                timed_out, code, stdout, stderr = True, None, e.stdout or b'', e.stderr or b''
            subprocess.run(['docker', 'kill', cid], capture_output=True)   # no effect if it has exited
            idle = rec.wait_idle(120)
            rec.shutdown(); rec.server_close()
            if not idle: raise SystemExit('the recorder still has open exchanges')
            files = copy_out(cid, '/work/repo')
            if files is None: raise SystemExit('the agent removed its repository')
            unpack(files, tree)
            new_session = one_file(copy_out(cid, f'{SESSION_DIR}/{sid}.jsonl'))
        finally:
            subprocess.run(['docker', 'rm', '-f', cid], capture_output=True)
        git(clean, 'config', 'core.bare', 'false')
        git(clean, 'read-tree', start, worktree=tree)
        git(clean, 'add', '-A', worktree=tree)
        result_tree = git(clean, 'write-tree', worktree=tree).decode().strip()
        patch = git(clean, 'diff', '--binary', '--no-ext-diff', '--no-textconv', start_tree, result_tree)
        version = json.loads(read(os.path.join(HERE, 'image', 'package.json')))['dependencies']
    def save(name, data):
        with open(os.path.join(out, name), 'wb') as f: f.write(data)
        return sha256(data)
    statement = {
        'version': 1, 'agent': version, 'image': image, 'model': model, 'api_host': recorder.API_HOST,
        'prompt': prompt.decode('utf-8'), 'exit_code': code, 'timed_out': timed_out,
        'start': {'commit': start, 'tree': start_tree},
        'result': {'tree': result_tree, 'patch_sha256': save('result.patch', patch)},
        'session': {'id': sid, 'resumed_from_sha256': sha256(session) if session is not None else None,
                    'sha256': save('session.jsonl', new_session) if new_session else None},
        'record': [{'file': f, 'sha256': sha256(read(os.path.join(recdir, f)))}
                   for f in sorted(os.listdir(recdir))]}
    save('statement.json', json.dumps(statement, ensure_ascii=False, indent=1).encode())
    save('agent-stdout.txt', stdout)
    assert_no_token(out, token)
    return statement, stdout, stderr


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', required=True); ap.add_argument('--prompt', required=True)
    ap.add_argument('--model', default='haiku'); ap.add_argument('--out', required=True)
    ap.add_argument('--resume'); ap.add_argument('--session')
    a = ap.parse_args()
    token = os.environ.pop('CLAUDE_CODE_OAUTH_TOKEN', '').strip()   # popped: no child process inherits it
    if len(token) < 20 or not re.fullmatch(r'[\x21-\x7e]+', token):
        raise SystemExit('CLAUDE_CODE_OAUTH_TOKEN is missing or malformed')
    s, stdout, stderr = run(a.base, read(a.prompt), a.model, a.out, token,
                            read(a.resume) if a.resume else None, a.session)
    print(f'exit={s["exit_code"]} exchanges={len(s["record"])} result={s["result"]["tree"]}')
    if s['exit_code'] != 0: raise SystemExit('the agent did not finish')


if __name__ == '__main__':
    main()
