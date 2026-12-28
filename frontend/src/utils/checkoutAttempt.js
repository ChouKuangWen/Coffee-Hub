const prefix = 'coffeehub.checkout.';

export function checkoutStorage() {
  try { return globalThis.sessionStorage || null; } catch { return null; }
}

export function checkoutStorageKey(user) {
  return Number.isSafeInteger(user?.user_id) && [2, 3].includes(user?.role_id)
    ? `${prefix}${user.user_id}.${user.role_id}` : null;
}

// sessionStorage 的值只存 UUID，鍵名用來對應已驗證的買家與角色。
// 它只是恢復查詢的線索，不能取代後端授權。
export function clearCheckoutKeys(except = null, storage = checkoutStorage()) {
  if (!storage) return;
  try {
    const remove = [];
    for (let i = 0; i < storage.length; i++) {
      const key = storage.key(i);
      if (key?.startsWith(prefix) && key !== except) remove.push(key);
    }
    remove.forEach(key => storage.removeItem(key));
  } catch { /* 儲存功能可能被停用；結帳入口仍會在無法安全保存時拒絕送出。 */ }
}
