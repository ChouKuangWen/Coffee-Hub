import test from 'node:test';
import assert from 'node:assert/strict';
import axios, { AxiosError } from 'axios';
import { useMemberDirectory } from '../src/composables/useMemberDirectory.js';

const summary = { user_id: 8, username: 'member', role_id: 3, is_active: true, created_at: null };
const detail = { ...summary, email: 'member@example.com', phone: '0900000000', address: 'private-test-address' };
const response = (config, data) => ({ status: 200, data, headers: {}, config });

test('loading a page requests only paginated summaries, never preloads details', async () => {
  const calls = [];
  const api = axios.create({ adapter: async config => {
    calls.push(config);
    return response(config, { items: [summary], total: 30, page: 2, limit: 25 });
  } });
  const directory = useMemberDirectory(api);
  await directory.loadPage(2);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/users/');
  assert.deepEqual(calls[0].params, { page: 2, limit: 25 });
  assert.deepEqual(directory.users.value, [summary]);
  assert.equal(directory.total.value, 30);
  assert.equal(directory.page.value, 2);
  assert.equal(directory.memberDetail.value, null);
  assert.equal(directory.listLoading.value, false);
});

test('explicit detail lookup is separate and closing removes sensitive state', async () => {
  const api = axios.create({ adapter: async config => {
    assert.equal(config.method, 'get');
    assert.equal(config.url, '/users/8');
    assert.equal(config.data, undefined); // 不要求額外查閱理由。
    return response(config, detail);
  } });
  const directory = useMemberDirectory(api);
  await directory.openDetail(8);
  assert.deepEqual(directory.memberDetail.value, detail);
  directory.closeDetail();
  assert.equal(directory.memberDetail.value, null);
});

test('audit failure clears previous detail and propagates error without member values', async () => {
  const api = axios.create({ adapter: async config => {
    if (config.url === '/users/8') return response(config, detail);
    throw new AxiosError('Unavailable', 'ERR_BAD_RESPONSE', config, null, {
      status: 503, data: { code: 'AUDIT_UNAVAILABLE' }, config, headers: {},
    });
  } });
  const directory = useMemberDirectory(api);
  await directory.openDetail(8);
  await assert.rejects(directory.openDetail(9), error => error.response.status === 503);
  assert.equal(directory.memberDetail.value, null);
  assert.equal(directory.detailLoading.value, false);
});

test('late detail response cannot restore data after dialog closes', async () => {
  let finish;
  const api = axios.create({ adapter: config => new Promise(resolve => {
    finish = () => resolve(response(config, detail));
  }) });
  const directory = useMemberDirectory(api);
  const request = directory.openDetail(8);
  directory.closeDetail();
  finish();
  await request;
  assert.equal(directory.memberDetail.value, null);
});

test('reset ignores in-flight page results after leaving the member page', async () => {
  let finish;
  const api = axios.create({ adapter: config => new Promise(resolve => {
    finish = () => resolve(response(config, { items: [summary], total: 1, page: 1, limit: 25 }));
  }) });
  const directory = useMemberDirectory(api);
  const request = directory.loadPage();
  directory.reset();
  finish();
  await request;
  assert.deepEqual(directory.users.value, []);
  assert.equal(directory.total.value, 0);
  assert.equal(directory.memberDetail.value, null);
});

test('moving to another page clears existing sensitive details', async () => {
  const api = axios.create({ adapter: async config => response(config,
    config.url === '/users/8' ? detail : { items: [], total: 0, page: 1, limit: 25 }) });
  const directory = useMemberDirectory(api);
  await directory.openDetail(8);
  await directory.loadPage();
  assert.equal(directory.memberDetail.value, null);
  assert.deepEqual(directory.users.value, []);
});
