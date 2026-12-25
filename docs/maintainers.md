# For maintainers

Your project decides **where the agent works** (a Docker image), **what it may download** and **which tests must pass**. Contributors only choose one of your environments by name.

## Define environments
In `.github/certified-agent.json`:

```json
{
 "environments": {
  "default": {
   "dockerfile": ".github/certified-agent/python.Dockerfile",
   "packages": ["pypi"],
   "test": "python -m pytest -q python"
  },
  "node": {
   "dockerfile": ".github/certified-agent/node.Dockerfile",
   "packages": ["npm"],
   "test": "node --test js/*.test.js"
  }
 },
 "review_paths": ["python/test_"]
}
```

| Key | Meaning | If left out |
|---|---|---|
| `dockerfile` | Your image. Any glibc base (Debian, Ubuntu, …) with `bash` and `git`; not Alpine. It is built from the repository's files, so `COPY requirements.txt` works. | a small image with Node, Python and git |
| `packages` | Registries the agent may download from while it works: `pypi`, `npm`. Each download is recorded with its hash. | no downloads |
| `test` | Run on the final result in a fresh container with no network. It must pass. | no tests |
| `review_paths` | Path prefixes a person must always look at, such as your tests. | none |

The same file holds the trust settings: `signer_workflow`, `signer_digests` (the exact commit of the workflow you trust), `predicate_type` and `models`.

A complete example is in `examples/project/`.

## Try them
```
certify check          # every environment
certify check node     # one
```
This builds the image and runs your tests on the current commit. It needs Docker, but no model and no token.

## Good to know
- **Put dependencies in the image.** The build has network access, so installing there is faster and keeps runs predictable. Use `packages` only if the agent may try new ones.
- **A new dependency needs two steps.** Tests run in your image, so merge the Dockerfile or requirements change first.
- **Pin the base image** by digest (`FROM python:3.13-slim@sha256:…`), so that every run uses the same one.
- **Nobody can swap the environment.** It is read from the upstream commit the work starts from. A change to it in a pull request has no effect on that pull request's runs.
- **The agent runs as user 1000** without root, so install system packages in the Dockerfile.
- **Put your test files in `review_paths`.** Otherwise the agent could make a failing test pass by editing it, and nobody would be told.

## Turn on the check
Copy `certify.yml`, `pr.yml` and `verify.yml` to `.github/workflows/`. Each pull request then gets a commit status named `certified` and a report.

Review any pull request that touches `.github/` by hand, whatever its checks say: a pull request can add its own workflow with a job of the same name.
