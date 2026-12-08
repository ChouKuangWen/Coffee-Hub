import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createPinia, setActivePinia } from 'pinia';

// Load the actual store with API/cart transport doubles; keep Pinia actions intact.
const source = (await readFile(new URL('../src/stores/auth.js', import.meta.url), 'utf8'))
  .replace("from 'pinia'", `from '${import.meta.resolve('pinia')}'`)
  .replace("import api from '@/api';", 'const api = { get: (...args) => globalThis.authStateFixture.get(...args) };')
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
