import test from 'node:test';
import assert from 'node:assert/strict';
import { reactive } from 'vue';
import { readFile } from 'node:fs/promises';
import { useAuditLogs, auditUTC } from '../src/composables/useAuditLogs.js';

function setup(t, get = async (_url, { params }) => ({ data: { items: [{ id: 1, reason: '<script>private</script>' }], total: 51, page: params.page, limit: params.limit } })) {
  const auth = reactive({ identityEpoch: 1, isLoggedIn: true, user: { user_id: 1, role_id: 1 }, checkAuth: async () => true });
  const calls = [], view = useAuditLogs({ get: (...args) => { calls.push(args); return get(...args); } }, auth);
  t.after(view.dispose); return { auth, view, calls };
}
test('audit pagination, all filters and Taiwan UTC conversion', async t => {
  const { view, calls } = setup(t);
  Object.assign(view.filters.value, { category: 'ACCOUNT', action: 'UPDATE', user_id: '7', target_type: 'USER', target_id: '7', status: 'SUCCESS', request_id: 'trace', since: '2026-12-22T09:00', until: '2026-12-22T10:00' });
  assert.equal(await view.load(2), true);
  assert.equal(calls[0][0], '/audit-logs');
  assert.deepEqual(calls[0][1].params, { page: 2, limit: 25, category: 'ACCOUNT', action: 'UPDATE', user_id: '7', target_type: 'USER', target_id: '7', status: 'SUCCESS', request_id: 'trace', since: '2026-12-22T01:00:00.000Z', until: '2026-12-22T02:00:00.000Z' });
  await view.clearFilters(); assert.deepEqual(calls[1][1].params, { page: 1, limit: 25 });
});
for (const role of [2, 3]) test(`non-admin role ${role} cannot query`, async t => {
  const { auth, view, calls } = setup(t); auth.user.role_id = role;
  await view.load(); assert.equal(calls.length, 0); assert.equal(view.items.value.length, 0);
});
for (const status of [401, 403, 503]) test(`audit ${status} clears protected results without automatic retry`, async t => {
  let fail = false;
  const { view, calls } = setup(t, async (_url, { params }) => {
    if (fail) throw { response: { status, data: { code: status === 503 ? 'AUDIT_UNAVAILABLE' : 'AUTH_INVALID', detail: 'private SQL' } } };
    return { data: { items: [{ id: 1 }], total: 1, ...params } };
  });
  await view.load(); fail = true; assert.equal(await view.load(), false);
  assert.equal(view.items.value.length, 0); assert.ok(view.error.value); assert.equal(view.error.value.includes('private'), false); assert.equal(calls.length, 2);
});
for (const change of ['logout', 'account', 'role', 'epoch', 'dispose', 'hide']) test(`late audit ignored after ${change}`, async t => {
  let finish; const { auth, view } = setup(t, () => new Promise(resolve => { finish = resolve; }));
  const pending = view.load();
  if (change === 'logout') { auth.isLoggedIn = false; auth.user = null; }
  if (change === 'account') auth.user = { user_id: 2, role_id: 1 };
  if (change === 'role') auth.user.role_id = 2;
  if (change === 'epoch') auth.identityEpoch++;
  if (change === 'dispose') view.dispose();
  if (change === 'hide') view.hide();
  finish({ data: { items: [{ id: 1 }], total: 1, page: 1, limit: 25 } }); await pending;
  assert.equal(view.items.value.length, 0);
});
test('older query never overwrites newer pagination', async t => {
  const queue = []; const { view } = setup(t, () => new Promise(resolve => queue.push(resolve)));
  const old = view.load(1), newer = view.load(2);
  queue[1]({ data: { items: [{ id: 2 }], total: 50, page: 2, limit: 25 } }); await newer;
  queue[0]({ data: { items: [{ id: 1 }], total: 50, page: 1, limit: 25 } }); await old;
  assert.equal(view.items.value[0].id, 2);
});
test('BFCache revalidates identity and never loads after leaving again', async t => {
  const { view, auth, calls } = setup(t); await view.load(); view.hide();
  let verify; auth.checkAuth = () => new Promise(resolve => { verify = resolve; });
  const work = view.restore({ persisted: true }); view.hide(); verify(true); await work;
  assert.equal(calls.length, 1); assert.equal(view.items.value.length, 0);
  auth.checkAuth = async () => true; await view.restore({ persisted: true }); assert.equal(calls.length, 2);
});
test('empty list remains successful', async t => {
  const { view } = setup(t, async () => ({ data: { items: [], total: 0, page: 1, limit: 25 } }));
  assert.equal(await view.load(), true); assert.equal(view.error.value, '');
});
test('BFCache can show only the newly verified Admin after account change', async t => {
  const { view, auth, calls } = setup(t); await view.load(); view.hide();
  auth.checkAuth = async () => { auth.user = { user_id: 2, role_id: 1 }; auth.identityEpoch++; return true; };
  await view.restore({ persisted: true });
  assert.equal(calls.length, 2); assert.equal(auth.user.user_id, 2); assert.equal(view.items.value.length, 1);
});
test('temporary BFCache identity failure can recover after later verified login', async t => {
  const { view, auth, calls } = setup(t); await view.load(); view.hide();
  auth.checkAuth = async () => { auth.isLoggedIn=false; auth.user=null; auth.identityEpoch++; return false; };
  await view.restore({ persisted: true });
  assert.equal(view.items.value.length, 0); assert.equal(calls.length, 1);
  auth.user={user_id:2,role_id:1};auth.isLoggedIn=true;auth.identityEpoch++;
  assert.equal(await view.load(), true); assert.equal(calls.length, 2);
});
for (const value of ['2026-02-30T09:00', 'invalid', '2026-12-22']) test(`reject invalid date ${value}`, () => assert.throws(() => auditUTC(value)));
test('UI uses escaped text, existing Admin route, no persistence or exports', async () => {
  const files = await Promise.all(['frontend/src/views/AuditLogs.vue', 'frontend/src/composables/useAuditLogs.js', 'frontend/src/router.js'].map(path => readFile(new URL(`../../${path}`, import.meta.url), 'utf8')));
  assert.match(files[2], /path: '\/admin\/audit-logs'.*roles: \[1\]/);
  assert.match(files[0], /JSON.stringify/); assert.match(files[0], /pagehide/); assert.match(files[0], /pageshow/);
  assert.doesNotMatch(files.slice(0, 2).join(''), /v-html|localStorage|sessionStorage|setInterval|createObjectURL|download=/);
});
