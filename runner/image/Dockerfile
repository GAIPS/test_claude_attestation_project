# The agent, added on top of any environment (BASE). The environment needs glibc, bash and git.
ARG BASE
FROM node:24-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS toolkit
COPY package.json package-lock.json /opt/agent/
RUN cd /opt/agent && npm ci --no-audit --no-fund && mkdir bin && cp "$(command -v node)" bin/node && ln -s ../node_modules/.bin/claude bin/claude
COPY forward.js entry.sh /opt/agent/
RUN chmod 755 /opt/agent/entry.sh

FROM ${BASE}
USER 0:0
COPY --from=toolkit /opt/agent /opt/agent
RUN for t in bash git; do command -v $t >/dev/null || { echo "the environment has no $t" >&2; exit 1; }; done; \
    mkdir -p /work /home/agent && chown 1000:1000 /work /home/agent \
 && git config --system user.name agent && git config --system user.email agent@localhost && /opt/agent/bin/claude --version
USER 1000:1000
WORKDIR /work
ENV HOME=/home/agent
ENTRYPOINT ["/opt/agent/entry.sh"]
