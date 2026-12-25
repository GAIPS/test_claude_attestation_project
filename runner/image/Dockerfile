FROM node:24-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202
RUN apt-get update && apt-get install -y --no-install-recommends git python3 ripgrep ca-certificates make && rm -rf /var/lib/apt/lists/*
COPY package.json package-lock.json /opt/agent/
RUN cd /opt/agent && npm ci --no-audit --no-fund && ln -s /opt/agent/node_modules/.bin/claude /usr/local/bin/claude
COPY forward.js entry.sh /opt/agent/
RUN chmod 755 /opt/agent/entry.sh && mkdir -p /work && chown 1000:1000 /work \
 && git config --system user.name agent && git config --system user.email agent@localhost
USER 1000:1000
ENV HOME=/home/node
ENTRYPOINT ["/opt/agent/entry.sh"]
