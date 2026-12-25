// Inside the container: 127.0.0.1:8787 -> the recorder's socket. Runs as the agent, so it is untrusted;
// the recording happens on the other side of the socket.
const net = require('net');
net.createServer({ allowHalfOpen: true }, (c) => {
  const u = net.connect({ path: '/run/recorder/api.sock', allowHalfOpen: true });
  c.pipe(u); u.pipe(c);
  c.on('error', () => u.destroy()); u.on('error', () => c.destroy());
}).listen(8787, '127.0.0.1', () => console.error('forwarder ready'));
