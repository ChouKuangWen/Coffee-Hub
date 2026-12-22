import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createPinia, setActivePinia } from 'pinia';
import { useCheckout } from '../src/composables/useCheckout.js';
import axios, { AxiosError } from 'axios';
import { installAuthRefresh } from '../src/authRefresh.js';

// Load the actual store with API/cart transport doubles; keep Pinia actions intact.
const source = (await readFile(new URL('../src/stores/auth.js', import.meta.url), 'utf8'))
  .replace("from 'pinia'", `from '${import.meta.resolve('pinia')}'`)
  .replace("from '../utils/checkoutAttempt.js'", `from '${import.meta.resolve('../src/utils/checkoutAttempt.js')}'`)
  .replace("import api from '@/api';", 'const api = { get: (...args) => globalThis.authStateFixture.get(...args), post: (...args) => globalThis.authStateFixture.post(...args) };')
  .replace("import { useCartStore } from './cart';", 'const useCartStore = () => globalThis.authStateFixture.cart;')
  .replace("import { notifySessionChanged } from '../sessionSync';", 'const notifySessionChanged = () => {};');
const { useAuthStore } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`);

function fixture() {
  setActivePinia(createPinia());
  let resolve, reject;
  const response = new Promise((yes, no) => { resolve = yes; reject = no; });
  globalThis.authStateFixture = { get: () => response, cart: { $reset() {} } };
  const auth = useAuthStore();
  auth.setLoginStatus(true, { user_id: 1, role_id: 3 });
  return { auth, resolve, reject };
}
test('a late auth response cannot restore identity after logout', async () => {
  const { auth, resolve } = fixture();
  const pending = auth.checkAuth();
  auth.clearSession();
  resolve({ data: { user_id: 1, role_id: 3 } });
  assert.equal(await pending, false);
  assert.equal(auth.user, null);
});
test('a late auth failure cannot clear a newer login', async () => {
  const { auth, reject } = fixture();
  const pending = auth.checkAuth();
  auth.setLoginStatus(true, { user_id: 2, role_id: 2 });
  reject(new Error('old request rejected'));
  assert.equal(await pending, true);
  assert.equal(auth.user.user_id, 2);
});

test('a late logout response cannot clear a newer identity or its recovery key', async () => {
  const values = new Map();
  globalThis.sessionStorage = { get length() { return values.size; }, key: i => [...values.keys()][i],
    removeItem: key => values.delete(key) };
  try {
    const { auth } = fixture();
    let finish;
    globalThis.authStateFixture.post = () => new Promise(resolve => { finish = resolve; });
    const pending = auth.logout();
    auth.setLoginStatus(true, { user_id: 2, role_id: 3 });
    values.set('coffeehub.checkout.2.3', '00000000-0000-4000-8000-000000000002');
    finish({ status: 200 });
    await pending;
    assert.equal(auth.isLoggedIn, true);
    assert.equal(auth.user.user_id, 2);
    assert.equal(values.size, 1);
  } finally { delete globalThis.sessionStorage; }
});

test('logout still clears the same identity after an overlapping successful identity check', async () => {
  const { auth } = fixture();
  let finish;
  globalThis.authStateFixture.post = () => new Promise(resolve => { finish = resolve; });
  const pending = auth.logout();
  auth.setLoginStatus(true, { user_id: 1, role_id: 3 }, { notify: false });
  finish({ status: 200 });
  await pending;
  assert.equal(auth.isLoggedIn, false);
  assert.equal(auth.user, null);
});

test('transient auth outage clears personal state but retains only the scoped recovery key', async () => {
  const values=new Map();
  const storage={get length(){return values.size;},key:i=>[...values.keys()][i],removeItem:key=>values.delete(key)};
  globalThis.sessionStorage=storage;
  try {
    const {auth,reject}=fixture();values.set('coffeehub.checkout.1.3','00000000-0000-4000-8000-000000000001');
    const pending=auth.checkAuth();reject(new Error('offline'));await pending;
    assert.equal(auth.user,null);assert.equal(values.size,1);
    auth.clearSession();assert.equal(values.size,0);
  } finally { delete globalThis.sessionStorage; }
});

test('definitive auth rejection clears recovery keys as well as personal state', async () => {
  const values=new Map();globalThis.sessionStorage={get length(){return values.size;},key:i=>[...values.keys()][i],removeItem:key=>values.delete(key)};
  try {
    const {auth,reject}=fixture();values.set('coffeehub.checkout.1.3','00000000-0000-4000-8000-000000000001');
    const pending=auth.checkAuth();reject({response:{status:401}});await pending;
    assert.equal(auth.user,null);assert.equal(values.size,0);
  } finally { delete globalThis.sessionStorage; }
});

test('checkout identity watcher preserves recovery UUID during transient auth clearing, but not another login',async()=>{
  const values=new Map();
  const storage={get length(){return values.size;},key:i=>[...values.keys()][i],removeItem:key=>values.delete(key)};
  globalThis.sessionStorage=storage;
  let checkout;
  try {
    const {auth,reject}=fixture();
    values.set('coffeehub.checkout.1.3','00000000-0000-4000-8000-000000000001');
    checkout=useCheckout({},auth,{}, {storage});
    checkout.recipient.value.name='memory only';
    const pending=auth.checkAuth();reject(new Error('offline'));await pending;
    assert.equal(auth.isLoggedIn,false);assert.equal(checkout.recipient.value.name,'');
    assert.equal(values.size,1);
    auth.setLoginStatus(true,{user_id:2,role_id:3});assert.equal(values.size,0);
  } finally {checkout?.dispose();delete globalThis.sessionStorage;}
});

for (const status of [undefined, 503, 401, 403]) {
  test(`refresh failure ${status ?? 'network timeout'} clears sensitive state with appropriate UUID retention`, async () => {
    const values = new Map();
    const storage = { get length() { return values.size; }, key: i => [...values.keys()][i],
      removeItem: key => values.delete(key) };
    globalThis.sessionStorage = storage;
    let checkout;
    try {
      const { auth } = fixture();
      values.set('coffeehub.checkout.1.3', '00000000-0000-4000-8000-000000000001');
      checkout = useCheckout({}, auth, {}, { storage });
      checkout.recipient.value.name = 'memory only';
      let attempts = 0, refreshes = 0;
      const api = axios.create({ adapter: async config => {
        attempts++;
        throw new AxiosError('Unauthorized', 'ERR_BAD_REQUEST', config, null,
          { status: 401, data: {}, headers: {}, config });
      } });
      installAuthRefresh(api, async () => {
        refreshes++;
        throw new AxiosError('Refresh unavailable', 'ECONNABORTED', undefined, undefined,
          status ? { status } : undefined);
      }, failure => auth.clearSession({
        notify: [401, 403].includes(failure?.response?.status),
        preserveCheckoutKey: ![401, 403].includes(failure?.response?.status)
      }), () => auth.identityEpoch);
      globalThis.authStateFixture.get = (...args) => api.get(...args);
      await Promise.all([auth.checkAuth(), api.get('/cart').catch(() => {})]);
      assert.equal(attempts, 2);
      assert.equal(refreshes, 1);
      assert.equal(auth.isLoggedIn, false);
      assert.equal(auth.user, null);
      assert.equal(checkout.recipient.value.name, '');
      assert.equal(values.size, [401, 403].includes(status) ? 0 : 1);
      auth.setLoginStatus(true, { user_id: 2, role_id: 3 });
      assert.equal(values.size, 0);
    } finally { checkout?.dispose(); delete globalThis.sessionStorage; }
  });
}

test('generic uncertain order warning survives transient auth clearing but not logout or another identity', async () => {
  const { auth, reject } = fixture();
  auth.orderOutcomeUncertain = true;
  const pending = auth.checkAuth(); reject(new Error('temporary outage')); await pending;
  assert.equal(auth.user, null); assert.equal(auth.orderOutcomeUncertain, true);
  auth.setLoginStatus(true, { user_id: 2, role_id: 3 });
  assert.equal(auth.orderOutcomeUncertain, false);
  auth.orderOutcomeUncertain = true; auth.clearSession();
  assert.equal(auth.orderOutcomeUncertain, false);
});

test('checkout-specific identity timeout clears its sensitive memory but retains scoped UUID', async () => {
  const values = new Map();
  const storage = { get length() { return values.size; }, key: i => [...values.keys()][i],
    removeItem: key => values.delete(key) };
  globalThis.sessionStorage = storage;
  let checkout;
  try {
    const { auth } = fixture();
    values.set('coffeehub.checkout.1.3', '00000000-0000-4000-8000-000000000001');
    const api = { get: async () => { throw new AxiosError('Timeout', 'ECONNABORTED'); } };
    checkout = useCheckout(api, auth, {}, { storage });
    await checkout.initialize();
    assert.equal(auth.isLoggedIn, false);
    assert.equal(checkout.result.value, null);
    assert.equal(checkout.recipient.value.name, '');
    assert.equal(values.size, 1);
  } finally { checkout?.dispose(); delete globalThis.sessionStorage; }
});
