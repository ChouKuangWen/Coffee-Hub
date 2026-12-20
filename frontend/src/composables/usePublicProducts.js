import { ref } from 'vue';

export function usePublicProducts(api, pageSize = 8) {
  const products = ref([]), currentPage = ref(0), totalProducts = ref(0);
  const loadingMore = ref(false), hasMore = ref(true), catalogError = ref('');
  let generation = 0;
  async function load(filters, append = false) {
    if (append && (loadingMore.value || !hasMore.value)) return;
    const ticket = ++generation, target = append ? currentPage.value + 1 : 1;
    loadingMore.value = true; catalogError.value = '';
    if (!append) { products.value = []; totalProducts.value = 0; hasMore.value = true; }
    const params = { page: target, limit: pageSize };
    for (const field of ['category', 'country', 'roast_level']) if (filters[field]) params[field] = filters[field];
    try {
      const { data } = await api.get('/products', { params });
      if (ticket !== generation) return;
      products.value = append ? [...products.value, ...data.items] : data.items;
      totalProducts.value = data.total; currentPage.value = data.page;
      hasMore.value = products.value.length < data.total;
    } catch {
      if (ticket === generation) catalogError.value = '無法載入商品，請稍後重試。';
    } finally { if (ticket === generation) loadingMore.value = false; }
  }
  function dispose() { generation++; products.value = []; }
  return { products, currentPage, totalProducts, loadingMore, hasMore, catalogError, load, dispose };
}
