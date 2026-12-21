import { ref, computed, watch } from 'vue';
import { checkoutStorage, checkoutStorageKey } from '../utils/checkoutAttempt.js';

const blank = () => ({ name: '', phone: '', address: '' });
const identity = auth => auth.isLoggedIn && [2, 3].includes(auth.user?.role_id)
  ? `${auth.user.user_id}:${auth.user.role_id}:${auth.identityEpoch}` : '';
const selection = cart => cart.selectedItems.map(item => [item.cart_item_id, item.quantity,
  item.product?.owner_id, item.product?.name, item.product?.price, item.product?.stock])
  .sort((a, b) => a[0] - b[0]);
const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const money = value => typeof value === 'string' && /^\d+\.\d{2}$/.test(value);
const orderStates = ['待付款', '已付款', '待出貨', '已出貨', '已完成', '已取消'];
function confirmedOrder(data, summary) {
  return Number.isSafeInteger(data?.order_id) && data.order_id > 0 && orderStates.includes(data.status)
    && data.currency === 'TWD' && (money(data.total) || (summary && data.total === null))
    && (summary || (typeof data.replayed === 'boolean' && Array.isArray(data.items) && data.items.length > 0
      && data.items.every(item => Number.isSafeInteger(item.order_item_id) && item.order_item_id > 0
        && Number.isSafeInteger(item.quantity) && item.quantity > 0 && money(item.price) && money(item.subtotal))));
}

export function useCheckout(api, auth, cart, {
  storage = checkoutStorage(), uuid = () => globalThis.crypto.randomUUID(),
} = {}) {
  const recipient = ref(blank()), phase = ref('idle'), key = ref(null);
  const message = ref(''), result = ref(null), summaryOnly = ref(false);
  let generation = 0, payload = null, disposed = false;
  const working = computed(() => ['preparing', 'sending', 'recovering'].includes(phase.value));
  const locked = computed(() => working.value || key.value !== null);
  const canRetry = computed(() => !!payload && ['retry', 'unconfirmed'].includes(phase.value));
  const valid = (ticket, owner) => !disposed && ticket === generation && owner !== '' && identity(auth) === owner;

  function reset() {
    generation++; payload = null; recipient.value = blank(); key.value = null;
    result.value = null; summaryOnly.value = false; message.value = ''; phase.value = 'idle';
  }
  const stop = watch(() => identity(auth), (owner, previous) => {
    if (previous && (owner || auth.isLoggedIn)) {
      const [id, role] = previous.split(':');
      try { storage?.removeItem(checkoutStorageKey({ user_id: Number(id), role_id: Number(role) })); } catch { /* unavailable */ }
    }
    reset();
  }, { flush: 'sync' });

  function storedKey() {
    if (!storage) throw new Error('storage unavailable');
    const saved = storage.getItem(checkoutStorageKey(auth.user));
    if (saved !== null && !uuidPattern.test(saved)) throw new Error('invalid saved key');
    return saved;
  }
  function forget() {
    storage?.removeItem(checkoutStorageKey(auth.user));
    key.value = null; payload = null;
  }
  async function verify(ticket, owner) {
    try {
      const { data } = await api.get('/auth/me', { timeout: 15000 });
      if (!valid(ticket, owner)) return false;
      auth.setLoginStatus(true, data, { notify: false });
      return valid(ticket, owner);
    } catch (error) {
      if (valid(ticket, owner)) {
        const definitive = [401, 403].includes(error.response?.status);
        auth.clearSession({ notify: definitive, preserveCheckoutKey: !definitive });
      }
      throw error;
    }
  }
  function validate() {
    for (const [field, limit, label] of [['name', 50, '收件姓名'], ['phone', 20, '電話'], ['address', 255, '地址']]) {
      if (!recipient.value[field].trim() || Array.from(recipient.value[field].trim()).length > limit)
        return `${label}須填寫，長度不可超過 ${limit} 個字。`;
    }
    return '';
  }
  async function refreshCart(ticket, owner) {
    let refreshed = false;
    try { refreshed = await cart.fetchCart(true); } catch { /* A confirmed order stays successful. */ }
    if (valid(ticket, owner) && !refreshed)
      message.value += ' 購物車尚未重新載入，請稍後手動更新。';
  }
  async function accept(data, summary, ticket, owner) {
    if (!valid(ticket, owner)) return;
    if (!confirmedOrder(data, summary)) throw new Error('unconfirmed response');
    // Keep only fields displayed by this page, never retain the returned recipient.
    result.value = { order_id: data.order_id, status: data.status, total: data.total,
      currency: data.currency, items: summary ? [] : (data.items || []).map(item => ({
        order_item_id: item.order_item_id, product_name: item.product_name,
        price: item.price, quantity: item.quantity, subtotal: item.subtotal,
      })), replayed: summary ? null : data.replayed };
    summaryOnly.value = summary; phase.value = 'success'; recipient.value = blank(); payload = null;
    message.value = summary ? '已確認原訂單建立成功。' : data.replayed ? '已確認原訂單，沒有重複建單。' : '模擬訂單已建立成功。';
    try { forget(); } catch { message.value += ' 分頁結帳鍵暫時無法清除，重新整理後只會查詢原結果。'; key.value = null; }
    await refreshCart(ticket, owner);
  }
  async function send(ticket, owner) {
    phase.value = 'sending';
    try {
      const { data, status } = await api.post('/orders/', payload, { timeout: 20000 });
      if (![200, 201].includes(status) || data?.replayed !== (status === 200)) throw new Error('unconfirmed response');
      await accept(data, false, ticket, owner);
    } catch (error) {
      if (!valid(ticket, owner)) return;
      const code = error.response?.data?.code;
      const rejected = {
        CART_CHANGED: '購物車已變更，請重新確認選取品項與數量。',
        INSUFFICIENT_STOCK: '庫存不足，請依最新購物車重新選取。',
        MIXED_SELLER_CHECKOUT: '每次只能結帳同一位 Seller 的商品，請重新選取。',
        SELF_PURCHASE_FORBIDDEN: '不能購買自己的商品，請重新選取。',
        INVALID_INPUT: '收件資料或品項格式不符合要求，請檢查後再試。',
        ROLE_FORBIDDEN: '目前身分或環境不允許模擬結帳。',
      };
      if (rejected[code]) {
        phase.value = 'rejected'; message.value = rejected[code];
        try { forget(); } catch { phase.value = 'unknown'; }
        await refreshCart(ticket, owner);
      } else if (['TRANSACTION_RETRY', 'CHECKOUT_FAILED', 'AUTH_INVALID', 'CSRF_REJECTED'].includes(code)) {
        phase.value = 'retry';
        message.value = code === 'TRANSACTION_RETRY' ? '本次交易已 Rollback，可由您以原鍵及原內容重試。'
          : '本次未完成，請確認登入與連線狀態，再明確操作重試原內容。';
      } else {
        phase.value = 'unknown';
        if (code === 'IDEMPOTENCY_CONFLICT') payload = null;
        message.value = code === 'IDEMPOTENCY_CONFLICT'
          ? '原結帳鍵已用於不同內容，請先查詢原結果，不能直接換鍵重送。'
          : '目前無法確認結帳結果，請查詢原結果；尚不能判定訂單失敗。';
      }
    }
  }
  async function start() {
    if (locked.value || cart.busy || cart.loading || !identity(auth)) return;
    message.value = validate(); if (message.value) return;
    const ticket = generation, owner = identity(auth), before = JSON.stringify(selection(cart));
    phase.value = 'preparing'; result.value = null;
    try {
      if (!await verify(ticket, owner)) return;
      const saved = storedKey();
      if (saved) { key.value = saved; recipient.value = blank(); phase.value = 'unknown'; message.value = '已有尚待確認的結帳鍵，請先查詢原結果。'; return; }
      if (!await cart.fetchCart(true) || !valid(ticket, owner)) {
        if (valid(ticket, owner)) { phase.value = 'rejected'; message.value = '無法更新購物車，請稍後重試。'; }
        return;
      }
      const items = cart.selectedItems;
      if (JSON.stringify(selection(cart)) !== before || !items.length || items.some(item => !cart.eligible(item))
          || new Set(items.map(item => item.product.owner_id)).size !== 1) {
        phase.value = 'rejected'; message.value = '選取品項、數量或商品資料已變更，請重新確認後再結帳。'; return;
      }
      const attempt = uuid(); if (!uuidPattern.test(attempt)) throw new Error('UUID unavailable');
      payload = Object.freeze({ checkout_key: attempt,
        items: Object.freeze(items.map(item => Object.freeze({ cart_item_id: item.cart_item_id, quantity: item.quantity }))),
        recipient: Object.freeze(Object.fromEntries(['name', 'phone', 'address'].map(field => [field, recipient.value[field].trim()]))) });
      storage.setItem(checkoutStorageKey(auth.user), attempt); key.value = attempt;
      await send(ticket, owner);
    } catch {
      if (!valid(ticket, owner)) return;
      phase.value = key.value ? 'unknown' : 'rejected';
      message.value = key.value ? '目前無法確認結帳結果，請保留原鍵並再次查詢。' : '無法確認身分或安全保存結帳鍵，尚未送出結帳。請確認連線、HTTPS 與分頁儲存可用。';
    }
  }
  async function lookup() {
    if (working.value || !key.value || !identity(auth)) return;
    const ticket = generation, owner = identity(auth), saved = key.value;
    phase.value = 'recovering';
    try {
      if (!await verify(ticket, owner)) return;
      const { data } = await api.get(`/orders/checkout-result/${saved}`, { timeout: 15000 });
      if (data?.checkout_key?.toLowerCase() !== saved.toLowerCase()) throw new Error('unconfirmed response');
      await accept(data.order, true, ticket, owner);
    } catch (error) {
      if (!valid(ticket, owner)) return;
      const absent = error.response?.status === 404 && error.response?.data?.code === 'CHECKOUT_RESULT_NOT_FOUND';
      phase.value = absent ? 'unconfirmed' : 'unknown';
      message.value = absent ? '尚無可確認結果，原請求仍可能在處理中。可再次查詢或查看本人訂單。'
        : '目前無法查證，請保留原結帳鍵並稍後再次查詢。';
    }
  }
  async function retry() {
    if (!canRetry.value || working.value || !identity(auth)) return;
    const ticket = generation, owner = identity(auth);
    phase.value = 'preparing';
    try { if (await verify(ticket, owner)) await send(ticket, owner); }
    catch { if (valid(ticket, owner)) { phase.value = 'unknown'; message.value = '目前無法確認登入或原結帳結果，請稍後查詢。'; } }
  }
  async function initialize() {
    reset();
    const ticket = generation, owner = identity(auth);
    if (!owner) return;
    phase.value = 'preparing';
    try {
      if (!await verify(ticket, owner)) return;
      key.value = storedKey(); phase.value = key.value ? 'unknown' : 'idle';
    } catch {
      if (valid(ticket, owner)) { phase.value = 'rejected'; message.value = '目前無法確認登入或讀取分頁結帳鍵，請稍後重新載入。'; }
      return;
    }
    if (key.value && valid(ticket, owner)) await lookup();
  }
  function dispose() { disposed = true; stop(); reset(); }
  return { recipient, phase, key, message, result, summaryOnly, working, locked, canRetry,
    start, retry, lookup, initialize, suspend: reset, dispose };
}
