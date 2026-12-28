import { ref, computed, watch } from 'vue';
export const emptyAuditFilters = () => ({ category: '', action: '', user_id: '', target_type: '', target_id: '', status: '', request_id: '', since: '', until: '' });
export function auditUTC(value) {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value)) throw new Error('INVALID_DATE');
  const date = new Date(`${value}:00+08:00`);
  if (!Number.isFinite(date.getTime()) || new Date(date.getTime() + 8 * 3600000).toISOString().slice(0, 16) !== value) throw new Error('INVALID_DATE');
  return date.toISOString();
}
export function useAuditLogs(api, auth) {
  const filters = ref(emptyAuditFilters()), items = ref([]), total = ref(0), page = ref(1), limit = ref(25), loading = ref(false), error = ref('');
  const authorized = computed(() => auth.isLoggedIn && auth.user?.role_id === 1
    && Number.isSafeInteger(auth.user?.user_id) && auth.user.user_id > 0);
  const identity = () => `${auth.identityEpoch}:${auth.isLoggedIn}:${auth.user?.user_id}:${auth.user?.role_id}`;
  let generation = 0, disposed = false, hidden = false, visit = 0;
  function reset() { generation++; items.value = []; total.value = 0; loading.value = false; error.value = ''; }
  const stop = watch(identity, () => { reset(); filters.value = emptyAuditFilters(); page.value = 1; }, { flush: 'sync' });
  // 身分、頁面與查詢版本都相符才接收結果，避免晚到回應恢復舊帳號的 Audit 資料。
  const current = (version, key) => !disposed && !hidden && authorized.value && version === generation && key === identity();
  async function load(target = 1) {
    reset();
    if (disposed || hidden || !authorized.value) return false;
    const version = generation, key = identity(); loading.value = true;
    try {
      if (!Number.isSafeInteger(target) || target < 1 || !Number.isInteger(limit.value) || limit.value < 1 || limit.value > 100) throw new Error('INPUT');
      const params = { page: target, limit: limit.value };
      for (const [name, value] of Object.entries(filters.value)) {
        if (value !== '') params[name] = ['since', 'until'].includes(name) ? auditUTC(value) : String(value).trim();
      }
      if (params.user_id && !/^[1-9]\d*$/.test(params.user_id)) throw new Error('INPUT');
      if (params.since && params.until && params.since > params.until) throw new Error('INPUT');
      const { data } = await api.get('/audit-logs', { params });
      if (!current(version, key)) return false;
      if (!Array.isArray(data?.items) || !Number.isInteger(data.total) || data.page !== target || data.limit !== limit.value) throw new Error('RESPONSE');
      items.value = data.items; total.value = data.total; page.value = data.page; return true;
    } catch (failure) {
      if (current(version, key)) {
        items.value = []; total.value = 0;
        error.value = failure.response?.data?.code === 'AUDIT_UNAVAILABLE' ? '必要查閱紀錄暫時無法保存，未取得審計資料，請稍後手動查詢。'
          : ({ 401: '登入已失效，請重新登入。', 403: '沒有查閱權限。', 422: '請檢查篩選條件。' }[failure.response?.status])
            || (['INPUT', 'INVALID_DATE'].includes(failure.message) ? '請檢查日期範圍、會員 ID 及分頁條件。' : '審計資料暫時無法載入，請稍後手動查詢。');
      }
      return false;
    } finally { if (current(version, key)) loading.value = false; }
  }
  function clearFilters() { filters.value = emptyAuditFilters(); return load(1); }
  function hide() { hidden = true; visit++; reset(); }
  async function restore(event) {
    // BFCache 會保留頁面記憶體；恢復時先清空資料並重新查證身分，再允許查詢。
    if (!event.persisted) return;
    hidden = true; reset(); const ticket = ++visit;
    const valid = await auth.checkAuth();
    if (disposed || ticket !== visit) return;
    hidden = false;
    if (!valid || !authorized.value) {
      error.value = '目前無法確認登入身分，請重新確認登入狀態後再查詢。';
      return;
    }
    await load(1);
  }
  function dispose() { disposed = true; visit++; stop(); reset(); }
  return { filters, items, total, page, limit, loading, error, authorized, load, clearFilters, hide, restore, dispose };
}
