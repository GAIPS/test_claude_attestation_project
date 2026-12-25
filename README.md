# test_claude_attestation_public
**Test repository.** An experiment in certified agent runs: a coding agent runs on a GitHub-hosted runner, in a container with no network and no login token. A recorder outside the container adds the contributor's credential, forwards model calls and records them, and GitHub signs a digest of the record.

- `runner/`: the recorder, the run script and the container image.
- `.github/workflows/certified-agent.yml`: the reusable workflow a contributor calls.
- `examples/caller.yml`: what the contributor's repository contains.
- `tests/`: attacks from inside the container.

Everything here, including prompts and run records, is public. Never put a token in a file, an issue or a prompt.
