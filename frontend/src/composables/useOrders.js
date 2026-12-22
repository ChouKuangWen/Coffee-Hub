import { ref, computed, watch } from 'vue';

const unshipped = ['待付款', '已付款', '待出貨'];
const errors = {
  CANCELLATION_PENDING: '訂單已有待審取消申請，請查看最新狀態。',
  ORDER_STATE_CONFLICT: '訂單狀態已改變，目前無法執行此操作。',
  REVIEW_CONFLICT: '取消申請已被處理，請查看最新結果。',
  LEGACY_ORDER_RESTRICTED: '此舊訂單不適用一般取消流程。',
  STOCK_EVIDENCE_REQUIRED: '無法確認庫存扣減證據，不能安全取消。',
  AUDIT_UNAVAILABLE: '必要審計暫時無法保存，未取得受保護的訂單詳細。',
  TRANSACTION_RETRY: '交易已回滾，請確認最新狀態後再操作。',
};

// Each mounted page owns its data. No persistent or cross-role order cache.
export function useOrders(api, auth, context) {
  const items = ref([]), total = ref(0), page = ref(1), limit = ref(25);
  const detail = ref(null), history = ref([]), loading = ref(false), processing = ref(false);
  const error = ref(''), notice = ref(''), requestId = ref(''), fieldError = ref('');
  const action = ref(null), reason = ref(''), reviewNote = ref('');
  const needsRefresh = ref(false);
  let generation = 0, mutation = 0, disposed = false;
  const identity = () => `${auth.identityEpoch}:${auth.isLoggedIn}:${auth.user?.user_id}:${auth.user?.role_id}`;
  const scope = () => `${identity()}:${context.mode}:${context.id ?? ''}`;
  const authorized = computed(() => auth.isLoggedIn && Number.isInteger(auth.user?.user_id)
    && (context.mode === 'admin' ? auth.user.role_id === 1
      : context.mode === 'sales' ? auth.user.role_id === 2 : [2, 3].includes(auth.user.role_id)));
  const basePath = computed(() => context.mode === 'admin' ? '/admin/orders'
    : context.mode === 'sales' ? '/seller/orders' : '/orders');
  const pending = computed(() => detail.value?.pending_cancellation ?? history.value.find(entry => entry.status === 'pending') ?? null);
  const legacySales = computed(() => context.mode === 'sales' && detail.value?.legacy === true);
  const ownsSales = computed(() => context.mode !== 'sales' || detail.value?.seller_id === auth.user?.user_id);
  const canRequest = computed(() => authorized.value && detail.value && !detail.value.legacy && ownsSales.value
    && context.mode !== 'admin' && !pending.value && unshipped.includes(detail.value.status)
    && detail.value.allowed_actions?.includes('request_cancellation'));
  const canReview = computed(() => authorized.value && detail.value && !detail.value.legacy && ownsSales.value && context.mode !== 'admin'
    && pending.value?.status === 'pending' && pending.value.requested_by !== auth.user.user_id
    && (context.mode !== 'buyer' || pending.value.requested_by === detail.value.seller_id)
    && unshipped.includes(detail.value?.status));
  const canShip = computed(() => authorized.value && context.mode === 'sales' && detail.value
    && !detail.value.legacy && detail.value.seller_id === auth.user.user_id
    && detail.value.status === '待出貨' && !pending.value);
  const canSpecial = computed(() => authorized.value && context.mode === 'admin'
    && unshipped.includes(detail.value?.status));
  const canComplete = computed(() => authorized.value && context.mode === 'admin' && detail.value?.status === '已出貨');
  const available = kind => ({ request: canRequest.value, approved: canReview.value, rejected: canReview.value,
    special: canSpecial.value, ship: canShip.value, complete: canComplete.value })[kind] === true;

  function clearView() {
    items.value = []; total.value = 0; detail.value = null; history.value = [];
    action.value = null; reason.value = ''; reviewNote.value = ''; fieldError.value = '';
  }
  function reset() {
    generation++; mutation++; clearView(); loading.value = false; processing.value = false;
    error.value = ''; notice.value = ''; requestId.value = ''; needsRefresh.value = false;
  }
  const stop = watch(scope, reset, { flush: 'sync' });
  const current = (version, key) => !disposed && version === generation && key === scope() && authorized.value;
  function showError(failure, mutation = false) {
    const status = failure.response?.status, code = failure.response?.data?.code;
    error.value = errors[code] || ({ 401: '請重新確認登入狀態後再操作。', 403: '沒有執行此操作的權限。',
      404: '訂單不存在或無法存取。', 422: '請檢查輸入欄位。', 429: '請求過於頻繁，請稍後再試。',
      503: '服務暫時無法確認結果，請稍後重新查詢。' }[status])
      || (mutation ? '目前無法確認操作結果，請先重新查詢，勿重複送出。' : '訂單暫時無法載入，請稍後再試。');
    const trace = failure.response?.data?.request_id;
    requestId.value = typeof trace === 'string' && /^[a-f0-9-]{36}$/i.test(trace) ? trace : '';
    if (status === 422) fieldError.value = action.value === 'rejected'
      ? '拒絕備註需為 1～500 字。' : '請確認原因或備註的長度不超過 500 字。';
  }

  async function load(target = page.value, { keepMessage = false } = {}) {
    if (disposed || !authorized.value) { reset(); return false; }
    const version = ++generation, key = scope(), id = context.id;
    clearView(); loading.value = true;
    if (!keepMessage) { error.value = ''; if (!needsRefresh.value) notice.value = ''; requestId.value = ''; }
    try {
      // An uncertain write must not read back using a cached identity. Keep
      // the recovery gate until both identity and the latest order are read.
      if (needsRefresh.value) {
        const verified = await auth.checkAuth();
        if (!current(version, key)) return false;
        if (!verified) {
          error.value = '目前無法確認登入身分，請稍後重新查詢。';
          return false;
        }
      }
      if (id != null) {
        if (!/^[1-9]\d*$/.test(String(id))) {
          error.value = '訂單不存在或無法存取。'; return false;
        }
        const response = await api.get(`/orders/${id}`, context.mode === 'sales' ? { params: { sales: true } } : {});
        if (!current(version, key)) return false;
        // Legacy sales intentionally have no header total, recipient or general history.
        if (context.mode === 'sales' && response.data.legacy) {
          detail.value = response.data;
        } else {
          const cancellations = await api.get(`/orders/${id}/cancellation-requests`);
          if (!current(version, key)) return false;
          detail.value = response.data; history.value = cancellations.data;
        }
      } else {
        const url = context.mode === 'admin' ? '/orders/all' : context.mode === 'sales'
          ? '/orders/seller' : `/orders/user/${auth.user.user_id}`;
        const { data } = await api.get(url, { params: { page: target, limit: limit.value } });
        if (!current(version, key)) return false;
        items.value = data.items; total.value = data.total; page.value = data.page;
      }
      needsRefresh.value = false;
      auth.orderOutcomeUncertain = false;
      return true;
    } catch (failure) {
      if (current(version, key)) { clearView(); showError(failure); }
      return false;
    } finally { if (current(version, key)) loading.value = false; }
  }

  function begin(kind) {
    if (processing.value || loading.value || needsRefresh.value || !available(kind)) return;
    action.value = kind; reason.value = ''; reviewNote.value = ''; fieldError.value = '';
  }
  function cancelAction() { if (!processing.value) { action.value = null; reason.value = ''; reviewNote.value = ''; fieldError.value = ''; } }
  async function submit() {
    if (disposed || processing.value || loading.value || needsRefresh.value || !available(action.value)) return;
    const kind = action.value, note = reviewNote.value.trim(), why = reason.value.trim();
    if ((['request', 'special'].includes(kind) && (!why || why.length > 500))
      || (kind === 'rejected' && (!note || note.length > 500)) || note.length > 500) {
      fieldError.value = kind === 'rejected' ? '拒絕備註需為 1～500 字。' : '原因需為 1～500 字；備註最多 500 字。'; return;
    }
    const version = generation, key = scope(), id = detail.value.order_id;
    const applicationId = pending.value?.cancellation_id;
    const ticket = ++mutation;
    processing.value = true; fieldError.value = ''; error.value = ''; notice.value = ''; requestId.value = '';
    // Keep a submitted snapshot only in this closure; no automatic mutation replay.
    const config = { noAutoReplay: true };
    try {
      if (kind === 'request') await api.post(`/orders/${id}/cancellation-requests`, { reason: why }, config);
      else if (kind === 'special') await api.post(`/orders/${id}/special-cancel`, { reason: why }, config);
      else if (['approved', 'rejected'].includes(kind)) await api.patch(`/orders/cancellation-requests/${applicationId}`,
        { decision: kind, review_note: note || null }, config);
      else await api.patch(`/orders/${id}/status`, { status: kind === 'ship' ? '已出貨' : '已完成' }, config);
      if (!current(version, key)) return;
      notice.value = kind === 'request' ? '取消申請已送出，等待對方處理；尚未取消或退庫存。' : '操作已確認，正在重新載入最新狀態。';
      const refreshed = await load(page.value, { keepMessage: true });
      if (!refreshed && !disposed && ticket === mutation && key === scope()) notice.value = '操作已確認，但最新資料尚未載入，請重新查詢。';
    } catch (failure) {
      if (!current(version, key)) return;
      showError(failure, true);
      const status = failure.response?.status;
      if (status !== 422) {
        detail.value = null; history.value = []; action.value = null; reason.value = ''; reviewNote.value = '';
        needsRefresh.value = true;
        if (status === 503 || status === 401 || !status) {
          auth.orderOutcomeUncertain = true;
          notice.value = '尚無法確認這次操作是否完成。請重新查證登入身分及目前訂單狀態，核對後再決定後續操作。';
        }
        // Read back uncertain or conflicting outcomes; never resend POST/PATCH.
        if (status === 409 || status === 503 || !status || status === 401) await load(page.value, { keepMessage: true });
      }
    } finally { if (!disposed && ticket === mutation && key === scope()) processing.value = false; }
  }
  function dispose() { disposed = true; stop(); reset(); }
  return { items, total, page, limit, detail, history, loading, processing, error, notice, requestId,
    fieldError, action, reason, reviewNote, needsRefresh, authorized, basePath, legacySales, pending,
    canRequest, canReview, canShip, canSpecial, canComplete, load, begin, cancelAction, submit, reset, dispose };
}
