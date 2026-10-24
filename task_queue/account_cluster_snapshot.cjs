// Read one existing Facebook page's pixels. Does not create, navigate or click tabs.
const port = process.argv[2];
if (!/^\d{1,5}$/.test(port) || Number(port) < 1 || Number(port) > 65535) process.exit(2);
const timer = setTimeout(() => process.exit(3), 12000);
(async () => {
  const response = await fetch(`http://127.0.0.1:${port}/json/list`);
  const tabs = await response.json();
  let candidates = tabs.filter(t => t.type === 'page' && /^https:\/\/(www\.)?facebook\.com\//.test(t.url));
  if (!candidates.length && process.argv[3] === '--evidence') {
    candidates = tabs.filter(t => t.type === 'page' && /^https:\/\/accountscenter\.facebook\.com\//.test(t.url));
    if (!candidates.length) candidates = tabs.filter(t => t.type === 'page' && /^https:\/\/([a-z0-9-]+\.)?fatjie\.com\//.test(t.url));
  }
  if (candidates.length !== 1) throw Error('No unique current page');
  const url = new URL(candidates[0].webSocketDebuggerUrl);
  if (!['127.0.0.1', 'localhost'].includes(url.hostname) || url.port !== port) throw Error('Unexpected endpoint');
  const ws = new WebSocket(url);
  ws.onopen = () => ws.send(JSON.stringify({id: 1, method: 'Page.captureScreenshot', params: {format:'png',captureBeyondViewport:false}}));
  ws.onmessage = message => {
    const value = JSON.parse(message.data);
    if (value.id !== 1) return;
    if (!value.result?.data) process.exit(4);
    process.stdout.write(value.result.data, () => {clearTimeout(timer);ws.close();});
  };
  ws.onerror = () => process.exit(5);
})().catch(() => process.exit(6));
