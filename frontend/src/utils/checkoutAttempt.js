const prefix = 'coffeehub.checkout.';

export function checkoutStorage() {
  try { return globalThis.sessionStorage || null; } catch { return null; }
}

export function checkoutStorageKey(user) {
  return Number.isSafeInteger(user?.user_id) && [2, 3].includes(user?.role_id)
    ? `${prefix}${user.user_id}.${user.role_id}` : null;
}

// Only a UUID is stored as the value. The namespace associates it with the
// verified buyer; it never provides authorization to the backend.
export function clearCheckoutKeys(except = null, storage = checkoutStorage()) {
  if (!storage) return;
  try {
    const remove = [];
    for (let i = 0; i < storage.length; i++) {
      const key = storage.key(i);
      if (key?.startsWith(prefix) && key !== except) remove.push(key);
    }
    remove.forEach(key => storage.removeItem(key));
  } catch { /* Storage may be disabled; checkout itself fails closed. */ }
}
