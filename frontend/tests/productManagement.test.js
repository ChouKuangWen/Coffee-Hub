import test from 'node:test';
import assert from 'node:assert/strict';
import { reactive } from 'vue';
import { useProductManagement, productPayload } from '../src/composables/useProductManagement.js';

const auth = role => reactive({ isLoggedIn: true, user: { user_id: 7, role_id: role } });
const page = { items: [{ product_id: 40, name: 'bean' }], total: 1, page: 1, limit: 25 };
test('Seller payload keeps money strings and drops response/owner fields', () => {
  assert.deepEqual(productPayload({ name: 'bean', price: '12.50', stock: 3, product_id: 40,
    owner_id: 99, owner_email: 'private', sales_count: 5 }, 2), { name: 'bean', price: '12.50', stock: 3 });
});
test('Admin sends only moderation fields even when the form contains Seller fields', () => {
  assert.deepEqual(productPayload({ name: 'bean', price: '12.50', stock: 3, is_active: false, main_image: null, sub_images: [] }, 1),
    { is_active: false, main_image: null, sub_images: [] });
});
test('Customer cannot query management or create a product', async () => {
  const state = useProductManagement({ get: () => assert.fail(), post: () => assert.fail() }, auth(3));
  assert.equal(await state.loadPage(), false);
  assert.equal(state.save({ name: 'bean' }), null);
  state.dispose();
});
test('Seller create refreshes the paginated management list; Admin create is denied', async () => {
  const calls = [];
  const api = { post: async (path, data) => { calls.push([path, data]); return { data: { product_id: 40 } }; },
    get: async (path, options) => { calls.push([path, options]); return { data: page }; } };
  const state = useProductManagement(api, auth(2));
  assert.equal((await state.save({ name: 'bean', price: '12.50', stock: 3 })).data.product_id, 40);
  assert.deepEqual(calls[1], ['/products/dashboard', { params: { page: 1, limit: 25 } }]);
  assert.equal(state.products.value.length, 1);
  state.dispose();
  const admin = useProductManagement(api, auth(1));
  assert.equal(admin.save({ name: 'forbidden' }), null);
  admin.dispose();
});
test('API failure has a safe error and no success; duplicate save sends once', async () => {
  let reject, count = 0;
  const state = useProductManagement({ patch: () => { count++; return new Promise((_, no) => { reject = no; }); } }, auth(2));
  const pending = state.save({ stock: 3 }, 40);
  assert.equal(await state.save({ stock: 4 }, 40), null);
  reject({ response: { data: { code: 'PRODUCT_FIELD_FORBIDDEN' } } });
  assert.equal(await pending, null);
  assert.equal(count, 1);
  assert.ok(state.error.value);
  assert.equal(state.message.value, '');
  state.dispose();
});
test('identity switch discards management lists and pending mutation responses', async () => {
  let release;
  const user = auth(2);
  const state = useProductManagement({ get: () => new Promise(resolve => { release = resolve; }) }, user);
  const pending = state.loadPage();
  user.user = { user_id: 8, role_id: 2 };
  release({ data: page });
  assert.equal(await pending, false);
  assert.deepEqual(state.products.value, []);
  state.dispose();
});
test('soft deactivation uses DELETE and ignores results after leaving the page', async () => {
  let release, called;
  const state = useProductManagement({ delete: path => { called = path; return new Promise(resolve => { release = resolve; }); }, get: () => assert.fail() }, auth(1));
  const pending = state.deactivate(40);
  state.dispose();
  release({ status: 204 });
  assert.equal(await pending, null);
  assert.equal(called, '/products/40');
  assert.equal(state.message.value, '');
});

test('renaming from an old form never submits unchanged inventory, price, or images', async () => {
  const original = { name: 'bean', price: '12.50', stock: 8, is_active: true, main_image: '/old.webp', sub_images: [] };
  // Another transaction has already reduced stock to 7 while this form was open.
  const server = { ...original, stock: 7 };
  const form = { ...original, name: 'renamed bean', sub_images: [] };
  let submitted;
  const state = useProductManagement({
    patch: async (_, data) => { submitted = data; Object.assign(server, data); return { data: server }; },
    get: async () => ({ data: { ...page, items: [server] } }),
  }, auth(2));
  await state.save(form, 40, original);
  assert.deepEqual(submitted, { name: 'renamed bean' });
  assert.equal(server.stock, 7);
  state.dispose();
});

test('explicit stock edit is preserved and Admin only sends changed moderation fields', () => {
  assert.deepEqual(productPayload({ name: 'bean', price: '12.50', stock: 10 }, 2,
    { name: 'bean', price: '12.50', stock: 8 }), { stock: 10 });
  assert.deepEqual(productPayload({ name: 'bean', is_active: false, main_image: null, sub_images: ['old'] }, 1,
    { name: 'bean', is_active: true, main_image: null, sub_images: ['old'] }), { is_active: false });
});
