import test from 'node:test';
import assert from 'node:assert/strict';
import { reactive, nextTick, createRenderer } from 'vue';
import axios, { AxiosError } from 'axios';
import { useOrders } from '../src/composables/useOrders.js';
import { installAuthRefresh } from '../src/authRefresh.js';
import { readFile, writeFile, mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { parse, compileScript } from '@vue/compiler-sfc';

const order = (extra = {}) => ({ order_id: 10, status: '待出貨', created_at: '2026-12-21T00:00:00Z',
  buyer_username: 'saved buyer', total: '25.00', seller_id: 20, legacy: false,
  allowed_actions: ['request_cancellation'], pending_cancellation: null,
  items: [{ order_item_id: 30, product_name: 'Historical bean', price: '12.50', quantity: 2, subtotal: '25.00', seller_id: 20, shipped_at: null }],
  recipient_state: 'provided', recipient_masked: false,
  recipient: { name: 'Fictional', phone: 'fictional-phone', address: 'fictional-address' }, ...extra });
const application = (extra = {}) => ({ cancellation_id: 50, order_id: 10, requested_by: 7,
  reason: 'original reason', status: 'pending', created_at: '2026-12-21T00:00:00Z', ...extra });
const reply = (config, data) => ({ config, status: 200, data, headers: {} });
const failure = (config, status, code) => new AxiosError('private exception', 'ERR_BAD_RESPONSE', config, null,
  { status, config, headers: {}, data: { code, detail: 'private SQL or recipient', request_id: '00000000-0000-4000-8000-000000000009' } });
const settle = async () => { for (let i = 0; i < 8; i++) { await new Promise(resolve => setImmediate(resolve)); await nextTick(); } };
function setup(t, { mode = 'buyer', id = '10', role = mode === 'admin' ? 1 : mode === 'sales' ? 2 : 3, adapter } = {}) {
  const auth = reactive({ identityEpoch: 1, isLoggedIn: true, user: { user_id: role === 2 ? 20 : 7, role_id: role }, checkAuth: async () => true });
  const context = reactive({ mode, id }), calls = [];
  const api = axios.create({ adapter: async config => {
    calls.push(config);
    return adapter ? adapter(config) : reply(config, config.url.endsWith('cancellation-requests') ? [] : order());
  } });
  const view = useOrders(api, auth, context);
  t.after(view.dispose);
  return { auth, context, api, view, calls };
}

for (const [mode, role, url] of [['buyer', 3, '/orders/user/7'], ['sales', 2, '/orders/seller'], ['admin', 1, '/orders/all']]) {
  test(`${mode} list uses its authorized endpoint and server pagination`, async t => {
    const env = setup(t, { mode, role, id: null, adapter: config => {
      assert.equal(config.url, url); assert.deepEqual(config.params, { page: 2, limit: 25 });
      return reply(config, { items: [order()], total: 26, page: 2, limit: 25 });
    } });
    await env.view.load(2);
    assert.equal(env.view.page.value, 2); assert.equal(env.view.total.value, 26);
    assert.equal(env.view.detail.value, null);
    assert.equal(env.view.items.value.length, 1);
  });
}
for (const [mode, role] of [['admin', 3], ['sales', 3], ['buyer', 1]]) {
  test(`${role} cannot fetch ${mode} data`, async t => {
    const env = setup(t, { mode, role }); await env.view.load(); assert.equal(env.calls.length, 0);
  });
}
test('loading and empty list have separate states', async t => {
  let finish;
  const env = setup(t, { id: null, adapter: config => new Promise(resolve => { finish = () => resolve(reply(config, { items: [], total: 0, page: 1, limit: 25 })); }) });
  const work = env.view.load(); await settle();
  assert.equal(env.view.loading.value, true); finish(); await work;
  assert.equal(env.view.loading.value, false); assert.equal(env.view.total.value, 0);
});
test('legacy sales do not fetch general history or restore a whole-order total', async t => {
  const env = setup(t, { mode: 'sales', adapter: config => {
    assert.deepEqual(config.params, { sales: true });
    return reply(config, { order_id: 10, status: '待出貨', legacy: true, seller_total: '12.50', items: [], allowed_actions: [] });
  } });
  await env.view.load();
  assert.equal(env.calls.length, 1); assert.equal(env.view.detail.value.total, undefined);
  assert.equal(env.view.canRequest.value, false); assert.equal(env.view.canShip.value, false);
});
for (const mode of ['buyer', 'sales']) {
  test(`${mode} cancellation sends only trimmed reason and reloads detail/history`, async t => {
    let requested = false;
    const env = setup(t, { mode, adapter: config => {
      if (config.method === 'post') {
        assert.deepEqual(JSON.parse(config.data), { reason: 'reason' }); assert.equal(config.noAutoReplay, true);
        requested = true; return reply(config, application());
      }
      return reply(config, config.url.endsWith('cancellation-requests') ? (requested ? [application()] : [])
        : order({ pending_cancellation: requested ? application() : null }));
    } });
    await env.view.load(); env.view.begin('request'); env.view.reason.value = ' reason ';
    await env.view.submit();
    assert.equal(env.view.pending.value.status, 'pending'); assert.equal(env.view.canRequest.value, false);
    assert.equal(env.view.canShip.value, false); assert.equal(env.view.history.value.length, 1);
  });
}
for (const [mode, applicant] of [['buyer', 20], ['sales', 7]]) {
  test(`${mode} reviews only the opposite party and rejects blank review notes`, async t => {
    const env = setup(t, { mode, adapter: config => reply(config,
      config.url.endsWith('cancellation-requests') ? [application({ requested_by: applicant })]
        : order({ pending_cancellation: application({ requested_by: applicant }) })) });
    await env.view.load(); assert.equal(env.view.canReview.value, true);
    env.view.begin('rejected'); env.view.reviewNote.value = ' ';
    await env.view.submit(); assert.equal(env.calls.filter(c => c.method === 'patch').length, 0);
    env.view.reviewNote.value = ' not possible '; await env.view.submit();
    const write = env.calls.find(c => c.method === 'patch');
    assert.equal(write.url, '/orders/cancellation-requests/50');
    assert.deepEqual(JSON.parse(write.data), { decision: 'rejected', review_note: 'not possible' });
  });
}
for (const [mode, role, applicant] of [['buyer', 3, 7], ['sales', 2, 20], ['admin', 1, 7]]) {
  test(`${mode} never self-reviews or performs Admin general review`, async t => {
    const env = setup(t, { mode, role });
    await env.view.load(); env.view.detail.value.pending_cancellation = application({ requested_by: applicant });
    assert.equal(env.view.canReview.value, false); env.view.begin('approved'); await env.view.submit();
    assert.equal(env.calls.filter(c => c.method === 'patch').length, 0);
  });
}
for (const [mode, status, kind, method, suffix, body] of [
  ['sales', '待出貨', 'ship', 'patch', 'status', { status: '已出貨' }],
  ['admin', '已出貨', 'complete', 'patch', 'status', { status: '已完成' }],
  ['admin', '待出貨', 'special', 'post', 'special-cancel', { reason: 'controlled' }],
]) {
  test(`${kind} uses only its defined lifecycle contract`, async t => {
    const env = setup(t, { mode, adapter: config => reply(config, config.url.endsWith('cancellation-requests') ? [] : order({ status })) });
    await env.view.load(); env.view.begin(kind); env.view.reason.value = ' controlled '; await env.view.submit();
    const write = env.calls.find(c => c.method === method);
    assert.equal(write.url, `/orders/10/${suffix}`); assert.deepEqual(JSON.parse(write.data), body);
    assert.equal(write.noAutoReplay, true);
  });
}
for (const status of ['已出貨', '已完成', '已取消']) {
  test(`${status} never offers ordinary cancellation or shipping`, async t => {
    const env = setup(t, { mode: 'sales' }); await env.view.load(); env.view.detail.value.status = status;
    assert.equal(env.view.canRequest.value, false); assert.equal(env.view.canShip.value, false);
  });
}
for (const [status, code] of [[409, 'REVIEW_CONFLICT'], [409, 'STOCK_EVIDENCE_REQUIRED'], [503, 'AUDIT_UNAVAILABLE'], [undefined, undefined]]) {
  test(`${code || 'timeout'} queries latest state without repeating a mutation`, async t => {
    const env = setup(t, { mode: 'admin', adapter: config => {
      if (config.method === 'post') throw status ? failure(config, status, code) : new Error('raw private network payload');
      return reply(config, config.url.endsWith('cancellation-requests') ? [] : order());
    } });
    await env.view.load(); env.view.begin('special'); env.view.reason.value = 'controlled'; await env.view.submit();
    assert.equal(env.calls.filter(c => c.method === 'post').length, 1);
    assert.equal(env.calls.filter(c => c.url === '/orders/10').length, 2);
    assert.ok(env.view.error.value); assert.ok(!env.view.error.value.includes('private'));
  });
}
test('uncertain writes verify identity before readback and retain uncertainty when reads fail', async t => {
  let writes = 0, checks = 0;
  const env = setup(t, { adapter: config => {
    if (config.method === 'post') { writes++; throw new Error('timeout'); }
    if (writes) { assert.ok(checks > 0); throw failure(config, 503, 'AUDIT_UNAVAILABLE'); }
    return reply(config, config.url.endsWith('cancellation-requests') ? [] : order());
  } });
  env.auth.checkAuth = async () => { checks++; return true; };
  await env.view.load(); env.view.begin('request'); env.view.reason.value = 'reason'; await env.view.submit();
  assert.equal(checks, 1); assert.equal(env.view.detail.value, null); assert.equal(env.view.needsRefresh.value, true);
  const warning = env.view.notice.value; assert.match(warning, /尚無法確認/);
  await env.view.load();
  assert.equal(checks, 2); assert.equal(writes, 1); assert.equal(env.view.notice.value, warning);
});

for (const change of ['unverified', 'account', 'route', 'dispose']) {
  test(`uncertain write cannot read back after ${change} during identity verification`, async t => {
    let finish;
    const env = setup(t, { adapter: config => {
      if (config.method === 'post') throw new Error('timeout');
      return reply(config, config.url.endsWith('cancellation-requests') ? [] : order());
    } });
    env.auth.checkAuth = () => new Promise(resolve => { finish = resolve; });
    await env.view.load(); env.view.begin('request'); env.view.reason.value = 'reason';
    const work = env.view.submit(); await settle();
    const count = env.calls.length;
    if (change === 'account') { env.auth.identityEpoch++; env.auth.user = { user_id: 8, role_id: 3 }; }
    if (change === 'route') env.context.id = '11';
    if (change === 'dispose') env.view.dispose();
    finish(change !== 'unverified'); await work;
    assert.equal(env.calls.length, count); assert.equal(env.view.detail.value, null);
    if (change === 'unverified') { assert.equal(env.view.needsRefresh.value, true); assert.equal(env.view.processing.value, false); }
    else assert.equal(env.view.notice.value, '');
  });
}

test('Audit 503 on re-read clears all previous sensitive detail', async t => {
  let fail = false;
  const env = setup(t, { mode: 'sales', adapter: config => {
    if (fail) throw failure(config, 503, 'AUDIT_UNAVAILABLE');
    return reply(config, config.url.endsWith('cancellation-requests') ? [] : order());
  } });
  await env.view.load(); assert.equal(env.view.detail.value.recipient.name, 'Fictional');
  fail = true; await env.view.load(); assert.equal(env.view.detail.value, null); assert.deepEqual(env.view.history.value, []);
  assert.ok(env.view.requestId.value); assert.ok(!env.view.error.value.includes('private'));
});
test('422 preserves the input for correction, without pretending success', async t => {
  const env = setup(t, { adapter: config => {
    if (config.method === 'post') throw failure(config, 422, 'INVALID_INPUT');
    return reply(config, config.url.endsWith('cancellation-requests') ? [] : order());
  } });
  await env.view.load(); env.view.begin('request'); env.view.reason.value = 'reason'; await env.view.submit();
  assert.equal(env.view.reason.value, 'reason'); assert.ok(env.view.fieldError.value); assert.equal(env.view.notice.value, '');
});
test('duplicate submit and late account-A mutation cannot change account-B state', async t => {
  let finish;
  const env = setup(t, { adapter: config => config.method === 'post'
    ? new Promise(resolve => { finish = () => resolve(reply(config, application())); })
    : reply(config, config.url.endsWith('cancellation-requests') ? [] : order()) });
  await env.view.load(); env.view.begin('request'); env.view.reason.value = 'reason';
  const work = env.view.submit(); await settle(); await env.view.submit();
  assert.equal(env.calls.filter(c => c.method === 'post').length, 1);
  env.auth.identityEpoch++; env.auth.user = { user_id: 8, role_id: 3 };
  assert.equal(env.view.detail.value, null); finish(); await work;
  assert.equal(env.view.detail.value, null); assert.equal(env.view.notice.value, '');
});
test('late detail/history cannot refill after logout, route or mode changes', async t => {
  for (const change of ['logout', 'route', 'mode', 'dispose']) {
    let finish;
    const env = setup(t, { adapter: config => new Promise(resolve => { finish = () => resolve(reply(config, order())); }) });
    const work = env.view.load(); await settle();
    if (change === 'logout') env.auth.isLoggedIn = false;
    if (change === 'route') env.context.id = '11';
    if (change === 'mode') env.context.mode = 'sales';
    if (change === 'dispose') env.view.dispose();
    finish(); await work; assert.equal(env.view.detail.value, null);
  }
});
test('history discovering pending after detail blocks cancellation and shipping', async t => {
  const env = setup(t, { mode: 'sales', adapter: config => reply(config, config.url.endsWith('cancellation-requests') ? [application()] : order()) });
  await env.view.load(); assert.equal(env.view.canRequest.value, false); assert.equal(env.view.canShip.value, false);
});
test('lifecycle mutation refreshes credentials but is never replayed by Axios', async () => {
  let writes = 0, refreshes = 0;
  const api = axios.create({ adapter: config => { writes++; throw failure(config, 401, 'AUTH_INVALID'); } });
  installAuthRefresh(api, async () => { refreshes++; }, () => assert.fail());
  await assert.rejects(api.patch('/orders/10/status', { status: '已出貨' }, { noAutoReplay: true }));
  assert.equal(writes, 1); assert.equal(refreshes, 1);
});

for (const status of [401, 403, 404, 429]) {
  test(`${status} read failure clears detail and never exposes raw exceptions`, async t => {
    let fail = false;
    const env = setup(t, { adapter: config => {
      if (fail) throw failure(config, status, status === 401 ? 'AUTH_INVALID' : 'ROLE_FORBIDDEN');
      return reply(config, config.url.endsWith('cancellation-requests') ? [] : order());
    } });
    await env.view.load(); fail = true; await env.view.load();
    assert.equal(env.view.detail.value, null); assert.ok(env.view.error.value);
    assert.ok(!env.view.error.value.includes('private'));
  });
}
test('late cancellation history cannot repopulate after identity change', async t => {
  let finish;
  const env = setup(t, { adapter: config => config.url.endsWith('cancellation-requests')
    ? new Promise(resolve => { finish = () => resolve(reply(config, [application()])); }) : reply(config, order()) });
  const work = env.view.load(); await settle(); env.auth.identityEpoch++;
  finish(); await work; assert.equal(env.view.detail.value, null); assert.deepEqual(env.view.history.value, []);
});
test('legacy buyer and unrelated applicant do not gain general review controls', async t => {
  const env = setup(t); await env.view.load();
  env.view.detail.value.pending_cancellation = application({ requested_by: 99 });
  assert.equal(env.view.canReview.value, false);
  env.view.detail.value.pending_cancellation = application({ requested_by: 20 });
  env.view.detail.value.legacy = true;
  assert.equal(env.view.canReview.value, false); assert.equal(env.view.canRequest.value, false);
});
test('approving a Seller application omits optional note and uses trusted request id', async t => {
  const env = setup(t, { adapter: config => reply(config, config.url.endsWith('cancellation-requests') ? []
    : order({ pending_cancellation: application({ requested_by: 20 }) })) });
  await env.view.load(); env.view.begin('approved'); await env.view.submit();
  const write = env.calls.find(c => c.method === 'patch');
  assert.deepEqual(JSON.parse(write.data), { decision: 'approved', review_note: null });
  assert.equal(write.url, '/orders/cancellation-requests/50');
});

test('order state and forms never write persistent storage', async t => {
  let writes = 0;
  const local = globalThis.localStorage, session = globalThis.sessionStorage;
  globalThis.localStorage = globalThis.sessionStorage = { setItem() { writes++; } };
  t.after(() => { globalThis.localStorage = local; globalThis.sessionStorage = session; });
  const env = setup(t); await env.view.load(); env.view.begin('request'); env.view.reason.value = 'fictional';
  await env.view.submit(); env.auth.isLoggedIn = false;
  assert.equal(writes, 0); assert.equal(env.view.reason.value, ''); assert.equal(env.view.detail.value, null);
});

test('actual router definition isolates all six order routes and guards direct navigation', async () => {
  let source = await readFile(new URL('../src/router.js', import.meta.url), 'utf8');
  const components = [...source.matchAll(/^import (\w+) from ['"].*\.vue['"]/gm)].map(match => match[1]);
  source = source.replace(/^import .*$/gm, '').replace('export default router', 'return router');
  let guard;
  const auth = { isLoggedIn: true, user: { user_id: 7, role_id: 3 }, checkAuth: async () => auth.isLoggedIn };
  const factory = new Function('createRouter', 'createWebHashHistory', 'useAuthStore', ...components, source);
  const router = factory(options => ({ ...options, beforeEach(fn) { guard = fn; } }), () => ({}), () => auth, ...components.map(() => ({})));
  for (const [path, roles, mode] of [['/orders', [2, 3], 'buyer'], ['/orders/:id', [2, 3], 'buyer'],
    ['/seller/orders', [2], 'sales'], ['/seller/orders/:id', [2], 'sales'],
    ['/admin/orders', [1], 'admin'], ['/admin/orders/:id', [1], 'admin']]) {
    const route = router.routes.find(route => route.path === path);
    assert.ok(route); assert.deepEqual(route.meta.roles, roles); assert.equal(route.props?.mode ?? 'buyer', mode);
    for (const role of [1, 2, 3]) {
      auth.user.role_id = role;
      const outcome = await guard({ path: path.replace(':id', '10'), meta: route.meta });
      assert.equal(outcome === true, roles.includes(role));
    }
  }
  auth.isLoggedIn = false;
  assert.equal(await guard({ path: '/admin/orders/10', meta: { roles: [1] } }), '/admin/login');
  assert.equal(await guard({ path: '/orders/10', meta: { roles: [2, 3] } }), '/login');
});

// Compile and mount the actual SFC using Vue's renderer. No browser/DOM mock
// is presented as browser acceptance; this exercises template event bindings.
async function component(t, { mode = 'buyer', id = '10', data = order(), history = [], adapter } = {}) {
  const temp = await mkdtemp(join(tmpdir(), 'coffeehub-orders-component-'));
  const source = await readFile(new URL('../src/views/Orders.vue', import.meta.url), 'utf8');
  const descriptor = parse(source).descriptor;
  let code = compileScript(descriptor, { id: 'orders-test', inlineTemplate: true }).content;
  const vue = pathToFileURL(join(process.cwd(), 'node_modules/vue/index.mjs')).href;
  code = code.replaceAll(/from ['"]vue['"]/g, `from '${vue}'`)
    .replace(/import \{ useRoute \} from ['"]vue-router['"];?/, 'const useRoute = () => globalThis.__ordersTest.route;')
    .replace(/import \{ useAuthStore \} from ['"]@\/stores\/auth['"];?/, 'const useAuthStore = () => globalThis.__ordersTest.auth;')
    .replace(/import api from ['"]@\/api['"];?/, 'const api = globalThis.__ordersTest.api;')
    .replace(/from ['"]@\/composables\/useOrders.js['"]/, `from '${new URL('../src/composables/useOrders.js', import.meta.url).href}'`);
  const file = join(temp, 'Orders.mjs'); await writeFile(file, code);
  const auth = reactive({ isLoggedIn: true, identityEpoch: 1, user: { user_id: mode === 'sales' ? 20 : 7, role_id: mode === 'admin' ? 1 : mode === 'sales' ? 2 : 3 }, checkAuth: async () => true });
  const calls = [], route = reactive({ params: id == null ? {} : { id } });
  const api = axios.create({ adapter: async config => {
    calls.push(config);
    return adapter ? adapter(config) : reply(config, config.url.endsWith('cancellation-requests') ? history : data);
  } });
  globalThis.__ordersTest = { auth, route, api };
  const previousWindow = globalThis.window; globalThis.window = new EventTarget();
  const previousDocument = globalThis.Document, previousShadowRoot = globalThis.ShadowRoot;
  globalThis.Document = class {}; globalThis.ShadowRoot = class {};
  const node = (type, text = '') => ({ type, tagName: type.toUpperCase(), text, children: [], props: {}, parent: null,
    get options() { return this.children.filter(child => child.type === 'option'); },
    addEventListener() {}, removeEventListener() {}, getAttribute() { return null; }, getRootNode() { return { activeElement: null }; } });
  const renderer = createRenderer({
    createElement: type => node(type), createText: text => node('text', text), createComment: text => node('comment', text),
    setText: (n, text) => { n.text = text; }, setElementText: (n, text) => { n.text = text; n.children = []; },
    parentNode: n => n.parent, nextSibling: n => n.parent?.children[n.parent.children.indexOf(n) + 1] ?? null,
    patchProp: (n, key, old, value) => { n.props[key] = value; if (key === 'value') n.value = value; },
    insert(n, parent, anchor = null) { if (n.parent) { const at = n.parent.children.indexOf(n); if (at >= 0) n.parent.children.splice(at, 1); } n.parent = parent; const at = parent.children.indexOf(anchor); parent.children.splice(at < 0 ? parent.children.length : at, 0, n); },
    remove(n) { const at = n.parent?.children.indexOf(n); if (at >= 0) n.parent.children.splice(at, 1); n.parent = null; },
  });
  const root = node('root');
  const { default: Orders } = await import(pathToFileURL(file).href);
  const app = renderer.createApp(Orders, { mode });
  // A runtime render function keeps this test independent of a DOM compiler.
  const { h } = await import('vue');
  app.component('router-link', { props: ['to'], setup: (props, { slots }) => () => h('a', { href: props.to }, slots.default?.()) });
  app.mount(root); await settle();
  const nodes = () => { const all = []; const walk = n => { all.push(n); n.children.forEach(walk); }; walk(root); return all; };
  const text = () => nodes().filter(n => n.type !== 'comment').map(n => n.text).join(' ');
  t.after(async () => { await settle(); app.unmount(); globalThis.window = previousWindow; globalThis.Document = previousDocument; globalThis.ShadowRoot = previousShadowRoot; delete globalThis.__ordersTest; await rm(temp, { recursive: true, force: true }); });
  return { calls, auth, route, root, nodes, text };
}
for (const state of ['provided', 'missing', 'expired', 'cleared']) {
  test(`actual Orders component renders ${state} recipient state safely`, async t => {
    const env = await component(t, { data: order({ recipient_state: state }) });
    assert.ok(env.text().includes('Historical bean'));
    assert.equal(env.text().includes('fictional-address'), state === 'provided');
    assert.ok(env.text().includes({ provided: '已提供', missing: '未提供', expired: '已逾期，待清理', cleared: '已清理' }[state]));
  });
}
test('actual component honors Seller masking and clears content on logout', async t => {
  const env = await component(t, { mode: 'sales', data: order({ recipient_masked: true }) });
  assert.ok(env.text().includes('***')); assert.ok(!env.text().includes('fictional-address'));
  env.auth.isLoggedIn = false; await settle(); assert.ok(!env.text().includes('Historical bean'));
});
test('real component recovery does not restart when auth refreshes the same identity object', async t => {
  let written = false, checks = 0;
  const env = await component(t, { adapter: config => {
    if (config.method === 'post') { written = true; throw new Error('lost committed response'); }
    return reply(config, config.url.endsWith('cancellation-requests') ? (written ? [application()] : [])
      : order({ pending_cancellation: written ? application() : null }));
  } });
  env.auth.checkAuth = async () => {
    checks++;
    if (checks > 3) throw new Error('recursive verification');
    env.auth.user = { ...env.auth.user };
    return true;
  };
  env.nodes().find(n => n.type === 'button' && n.text === '申請取消').props.onClick(); await settle();
  env.nodes().find(n => n.type === 'textarea').props['onUpdate:modelValue']('fictional reason');
  env.nodes().find(n => n.type === 'form').props.onSubmit({ preventDefault() {} }); await settle();
  assert.equal(checks, 1);
  assert.equal(env.calls.filter(c => c.method === 'post').length, 1);
  assert.ok(env.text().includes('original reason'));
});

test('transient recovery identity loss retains only the generic warning flag outside the page', async t => {
  const env = await component(t, { adapter: config => {
    if (config.method === 'post') throw new Error('lost response');
    return reply(config, config.url.endsWith('cancellation-requests') ? [] : order());
  } });
  env.auth.checkAuth = async () => {
    env.auth.isLoggedIn = false; env.auth.identityEpoch++; env.auth.user = null;
    return false;
  };
  env.nodes().find(n => n.type === 'button' && n.text === '申請取消').props.onClick(); await settle();
  env.nodes().find(n => n.type === 'textarea').props['onUpdate:modelValue']('fictional reason');
  env.nodes().find(n => n.type === 'form').props.onSubmit({ preventDefault() {} }); await settle();
  assert.equal(env.auth.orderOutcomeUncertain, true);
  assert.ok(!env.text().includes('Fictional'));
  assert.ok(!env.text().includes('Historical bean'));
  assert.equal(env.calls.filter(c => c.method === 'post').length, 1);
});

for (const leave of [false, true]) {
  test(`BFCache restore verifies identity and ${leave ? 'ignores a late check after leaving again' : 'then reloads current detail'}`, async t => {
    const env = await component(t);
    let finish;
    env.auth.checkAuth = () => new Promise(resolve => { finish = resolve; });
    window.dispatchEvent(new Event('pagehide')); await settle();
    assert.ok(!env.text().includes('fictional-address'));
    const before = env.calls.length, event = new Event('pageshow');
    Object.defineProperty(event, 'persisted', { value: true });
    window.dispatchEvent(event); await settle();
    assert.equal(env.calls.length, before);
    if (leave) window.dispatchEvent(new Event('pagehide'));
    finish(true); await settle();
    assert.equal(env.calls.length, before + (leave ? 0 : 2));
    assert.equal(env.text().includes('fictional-address'), !leave);
  });
}

test('actual component request form validates, confirms and submits without Admin review', async t => {
  const env = await component(t);
  const button = env.nodes().find(n => n.type === 'button' && n.text === '申請取消');
  assert.ok(button); button.props.onClick(); await settle();
  const form = env.nodes().find(n => n.type === 'form');
  assert.ok(env.text().includes('申請不代表訂單立即取消'));
  form.props.onSubmit({ preventDefault() {} }); await settle();
  assert.equal(env.calls.filter(c => c.method === 'post').length, 0);
  const textarea = env.nodes().find(n => n.type === 'textarea');
  textarea.props['onUpdate:modelValue']('fictional reason');
  form.props.onSubmit({ preventDefault() {} }); await settle();
  assert.equal(env.calls.filter(c => c.method === 'post').length, 1);
  assert.ok(env.text().includes('等待對方處理'));
});

test('actual list component paginates without preloading recipient', async t => {
  const env = await component(t, { id: null, adapter: config => reply(config, {
    items: [order({ order_id: config.params.page })], total: 30, page: config.params.page, limit: 25,
  }) });
  assert.ok(!env.text().includes('fictional-address'));
  const next = env.nodes().find(n => n.type === 'button' && n.text === '下一頁');
  next.props.onClick(); await settle();
  assert.equal(env.calls.at(-1).params.page, 2); assert.ok(env.text().includes('第 2 頁'));
});
test('actual Seller legacy component omits general operations and protected header', async t => {
  const env = await component(t, { mode: 'sales', data: {
    order_id: 10, legacy: true, status: '待出貨', seller_total: '12.50', items: order().items, allowed_actions: [],
  } });
  assert.equal(env.calls.length, 1); assert.ok(env.text().includes('本人商品金額'));
  assert.ok(!env.text().includes('fictional-address'));
  assert.ok(!env.nodes().some(n => n.type === 'button' && ['申請取消', '模擬出貨'].includes(n.text)));
});
test('actual Admin component confirms special cancellation and never offers general review', async t => {
  const env = await component(t, { mode: 'admin', data: order({ pending_cancellation: application() }), history: [application()] });
  assert.ok(!env.nodes().some(n => n.type === 'button' && ['同意取消', '拒絕取消', '申請取消'].includes(n.text)));
  env.nodes().find(n => n.type === 'button' && n.text === 'Admin 特殊取消').props.onClick(); await settle();
  assert.ok(env.text().includes('將取消整張訂單'));
  env.nodes().find(n => n.type === 'textarea').props['onUpdate:modelValue']('controlled');
  env.nodes().find(n => n.type === 'form').props.onSubmit({ preventDefault() {} }); await settle();
  const writes = env.calls.filter(c => c.method === 'post'); assert.equal(writes.length, 1);
  assert.equal(writes[0].url, '/orders/10/special-cancel');
});
test('actual component drops sensitive content before a failed Audit re-read', async t => {
  let fail = false;
  const env = await component(t, { mode: 'sales', adapter: config => {
    if (fail) throw failure(config, 503, 'AUDIT_UNAVAILABLE');
    return reply(config, config.url.endsWith('cancellation-requests') ? [] : order());
  } });
  assert.ok(env.text().includes('fictional-address')); fail = true;
  env.nodes().find(n => n.type === 'button' && n.text === '重新查詢').props.onClick(); await settle();
  assert.ok(!env.text().includes('fictional-address')); assert.ok(env.text().includes('審計'));
});

for (const [mode, applicant, decision] of [['buyer', 20, 'rejected'], ['sales', 7, 'approved']]) {
  test(`actual ${mode} component confirms ${decision} for the opposite party`, async t => {
    const pending = application({ requested_by: applicant });
    const env = await component(t, { mode, data: order({ pending_cancellation: pending }), history: [pending] });
    assert.ok(!env.nodes().some(n => n.type === 'button' && n.text === '模擬出貨'));
    const label = decision === 'rejected' ? '拒絕取消' : '同意取消';
    env.nodes().find(n => n.type === 'button' && n.text === label).props.onClick(); await settle();
    const form = env.nodes().find(n => n.type === 'form');
    if (decision === 'rejected') {
      form.props.onSubmit({ preventDefault() {} }); await settle();
      assert.equal(env.calls.filter(c => c.method === 'patch').length, 0);
      assert.ok(env.text().includes('拒絕備註需為'));
      env.nodes().find(n => n.type === 'textarea').props['onUpdate:modelValue']('fictional review');
    }
    form.props.onSubmit({ preventDefault() {} }); await settle();
    const write = env.calls.find(c => c.method === 'patch');
    assert.equal(write.url, '/orders/cancellation-requests/50');
    assert.deepEqual(JSON.parse(write.data), { decision, review_note: decision === 'rejected' ? 'fictional review' : null });
  });
}

test('Seller switching from buyer to sales discards a late authorized buyer response', async t => {
  let finish;
  const env = setup(t, { role: 2, id: null, adapter: config => config.url.startsWith('/orders/user/')
    ? new Promise(resolve => { finish = () => resolve(reply(config, { items: [order()], total: 1, page: 1, limit: 25 })); })
    : reply(config, { items: [], total: 0, page: 1, limit: 25 }) });
  const old = env.view.load(); await settle(); env.context.mode = 'sales'; await env.view.load();
  finish(); await old; assert.deepEqual(env.view.items.value, []); assert.equal(env.view.total.value, 0);
});
