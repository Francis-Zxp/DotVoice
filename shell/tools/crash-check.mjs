// A capsule page whose renderer has crashed must come back by itself (rest.rs reload_after_crash).
// Runs an isolated --smoke copy, crashes only that page over CDP. Usage: node tools/crash-check.mjs <DotVoice.exe> [port]
import { spawn, execFileSync } from 'node:child_process';

const [exe, port = '9631'] = process.argv.slice(2);
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const app = spawn(exe, ['--smoke'], { stdio: 'ignore',
  env: { ...process.env, WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS: `--remote-debugging-port=${port}` } });
const capsule = async () => {
  try { return (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).find((page) => page.url.includes('overlay.html')); }
  catch { return undefined; }
};
/** What a page answers to one CDP call; null when it does not within 1.5 s. */
async function ask(page, method, params = {}) {
  const socket = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((open) => { socket.onopen = open; });
  const answer = new Promise((done) => { socket.onmessage = (message) => done(JSON.parse(message.data).result); });
  socket.send(JSON.stringify({ id: 1, method, params }));
  const result = await Promise.race([answer, sleep(1500).then(() => null)]);
  socket.close();
  return result;
}
const drawn = async () => {
  const page = await capsule();
  const count = page && await ask(page, 'Runtime.evaluate', { expression: "document.getElementById('root')?.childElementCount", returnByValue: true });
  return (count?.result?.value ?? 0) > 0;
};
const until = async (check, seconds) => {
  for (const end = Date.now() + seconds * 1000; Date.now() < end; await sleep(250)) if (await check()) return true;
  return false;
};

let ok = false;
try {
  if (!await until(drawn, 20)) throw new Error('the capsule page never came up');
  await sleep(2000);
  await ask(await capsule(), 'Page.crash');
  ok = await until(drawn, 10);
  console.log(ok ? 'PASS the capsule page came back' : 'FAIL the capsule page stayed dead');
} catch (error) {
  console.log('FAIL', error.message);
}
try { execFileSync('taskkill', ['/PID', String(app.pid), '/T', '/F'], { stdio: 'ignore' }); } catch { /* it has gone */ }
process.exit(ok ? 0 : 1);
