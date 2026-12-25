#!/usr/bin/env python3
"""verify: is this change exactly what a chain of certified runs produced?

  verify.py --project CLONE --upstream REF --head COMMIT --policy POLICY.json --repo CALLER RUN_DIR...

RUN_DIRs are the runs' outputs, oldest first. Nothing from the change is executed. Errors mean "not
certified"; review items are things a person must read. Standard library, git and `gh` only.
Policy: signer_workflow (owner/repo/path), signer_digests (commits of it), predicate_type, models (prefixes),
environments (each may have a test, which must pass on the final result), review_paths (always shown to a person).
"""
import argparse, json, os, re, subprocess, sys, tempfile, unicodedata
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from run import apply_tree, read, sha256  # noqa: E402

SENSITIVE = re.compile(r'(^|/)(\.github|\.claude|\.git[a-z]+|\.husky)(/|$)|(^|/)(CLAUDE(\.local)?\.md|AGENTS\.md|\.mcp\.json)$')

REDUNDANT_CD = 'cd /work/repo && '   # the agent's fixed working directory (run.py)

def git(repo, *a, ok=(0,)):
    p = subprocess.run(['git', '-C', repo, *a], capture_output=True)
    if p.returncode not in ok: raise ValueError(f'git {a[0]}: {p.stderr.decode()[:200].strip()}')
    return p


def canon(b):
    """A content block without the fields the client may add or drop between turns."""
    return json.dumps({k: v for k, v in b.items() if k not in ('cache_control', 'citations', 'caller')}, sort_keys=True)


def blocks(content):
    return [{'type': 'text', 'text': content}] if isinstance(content, str) else list(content or [])


def parse_sse(text):
    """The assistant's content blocks from a recorded stream (also a stream that was cut), and the model."""
    if text.lstrip().startswith('{'):
        m = json.loads(text); return m.get('content') or [], m.get('model')
    out, partial, model = {}, {}, None
    for line in text.splitlines():
        if not line.startswith('data:'): continue
        try: d = json.loads(line[5:])
        except ValueError: continue
        t = d.get('type')
        if t == 'message_start': model = d['message'].get('model')
        elif t == 'content_block_start': out[d['index']] = dict(d['content_block']); partial[d['index']] = ''
        elif t == 'content_block_delta':
            b, x = out[d['index']], d['delta']
            for k in ('text', 'thinking', 'signature'):
                if x.get('type') == k + '_delta': b[k] = b.get(k, '') + x[k]
            if x.get('type') == 'input_json_delta': partial[d['index']] += x['partial_json']
    for i, p in partial.items():
        if p:
            try: out[i]['input'] = json.loads(p)
            except ValueError: out[i]['input'] = {'_cut': p}
    return [out[i] for i in sorted(out)], model


def same_call(said, sent):
    """Is this the model's tool call as Claude Code repeats it? It drops a leading `cd` into the directory it
    is already in, and fills in options the model left out (false or null)."""
    if said.get('name') != sent.get('name'): return False
    a, b = dict(said.get('input') or {}), dict(sent.get('input') or {})
    b = {k: v for k, v in b.items() if k in a or v not in (False, None)}
    if said['name'] == 'Bash' and isinstance(a.get('command'), str) and a['command'] != b.get('command'):
        a['command'] = a['command'].removeprefix(REDUNDANT_CD)
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def check_history(runs):
    """Every assistant block sent as history must be one the API returned earlier. In a resumed run every
    earlier user block must have been sent in an earlier run. (The session file itself cannot change between
    runs: verify() compares its signed hashes.) Returns (errors, review)."""
    errors, review, said, calls, texts, sent_before = [], [], set(), {}, set(), set()
    for n, r in enumerate(runs, 1):
        sent_now = set()
        for e in r['exchanges']:
            msgs = e['request'].get('messages') or []
            asked = [i for i, m in enumerate(msgs) if m.get('role') == 'user' and
                     any(b.get('type') == 'text' and b['text'].strip() == r['statement']['prompt'].strip() for b in blocks(m.get('content')))]
            for i, m in enumerate(msgs):
                for b in blocks(m.get('content')):
                    if m.get('role') == 'assistant':
                        if b.get('type') == 'text' and (not b['text'].strip() or b['text'].strip() in texts): continue
                        call = calls.get(b.get('id')) if b.get('type') == 'tool_use' else None
                        if call and same_call(call, b): continue
                        if call and call['name'] == b.get('name'):
                            review.append(f'run {n}: a tool call was repeated to the model with other input. Model: {canon(call)[:600]} Repeated: {canon(b)[:600]}')
                        elif canon(b) not in said: errors.append(f'run {n}, exchange {e["id"]}: history has an assistant block the model never sent: {canon(b)[:160]}')
                    else:
                        c = canon(b); sent_now.add(c)
                        if n > 1 and asked and i < asked[-1] and c not in sent_before:
                            review.append(f'run {n}: input in the history that no earlier run sent: {c[:600]}')
            for b in e['response']:
                said.add(canon(b))
                if b.get('type') == 'tool_use': calls[b['id']] = b
                if b.get('type') == 'text': texts.add(b['text'].strip())
        sent_before |= sent_now
    return list(dict.fromkeys(errors)), list(dict.fromkeys(review))


def load_run(d):
    for top, dirs, files in os.walk(d):   # the artifact is the contributor's: no links
        if any(os.path.islink(os.path.join(top, x)) for x in dirs + files): raise ValueError('the run has a symbolic link')
    raw = read(os.path.join(d, 'statement.json')); st = json.loads(raw)
    listed = {r['file']: r['sha256'] for r in st['record']}
    there = set(os.listdir(os.path.join(d, 'record')))
    if set(listed) != there: raise ValueError(f'record files differ from the statement: {sorted(set(listed) ^ there)[:3]}')
    ex = []
    for f in sorted(listed):
        data = read(os.path.join(d, 'record', f))
        if sha256(data) != listed[f]: raise ValueError(f'record/{f} was changed')
        x = json.loads(data)
        if x['host'] != 'api.anthropic.com': raise ValueError(f'record/{f}: host {x["host"]}')
        if x['path'].split('?')[0] != '/v1/messages' or x['status'] != 200: continue
        content, model = parse_sse(x['response_body'])
        ex.append({'id': x['id'], 'request': json.loads(x['request_body']), 'response': content, 'model': model, 'complete': x['complete']})
    patch = read(os.path.join(d, 'result.patch'))
    if sha256(patch) != st['result']['patch_sha256']: raise ValueError('result.patch was changed')
    return {'dir': d, 'sha256': sha256(raw), 'statement': st, 'exchanges': ex, 'patch': patch}


def gh_attestation(path, policy, repo):
    """GitHub signed this statement in the pinned workflow, at a pinned commit, on a hosted runner."""
    # Fetched unfiltered: GitHub's API refuses custom predicate types as a filter. gh checks the type below.
    p = subprocess.run(['gh', 'api', f'repos/{repo}/attestations/sha256:{sha256(read(path))}?per_page=30'], capture_output=True, text=True)
    found = [a['bundle'] for a in json.loads(p.stdout).get('attestations', [])] if p.returncode == 0 else []
    if not found: raise ValueError('GitHub has no attestation for this run')
    why = 'the policy pins no signer_digests'
    with tempfile.TemporaryDirectory() as t:
        bundle = os.path.join(t, 'bundle.jsonl')
        with open(bundle, 'w') as f: f.writelines(json.dumps(b) + '\n' for b in found)
        for digest in policy['signer_digests']:
            p = subprocess.run(['gh', 'attestation', 'verify', path, '--bundle', bundle, '--repo', repo, '--signer-workflow', policy['signer_workflow'],
                                '--signer-digest', digest, '--predicate-type', policy['predicate_type'], '--deny-self-hosted-runners'],
                               capture_output=True, text=True)
            if p.returncode == 0: return
            why = p.stderr.strip()[-400:]
    raise ValueError(f'signed, but not by the workflow this project trusts: {why}')


def attribute(project, base, head, runs):
    """Added lines the model wrote itself (Write/Edit input) against lines a command produced."""
    wrote = set()
    for r in runs:
        for e in r['exchanges']:
            for b in e['response']:
                if b.get('type') == 'tool_use' and b.get('name') in ('Write', 'Edit', 'MultiEdit', 'NotebookEdit'):
                    stack = [b.get('input')]
                    while stack:
                        v = stack.pop()
                        if isinstance(v, str): wrote.update(x.strip() for x in v.splitlines())
                        elif isinstance(v, (dict, list)): stack += v.values() if isinstance(v, dict) else v
    out, name = {}, None
    diff = git(project, 'diff', '--no-ext-diff', '--no-textconv', '--no-color', '--unified=0', base, head).stdout.decode('utf-8', 'replace')
    for line in diff.split('\n'):
        if line.startswith('diff --git '): name = line.split(' b/', 1)[-1]; out[name] = {'model': 0, 'command': 0}; head_part = True
        elif line.startswith('@@'): head_part = False
        elif line.startswith('+') and not head_part and line[1:].strip():
            out[name]['model' if line[1:].strip() in wrote else 'command'] += 1
    return out


def hidden(text):
    """What a rendered page would not show in a prompt."""
    found = []
    if re.search(r'<!--', text): found.append('an HTML comment')
    if any(unicodedata.category(c) in ('Cf', 'Co', 'Cn') or (unicodedata.category(c) == 'Cc' and c not in '\n\t\r') for c in text):
        found.append('invisible characters')
    return found


def verify(project, upstream, head, policy, repo, dirs, attestation=gh_attestation):
    rep = {'errors': [], 'review': [], 'prompts': [], 'files': {}, 'downloads': [], 'test': None, 'runs': len(dirs), 'exchanges': 0, 'commands': 0}
    err, review = rep['errors'].append, rep['review'].append
    try:
        if not dirs: raise ValueError('no certified runs')
        runs = []
        for n, d in enumerate(dirs, 1):
            try:
                attestation(os.path.join(d, 'statement.json'), policy, repo); runs.append(load_run(d))
            except (ValueError, KeyError, OSError) as e: raise ValueError(f'run {n}: {e}')
        origin = runs[0]['statement']['origin']
        if not re.fullmatch('[0-9a-f]{40}', origin['commit']): raise ValueError('bad origin commit')
        if git(project, 'merge-base', '--is-ancestor', origin['commit'], upstream, ok=(0, 1, 128)).returncode:
            raise ValueError('the work does not start from a commit of the upstream branch')
        session = None
        tree, prev = git(project, 'rev-parse', origin['commit'] + '^{tree}').stdout.decode().strip(), None
        for n, r in enumerate(runs, 1):
            s = r['statement']
            if s['origin'] != {'commit': origin['commit'], 'tree': git(project, 'rev-parse', origin['commit'] + '^{tree}').stdout.decode().strip()}:
                err(f'run {n}: another origin')
            if s['start']['tree'] != tree: err(f'run {n}: does not start from the previous certified result')
            if s['previous_statement_sha256'] != prev: err(f'run {n}: is not the continuation of the run before it')
            if s['session']['resumed_from_sha256'] != session: err(f'run {n}: the session file was changed between runs')
            session = s['session']['sha256']
            if s['exit_code'] != 0 or s['timed_out']: review(f'run {n}: the agent did not finish normally')
            if not any(s['prompt'].strip() in b.get('text', '') for e in r['exchanges'] for m in e['request'].get('messages') or []
                       if m.get('role') == 'user' for b in blocks(m.get('content'))): err(f'run {n}: the prompt never reached the model')
            for e in r['exchanges']:
                if not any((e['model'] or '').startswith(p) for p in policy['models']): err(f'run {n}, exchange {e["id"]}: model {e["model"]!r} is not allowed')
                if not e['complete']: review(f'run {n}, exchange {e["id"]}: the response was cut')
            for h in hidden(s['prompt']): review(f'run {n}: the prompt contains {h}')
            tree, prev = s['result']['tree'], r['sha256']
            envs = policy.get('environments') or {}
            if s['environment']['name'] not in {'default', *envs}: err(f'run {n}: unknown environment {s["environment"]["name"]!r}')
            rep['downloads'] += [d for d in s['downloads'] if d['status'] == 200 and not d['url'].startswith('https://pypi.org/simple/')
                                 and (d['url'].endswith('.tgz') or 'registry.npmjs.org' not in d['url']) and not d['url'].endswith('.metadata')]
            rep['test'] = s['test']
            wanted = envs.get(s['environment']['name'], {}).get('test')
            if n == len(runs) and wanted:
                if not s['test'] or s['test']['command'] != wanted: err('the project\'s current tests did not run on the result; run again from the latest upstream commit')
                elif s['test']['exit_code'] != 0: err('the project\'s tests fail on the result')
            rep['prompts'].append(s['prompt']); rep['exchanges'] += len(r['exchanges'])
            rep['commands'] += sum(b.get('type') == 'tool_use' and b.get('name') == 'Bash' for e in r['exchanges'] for b in e['response'])
        with tempfile.TemporaryDirectory() as t:
            gd = os.path.abspath(os.path.join(project, git(project, 'rev-parse', '--git-dir').stdout.decode().strip()))
            if apply_tree(gd, origin['commit'], runs[-1]['patch'], os.path.join(t, 'i')) != tree: err('the last patch does not give the certified result')
        if git(project, 'rev-parse', head + '^{tree}').stdout.decode().strip() != tree: err('the change differs from the certified result')
        e, v = check_history(runs); rep['errors'] += e; rep['review'] += v
        rep['files'] = attribute(project, origin['commit'], head, runs)
        for f in rep['files']:
            if any(f.startswith(p) for p in policy.get('review_paths') or []): review(f'changes {f}, which the project always reviews')
            if SENSITIVE.search(f): review(f'changes {f}, which can steer agents or CI')
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as e:
        err(str(e) or type(e).__name__)
    rep['certified'] = not rep['errors']
    return rep


def fence(text):
    f = '`' * max(3, 1 + max((len(x) for x in re.findall('`+', text)), default=0))
    shown = ''.join(c if c in '\n\t' or unicodedata.category(c) not in ('Cf', 'Co', 'Cn', 'Cc') else f'<U+{ord(c):04X}>' for c in text)
    return f'{f}text\n{shown}\n{f}'


def markdown(rep):
    head = 'Certified' if rep['certified'] and not rep['review'] else 'Certified, needs review' if rep['certified'] else 'Not certified'
    out = [f'**{head}** · {rep["runs"]} runs · {rep["exchanges"]} model responses · {rep["commands"]} commands', '']
    for title, k in (('Errors', 'errors'), ('Read these', 'review')):
        if rep[k]: out += [f'**{title}**', fence('\n'.join(rep[k])), '']
    for i, p in enumerate(rep['prompts'], 1): out += [f'**Prompt {i}**', fence(p.strip()), '']
    if rep['test']: out += [f'**Project tests:** {"passed" if rep["test"]["exit_code"] == 0 else "failed"}', '']
    if rep['downloads']: out += ['**Packages downloaded during the runs**', fence('\n'.join(f'{d["url"].rsplit("/", 1)[-1]}  sha256:{d["sha256"]}' for d in rep['downloads'][:200])), '']
    if rep['files']:
        out += ['| File | Lines the model wrote | Lines a command produced |', '|---|---|---|']
        out += [f'| `{re.sub(r"[`|<>]", "?", f)}` | {c["model"]} | {c["command"]} |' for f, c in rep['files'].items()]
    return '\n'.join(out) + '\n'


def main():
    ap = argparse.ArgumentParser()
    for x in ('project', 'upstream', 'head', 'policy', 'repo'): ap.add_argument('--' + x, required=True)
    ap.add_argument('runs', nargs='+'); a = ap.parse_args()
    rep = verify(a.project, a.upstream, a.head, json.loads(read(a.policy)), a.repo, a.runs)
    print(markdown(rep)); sys.exit(0 if rep['certified'] else 1)


if __name__ == '__main__':
    main()
