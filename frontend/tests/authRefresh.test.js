import test from 'node:test';
import assert from 'node:assert/strict';
import axios, { AxiosError } from 'axios';
import { installAuthRefresh } from '../src/authRefresh.js';

function unauthorized(config) {
  throw new AxiosError('Unauthorized', 'ERR_BAD_REQUEST', config, null,
    { status: 401, data: {}, headers: {}, config });
}

test('concurrent 401 responses share one refresh and replay each read once', async () => {
  let refreshed = false, refreshes = 0;
  const calls = [];
  const api = axios.create({ adapter: async config => {
    calls.push(config.url);
    if (!refreshed) unauthorized(config);
    return { status: 200, data: config.url, headers: {}, config };
  } });
  installAuthRefresh(api, async () => {
    refreshes++;
    await new Promise(resolve => setTimeout(resolve, 10));
    refreshed = true;
  }, () => assert.fail('session must remain valid'));
  const responses = await Promise.all([api.get('/auth/me'), api.get('/cart')]);
  assert.equal(refreshes, 1);
  assert.equal(responses.length, 2);
  assert.deepEqual(calls.sort(), ['/auth/me', '/auth/me', '/cart', '/cart']);
});

test('checkout is never replayed even when refresh succeeds', async () => {
  let attempts = 0, refreshes = 0;
  const api = axios.create({ adapter: async config => { attempts++; unauthorized(config); } });
  installAuthRefresh(api, async () => { refreshes++; }, () => assert.fail());
  await assert.rejects(api.post('/orders/', { checkout_key: 'unchanged' }));
  assert.equal(attempts, 1);
  assert.equal(refreshes, 1);
});

test('a retried request returning 401 stops after one retry and clears session', async () => {
  let attempts = 0, refreshes = 0, expired = 0;
  const api = axios.create({ adapter: async config => { attempts++; unauthorized(config); } });
  installAuthRefresh(api, async () => { refreshes++; }, async () => { expired++; });
  await assert.rejects(api.get('/auth/me'));
  assert.equal(attempts, 2);
  assert.equal(refreshes, 1);
  assert.equal(expired, 1);
});

test('failed shared refresh clears session once without resending requests', async () => {
  let attempts = 0, expired = 0, refreshes = 0;
  const api = axios.create({ adapter: async config => { attempts++; unauthorized(config); } });
  installAuthRefresh(api, async () => {
    refreshes++;
    await new Promise(resolve => setTimeout(resolve, 10));
    throw new Error('Refresh rejected');
  }, async () => { expired++; });
  const results = await Promise.allSettled([api.get('/auth/me'), api.get('/cart')]);
  assert.ok(results.every(result => result.status === 'rejected'));
  assert.equal(attempts, 2);
  assert.equal(refreshes, 1);
  assert.equal(expired, 1);
});

test('login, refresh and logout failures do not start another refresh', async () => {
  const api = axios.create({ adapter: async config => unauthorized(config) });
  installAuthRefresh(api, () => assert.fail('unexpected refresh'), () => assert.fail());
  for (const path of ['/auth/login', '/auth/admin/login', '/auth/refresh-token', '/auth/logout']) {
    await assert.rejects(api.post(path));
  }
});

test('a late 401 from a previous identity cannot refresh or replay', async () => {
  let epoch = 1, release, attempts = 0;
  const api = axios.create({ adapter: config => {
    attempts++;
    return new Promise((resolve, reject) => { release = () => { try { unauthorized(config); } catch (e) { reject(e); } }; });
  } });
  installAuthRefresh(api, () => assert.fail('old identity refresh'), () => assert.fail('new identity cleared'), () => epoch);
  const pending = api.put('/users/1', { phone: 'old identity' });
  await new Promise(resolve => setTimeout(resolve, 0));
  epoch++;
  release();
  await assert.rejects(pending);
  assert.equal(attempts, 1);
});

for (const succeeds of [true, false]) {
  test(`identity change during refresh prevents replay/clearing (refresh success=${succeeds})`, async () => {
    let epoch = 1, release, attempts = 0;
    const api = axios.create({ adapter: async config => { attempts++; unauthorized(config); } });
    installAuthRefresh(api, () => new Promise((resolve, reject) => {
      release = () => succeeds ? resolve() : reject(new Error('old refresh failed'));
    }), () => assert.fail('new login must remain'), () => epoch);
    const pending = api.get('/auth/me');
    await new Promise(resolve => setTimeout(resolve, 0));
    epoch++;
    release();
    await assert.rejects(pending);
    assert.equal(attempts, 1);
  });
}

test('refresh callback receives the actual failure instead of treating every outage as expired credentials', async () => {
  const api = axios.create({ adapter: async config => unauthorized(config) });
  const failure = new AxiosError('Temporary outage', 'ERR_BAD_RESPONSE', undefined, undefined, { status: 503 });
  let received;
  installAuthRefresh(api, async () => { throw failure; }, error => { received = error; });
  await assert.rejects(api.get('/auth/me'));
  assert.equal(received, failure);
});
