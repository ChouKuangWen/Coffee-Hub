import { ref, watch } from 'vue';

const identity = auth => auth.isLoggedIn && auth.user ? `${auth.user.user_id}:${auth.user.role_id}` : '';
const adminFields = ['is_active', 'main_image', 'sub_images'];
export const productFields = ['name', 'price', 'stock', 'product_category', 'continent', 'country', 'region',
  'process_method', 'roast_level', 'variety', 'grade_size', 'harvest_year', 'altitude',
  'moisture_content', 'density', 'flavor_tags', 'description', ...adminFields];

export function productPayload(form, role, original = null) {
  const keys = role === 1 ? adminFields : productFields;
  const payload = Object.fromEntries(keys.filter(key => Object.hasOwn(form, key)).map(key => {
    let value = form[key];
    if (['price', 'moisture_content'].includes(key) && value !== null) value = String(value);
    else if (typeof value === 'string' && !value.trim()) value = null;
    return [key, value];
  }));
  if (original === null) return payload;
  const before = productPayload(original, role);
  return Object.fromEntries(Object.entries(payload).filter(([key, value]) => JSON.stringify(value) !== JSON.stringify(before[key])));
}

export function useProductManagement(api, auth) {
  const products = ref([]), total = ref(0), page = ref(1), limit = 25;
  const loading = ref(false), busy = ref(false), error = ref(''), message = ref('');
  let generation = 0, read = 0;
  function reset() {
    generation++; read++;
    products.value = []; total.value = 0; page.value = 1;
    loading.value = busy.value = false; error.value = message.value = '';
  }
  const stop = watch(() => identity(auth), reset, { flush: 'sync' });
  const valid = (ticket, owner) => ticket === generation && identity(auth) === owner && owner !== '';
  async function loadPage(target = page.value) {
    const ticket = generation, owner = identity(auth), request = ++read;
    if (!owner || ![1, 2].includes(auth.user.role_id)) return false;
    products.value = []; loading.value = true; error.value = '';
    try {
      const { data } = await api.get('/products/dashboard', { params: { page: target, limit } });
      if (!valid(ticket, owner) || request !== read) return false;
      products.value = data.items; total.value = data.total; page.value = data.page;
      return true;
    } catch {
      if (valid(ticket, owner) && request === read) error.value = '無法載入商品，請稍後重試。';
      return false;
    } finally { if (valid(ticket, owner) && request === read) loading.value = false; }
  }
  async function mutate(send) {
    if (busy.value || !identity(auth) || ![1, 2].includes(auth.user?.role_id)) return null;
    const ticket = generation, owner = identity(auth);
    busy.value = true; error.value = message.value = '';
    try {
      const response = await send();
      if (!valid(ticket, owner)) return null;
      message.value = '商品操作已完成。';
      await loadPage();
      return valid(ticket, owner) ? response : null;
    } catch (failure) {
      if (valid(ticket, owner)) error.value = failure.response?.data?.code === 'PRODUCT_FIELD_FORBIDDEN'
        ? '目前角色無法修改這些欄位。' : '操作未能確認成功，請重新查詢後再試。';
      return null;
    } finally { if (valid(ticket, owner)) busy.value = false; }
  }
  function save(form, id = null, original = null) {
    if (!id && auth.user?.role_id !== 2) return null;
    const payload = productPayload(form, auth.user?.role_id, id ? original : null);
    return mutate(() => id ? api.patch(`/products/${id}`, payload) : api.post('/products/', payload));
  }
  function deactivate(id) { return mutate(() => api.delete(`/products/${id}`)); }
  function dispose() { stop(); reset(); }
  return { products, total, page, limit, loading, busy, error, message, loadPage, save, deactivate, dispose };
}
