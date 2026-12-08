import test from 'node:test';
import assert from 'node:assert/strict';
import { installSessionSync, notifySessionChanged } from '../src/sessionSync.js';

const tick = () => new Promise(resolve => setTimeout(resolve, 0));
function fixture() {
  const windowTarget = new EventTarget();
  const documentTarget = new EventTarget();
  documentTarget.visibilityState = 'visible';
  const channel = { close() { this.closed = true; } };
  const auth = {
    isLoggedIn: true, user: { role_id: 3 }, checks: 0, clears: 0,
    clearSession(options) { assert.equal(options.notify, false); this.clears++; this.isLoggedIn = false; this.user = null; },
    async checkAuth() { this.checks++; },
  };
  const router = { currentRoute: { value: { path: '/profile' } }, redirects: [], async replace(path) { this.redirects.push(path); } };
  const stop = installSessionSync(auth, router, { windowTarget, documentTarget, createChannel: () => channel });
  return { windowTarget, documentTarget, channel, auth, router, stop };
}
test('another tab invalidates personal state and revalidates before protected navigation', async () => {
  const f = fixture();
  f.channel.onmessage({ data: { type: 'session-changed', sender: 'other-tab' } });
  assert.equal(f.auth.clears, 1);
  await tick();
  assert.equal(f.auth.checks, 1);
  assert.deepEqual(f.router.redirects, ['/login']);
  f.stop();
});
test('focus uses current server identity and prevents access to the wrong area', async () => {
  const f = fixture();
  f.auth.checkAuth = async () => { f.auth.isLoggedIn = true; f.auth.user = { role_id: 1 }; };
  f.windowTarget.dispatchEvent(new Event('focus'));
  await tick();
  assert.deepEqual(f.router.redirects, ['/admin']);
  f.stop();
});
test('an invalidation during an existing check schedules a fresh check without overlap', async () => {
  const f = fixture();
  let release;
  f.auth.checkAuth = async () => { f.auth.checks++; if (f.auth.checks === 1) await new Promise(resolve => { release = resolve; }); };
  f.windowTarget.dispatchEvent(new Event('focus'));
  f.channel.onmessage({ data: { type: 'session-changed', sender: 'other-tab' } });
  assert.equal(f.auth.checks, 1);
  release();
  await tick();
  assert.equal(f.auth.checks, 2);
  f.stop();
});
test('unrelated messages and disposed listeners do not touch authentication', async () => {
  const f = fixture();
  f.channel.onmessage({ data: { user_id: 99 } });
  f.stop();
  f.windowTarget.dispatchEvent(new Event('focus'));
  await tick();
  assert.equal(f.auth.checks, 0);
  assert.equal(f.auth.clears, 0);
  assert.equal(f.channel.closed, true);
});
test('the notifying tab ignores its own channel message', async () => {
  const f = fixture();
  let message;
  globalThis.window = { BroadcastChannel: class { postMessage(value) { message = value; } close() {} } };
  try {
    notifySessionChanged();
    f.channel.onmessage({ data: message });
    await tick();
    assert.equal(f.auth.clears, 0);
    assert.equal(f.auth.checks, 0);
    assert.deepEqual(Object.keys(message).sort(), ['sender', 'type']);
  } finally { delete globalThis.window; f.stop(); }
});
