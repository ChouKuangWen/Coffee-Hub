import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createPinia, setActivePinia } from 'pinia';

const source = (await readFile(new URL('../src/stores/cart.js', import.meta.url), 'utf8'))
  .replace("from 'pinia'", `from '${import.meta.resolve('pinia')}'`)
  .replace("import { useAuthStore } from './auth';", 'const useAuthStore = () => globalThis.cartFixture.auth;')
  .replace("from '../utils/cart.js'", `from '${import.meta.resolve('../src/utils/cart.js')}'`)
  .replace("import api, { getCart, updateCartItem, deleteCartItem } from '@/api';",
    'const api = { post: (...args) => globalThis.cartFixture.send(...args) }; const getCart = () => globalThis.cartFixture.send(); const updateCartItem = getCart; const deleteCartItem = getCart;');
const { useCartStore } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`);

for (const action of ['fetchCart', 'updateQuantity', 'removeItem', 'addToCart']) {
  test(`late ${action} cannot restore the previous identity cart`, async () => {
    setActivePinia(createPinia());
    let resolve, reject;
    globalThis.cartFixture = { auth: { isLoggedIn: true, user: { user_id: 1, role_id: 3 }, identityEpoch: 0 },
      send: () => new Promise((yes, no) => { resolve = yes; reject = no; }) };
    const cart = useCartStore();
    cart.items = [{ cart_item_id: 1, quantity: 1 }];
    const pending = action === 'fetchCart' ? cart.fetchCart(true) : cart[action](1, 2);
    cart.$reset();
    if (['fetchCart', 'addToCart'].includes(action)) resolve({ data: { items: [{ cart_item_id: 1, quantity: 9 }] } });
    else reject(new Error('old request failed'));
    await pending;
    assert.deepEqual(cart.items, []);
    assert.equal(cart.error, null);
    assert.equal(cart.loading, false);
  });
}
