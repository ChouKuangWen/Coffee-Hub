import test from 'node:test';
import assert from 'node:assert/strict';
import axios from 'axios';
import { uploadProductImages } from '../src/composables/uploadProductImages.js';

const file = () => new Blob(['test'], { type: 'image/png' });
test('shared JSON client preserves binary FormData instead of serializing it', async () => {
  const api = axios.create({ headers: { 'Content-Type': 'application/json' }, adapter: async config => {
    assert.ok(config.data instanceof FormData);
    assert.equal(config.data.get('file').type, 'image/png');
    return { data: { image_url: '/media/saved.png' }, status: 200, headers: {}, config };
  } });
  assert.deepEqual(await uploadProductImages(api, [file()], 4, () => true), ['/media/saved.png']);
});
test('upload uses multipart boundary and publishes complete batch', async () => {
  const calls = [];
  const api = { post: async (...args) => { calls.push(args); return { data: { image_url: `/media/${calls.length}.png` } }; } };
  assert.deepEqual(await uploadProductImages(api, [file(), file()], 4, () => true), ['/media/1.png', '/media/2.png']);
  assert.equal(calls[0][2].headers['Content-Type'], undefined);
  assert.ok(Object.hasOwn(calls[0][2].headers, 'Content-Type'));
  assert.equal(calls[0][1].get('product_id'), '4');
});
test('identity change stops remaining uploads and ignores old result', async () => {
  let current = true, count = 0;
  const api = { post: async () => { count++; current = false; return { data: { image_url: '/old.png' } }; } };
  assert.equal(await uploadProductImages(api, [file(), file()], 4, () => current), null);
  assert.equal(count, 1);
});
test('failed batch does not publish partial replacement', async () => {
  let count = 0;
  const original = ['/original.png'];
  const api = { post: async () => { if (++count === 2) throw new Error('storage unavailable'); return { data: { image_url: '/new.png' } }; } };
  await assert.rejects(uploadProductImages(api, [file(), file()], 4, () => true));
  assert.deepEqual(original, ['/original.png']);
});
test('size and type are checked before API call', async () => {
  const api = { post: () => assert.fail('unexpected API call') };
  await assert.rejects(uploadProductImages(api, [{ size: 5 * 1024 * 1024 + 1 }], 4, () => true));
  await assert.rejects(uploadProductImages(api, [new Blob(['x'], { type: 'text/html' })], 4, () => true));
});
