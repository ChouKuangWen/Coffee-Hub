import test from 'node:test';
import assert from 'node:assert/strict';
import { usePublicProducts } from '../src/composables/usePublicProducts.js';

test('public catalog loads page and filters without a member API', async () => {
  const state = usePublicProducts({ get: async (path, options) => {
    assert.equal(path, '/products');
    assert.deepEqual(options.params, { page: 1, limit: 8, country: 'test' });
    return { data: { items: [{ product_id: 1 }], total: 1, page: 1 } };
  } });
  await state.load({ country: 'test' });
  assert.equal(state.products.value[0].product_id, 1);
  assert.equal(state.hasMore.value, false);
});
test('latest filter wins even if the previous query finishes later', async () => {
  const pending = [];
  const state = usePublicProducts({ get: () => new Promise(resolve => pending.push(resolve)) });
  const old = state.load({ country: 'old' });
  const fresh = state.load({ country: 'new' });
  pending[1]({ data: { items: [{ product_id: 2 }], total: 1, page: 1 } });
  await fresh;
  pending[0]({ data: { items: [{ product_id: 1 }], total: 1, page: 1 } });
  await old;
  assert.equal(state.products.value[0].product_id, 2);
  state.dispose();
});
test('failed next page can be retried without skipping a page', async () => {
  const pages = []; let fail = true;
  const state = usePublicProducts({ get: async (_, { params }) => {
    pages.push(params.page);
    if (params.page === 2 && fail) { fail = false; throw new Error('unavailable'); }
    return { data: { items: [{ product_id: params.page }], total: 3, page: params.page } };
  } });
  await state.load({}); await state.load({}, true);
  assert.ok(state.catalogError.value);
  await state.load({}, true);
  assert.deepEqual(pages, [1, 2, 2]);
  assert.equal(state.products.value.length, 2);
});
