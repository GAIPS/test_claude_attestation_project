// Inside the container: localhost ports -> the recorder's sockets. Runs as the agent, so it is untrusted;
// the recording happens on the other side of the sockets.
const net = require('net'), fs = require('fs');
for (const [port, name] of [[8788, 'packages'], [8787, 'api']]) {
  const path = `/run/recorder/${name}.sock`;
  if (!fs.existsSync(path)) continue;
  net.createServer({ allowHalfOpen: true }, (c) => {
    const u = net.connect({ path, allowHalfOpen: true });
    c.pipe(u); u.pipe(c);
    c.on('error', () => u.destroy()); u.on('error', () => c.destroy());
  }).listen(port, '127.0.0.1');
}
