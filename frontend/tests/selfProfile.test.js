import test from 'node:test';
import assert from 'node:assert/strict';
import { reactive } from 'vue';
import axios, { AxiosError } from 'axios';
import { useSelfProfile } from '../src/composables/useSelfProfile.js';

const user = { user_id: 7, role_id: 3, username: 'member', email: 'member@example.com',
  phone: '0900000000', address: 'test address', is_active: true, created_at: '2026-01-01T00:00:00Z' };
function setup(t, adapter) {
  const auth = reactive({ isLoggedIn: true, user: { ...user }, setLoginStatus(status, data) {
    this.isLoggedIn = status; this.user = data;
  } });
  const profile = useSelfProfile(axios.create({ adapter }), auth);
  t.after(profile.dispose);
  return { auth, profile };
}
const response = (config, data = user) => ({ status: 200, data: { ...data }, headers: {}, config });

test('loads only the signed-in user and exposes only editable fields in form', async t => {
  const { profile } = setup(t, async config => {
    assert.equal(config.url, '/auth/me');
    return response(config);
  });
  await profile.load();
  assert.deepEqual(profile.profile.value, user);
  assert.deepEqual(Object.keys(profile.form.value).sort(), ['address', 'email', 'phone', 'username']);
  assert.equal(profile.loading.value, false);
});

test('successful save submits changed fields and synchronizes login information', async t => {
  const { auth, profile } = setup(t, async config => {
    if (config.method === 'get') return response(config);
    assert.equal(config.url, '/users/7');
    assert.deepEqual(JSON.parse(config.data), { username: 'newname', email: 'new@example.com' });
    return response(config, { ...user, ...JSON.parse(config.data) });
  });
  await profile.load();
  profile.form.value.username = 'newname';
  profile.form.value.email = 'new@example.com';
  await profile.save();
  assert.equal(auth.user.username, 'newname');
  assert.equal(auth.user.email, 'new@example.com');
  assert.equal(profile.profile.value.email, 'new@example.com');
  assert.ok(profile.success.value);
  assert.equal(profile.error.value, '');
});

test('failed save keeps edits and shows safe conflict message without success', async t => {
  const { auth, profile } = setup(t, async config => {
    if (config.method === 'get') return response(config);
    throw new AxiosError('private raw failure', 'ERR_BAD_REQUEST', config, null, {
      status: 409, data: { code: 'ACCOUNT_CONFLICT', detail: 'private database detail' }, headers: {}, config,
    });
  });
  await profile.load();
  profile.form.value.username = 'occupied';
  await profile.save();
  assert.equal(profile.form.value.username, 'occupied');
  assert.equal(auth.user.username, user.username);
  assert.ok(profile.error.value.includes('已被使用'));
  assert.ok(!profile.error.value.includes('private'));
  assert.equal(profile.success.value, '');
});

test('invalid form is rejected before PUT', async t => {
  let puts = 0;
  const { profile } = setup(t, async config => { if (config.method === 'put') puts++; return response(config); });
  await profile.load();
  for (const [field, value] of [['username', ' '], ['email', 'invalid'], ['phone', '1'.repeat(21)], ['address', 'a'.repeat(256)]]) {
    profile.form.value = { username: user.username, email: user.email, phone: user.phone, address: user.address, [field]: value };
    await profile.save();
    assert.ok(profile.error.value);
  }
  assert.equal(puts, 0);
});

test('duplicate submit sends only one request', async t => {
  let finish, puts = 0;
  const { profile } = setup(t, config => {
    if (config.method === 'get') return Promise.resolve(response(config));
    puts++;
    return new Promise(resolve => { finish = () => resolve(response(config)); });
  });
  await profile.load();
  const first = profile.save();
  await profile.save();
  assert.equal(puts, 1);
  finish();
  await first;
  assert.equal(profile.saving.value, false);
});

test('logout clears personal data and discards an in-flight save result', async t => {
  let finish;
  const { auth, profile } = setup(t, config => config.method === 'get' ? Promise.resolve(response(config))
    : new Promise(resolve => { finish = () => resolve(response(config)); }));
  await profile.load();
  const saving = profile.save();
  auth.isLoggedIn = false;
  auth.user = null;
  assert.equal(profile.profile.value, null);
  assert.equal(profile.form.value.email, '');
  finish();
  await saving;
  assert.equal(auth.user, null);
  assert.equal(profile.success.value, '');
});

test('switching identity discards old user load response', async t => {
  let finish;
  const { auth, profile } = setup(t, config => new Promise(resolve => { finish = () => resolve(response(config)); }));
  const loading = profile.load();
  auth.user = { ...user, user_id: 8 };
  finish();
  await loading;
  assert.equal(profile.profile.value, null);
  assert.equal(profile.form.value.phone, '');
  assert.equal(auth.user.user_id, 8);
});

test('load errors allow retry without claiming success', async t => {
  let fail = true;
  const { profile } = setup(t, async config => {
    if (fail) throw new Error('private error');
    return response(config);
  });
  await profile.load();
  assert.ok(profile.error.value);
  assert.equal(profile.profile.value, null);
  fail = false;
  await profile.load();
  assert.equal(profile.profile.value.user_id, 7);
  assert.equal(profile.error.value, '');
});
