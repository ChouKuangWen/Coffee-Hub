import test from 'node:test';
import assert from 'node:assert/strict';
import { reactive } from 'vue';
import axios, { AxiosError } from 'axios';
import { useAccountLifecycle } from '../src/composables/useAccountLifecycle.js';
import { useSelfProfile } from '../src/composables/useSelfProfile.js';
import { installAuthRefresh } from '../src/authRefresh.js';

const user = { user_id: 7, role_id: 3, username: 'member', email: 'member@example.com',
  phone: '0', address: 'test', is_active: true };
const app = { application_id: 9, user_id: 7, status: 'pending', reviewed_by: null, reviewed_at: null };
const response = (config, data) => ({ status: 200, data, headers: {}, config });
function setup(t, adapter, role = 3, options = {}) {
  const cart = reactive({ items: ['test-item'] });
  const auth = reactive({ isLoggedIn: true, user: { ...user, role_id: role },
    clearSession() { this.isLoggedIn = false; this.user = null; cart.items = []; },
    setLoginStatus(status, data) { this.isLoggedIn = status; this.user = data; },
  });
  const api = axios.create({ adapter });
  const account = useAccountLifecycle(api, auth, options);
  t.after(account.dispose);
  return { account, api, auth, cart };
}

test('Customer submits without a body and reloads own application status', async t => {
  const calls = [];
  const { account, auth } = setup(t, async config => {
    calls.push(config.method);
    assert.equal(config.url, '/users/seller-applications');
    if (config.method === 'post') assert.equal(config.data, undefined);
    return response(config, config.method === 'post' ? app : { items: [app] });
  });
  assert.equal(await account.submit(), true);
  assert.deepEqual(calls, ['post', 'get']);
  assert.equal(account.applications.value[0].status, 'pending');
  assert.equal(auth.user.role_id, 3);
  assert.ok(account.message.value);
});

test('pending conflict reloads the existing application without inventing a role', async t => {
  const { account, auth } = setup(t, async config => {
    if (config.method === 'post') throw new AxiosError('Conflict', '', config, null,
      { status: 409, data: { code: 'APPLICATION_PENDING' }, config, headers: {} });
    return response(config, { items: [app] });
  });
  assert.equal(await account.submit(), false);
  assert.equal(account.applications.value.length, 1);
  assert.equal(auth.user.role_id, 3);
  assert.ok(account.error.value);
});

for (const decision of ['approved', 'rejected']) {
  test(`Admin ${decision} review reloads both applications and member summaries`, async t => {
    let refreshed = 0;
    const { account, auth } = setup(t, async config => {
      if (config.method === 'patch') {
        assert.equal(config.url, '/users/seller-applications/9');
        assert.deepEqual(JSON.parse(config.data), { decision });
        return response(config, { ...app, status: decision, reviewed_by: 7 });
      }
      return response(config, { items: [{ ...app, status: decision }] });
    }, 1, { refreshMembers: async () => { refreshed++; } });
    assert.equal(await account.review(9, decision), true);
    assert.equal(account.applications.value[0].status, decision);
    assert.equal(refreshed, 1);
    assert.equal(auth.user.role_id, 1);
  });
}

test('activation sends explicit bool and reloads members instead of patching cached privileges', async t => {
  let refreshed = 0;
  const { account } = setup(t, async config => {
    if (config.method === 'patch') {
      assert.equal(config.url, '/users/8/activation');
      assert.deepEqual(JSON.parse(config.data), { is_active: false });
      return response(config, { message: 'disabled' });
    }
    return response(config, { items: [] });
  }, 1, { refreshMembers: async () => { refreshed++; } });
  assert.equal(await account.activate(8, false), true);
  assert.equal(refreshed, 1);
});

test('self-disable clears Session state and cart before going to Admin login', async t => {
  let redirected = false;
  const state = setup(t, async config => {
    assert.equal(config.method, 'patch');
    return response(config, { message: 'disabled' });
  }, 1, { selfDisabled: async () => {
    assert.equal(state.auth.user, null);
    assert.deepEqual(state.cart.items, []);
    redirected = true;
  } });
  assert.equal(await state.account.activate(7, false), true);
  assert.equal(redirected, true);
  assert.equal(state.auth.isLoggedIn, false);
  assert.deepEqual(state.account.applications.value, []);
});

test('a member-list refresh failure is reported separately from committed operation', async t => {
  const { account } = setup(t, async config => response(config,
    config.method === 'get' ? { items: [] } : { message: 'ok' }), 1,
    { refreshMembers: async () => { throw new Error('private diagnostic'); } });
  assert.equal(await account.activate(8, true), true);
  assert.ok(account.message.value);
  assert.ok(account.error.value);
  assert.ok(!account.error.value.includes('private'));
});

test('duplicate submit sends one mutation', async t => {
  let finish, posts = 0;
  const { account } = setup(t, config => {
    if (config.method === 'get') return Promise.resolve(response(config, { items: [app] }));
    posts++;
    return new Promise(resolve => { finish = () => resolve(response(config, app)); });
  });
  const first = account.submit();
  assert.equal(await account.submit(), false);
  finish();
  await first;
  assert.equal(posts, 1);
});

test('revoked Session refresh failure clears application, cart and Profile state', async t => {
  let revoked = false;
  const { account, api, auth, cart } = setup(t, async config => {
    if (revoked) throw new AxiosError('Unauthorized', '', config, null,
      { status: 401, data: { code: 'AUTH_INVALID' }, headers: {}, config });
    return response(config, config.url === '/auth/me' ? user : { items: [app] });
  });
  installAuthRefresh(api, async () => { throw new Error('Refresh rejected'); }, async () => auth.clearSession());
  const profile = useSelfProfile(api, auth);
  t.after(profile.dispose);
  await profile.load();
  await account.loadApplications();
  revoked = true;
  assert.equal(await account.loadApplications(), false);
  assert.equal(auth.user, null);
  assert.deepEqual(cart.items, []);
  assert.equal(profile.profile.value, null);
  assert.equal(profile.form.value.email, '');
  assert.deepEqual(account.applications.value, []);
});

test('leaving or switching identity discards a late application list', async t => {
  let finish;
  const { account, auth } = setup(t, config => new Promise(resolve => {
    finish = () => resolve(response(config, { items: [app] }));
  }));
  const pending = account.loadApplications();
  auth.user = { ...user, user_id: 8 };
  finish();
  await pending;
  assert.deepEqual(account.applications.value, []);
});
