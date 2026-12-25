#!/bin/bash
# The agent's entry point: start the forwarder, then the command given.
export PATH="$PATH:/opt/agent/bin"
/opt/agent/bin/node /opt/agent/forward.js 2>/dev/null &
for _ in $(seq 100); do (exec 3<>/dev/tcp/127.0.0.1/8787) 2>/dev/null && break; sleep 0.05; done
cd /work/repo && exec "$@" < /work/prompt.txt
