<script setup>
import { computed, reactive, watch, onMounted, onBeforeUnmount } from 'vue';
import { useRoute } from 'vue-router';
import { useAuthStore } from '@/stores/auth';
import api from '@/api';
import { useOrders } from '@/composables/useOrders.js';

const props = defineProps({ mode: { type: String, default: 'buyer' } });
const route = useRoute(), auth = useAuthStore();
const context = reactive({ mode: props.mode, id: route.params.id ?? null });
const orders = useOrders(api, auth, context);
const { items, total, page, limit, detail, history, loading, processing, error, notice, requestId,
  fieldError, action, reason, reviewNote, needsRefresh, basePath, legacySales, pending,
  canRequest, canReview, canShip, canSpecial, canComplete } = orders;
const title = computed(() => ({ buyer: '我的訂單', sales: '銷售訂單', admin: '訂單管理' }[props.mode]));
const cancellationStatus = status => ({ pending: '等待對方處理', approved: '已同意', rejected: '已拒絕', closed_by_admin: '已由 Admin 特殊取消結束' }[status] || '未提供');
const recipientLabel = computed(() => ({ provided: '已提供', missing: '未提供', expired: '已逾期，待清理', cleared: '已清理' }[detail.value?.recipient_state] || '未提供'));
const confirmation = computed(() => ({ request: '確認提出取消申請？申請不代表訂單立即取消，也不會立即退庫存。',
  approved: '確認同意取消整張訂單，並由後端驗證後退還庫存？', rejected: '確認拒絕此取消申請？訂單及庫存維持不變。',
  special: '將取消整張訂單並依後端確認結果退回庫存。請勿填入不必要的個資。',
  ship: '確認將本人整張訂單標示為模擬已出貨？這不會建立真實物流。',
  complete: '確認將訂單標示為模擬已完成？這不代表真實物流送達。' }[action.value]));
const money = value => value == null ? '未提供' : String(value);
const date = value => value ? new Date(value).toLocaleString('zh-TW', { timeZone: 'Asia/Taipei' }) : '未提供';

watch([() => props.mode, () => route.params.id, () => auth.identityEpoch, () => auth.isLoggedIn,
  () => auth.user?.user_id, () => auth.user?.role_id], () => {
  context.mode = props.mode; context.id = route.params.id ?? null;
  void orders.load(1);
}, { immediate: true, flush: 'sync' });
// Hide personal data before BFCache capture and revalidate on return. The
// application's existing Session sync remains responsible for authentication.
let lifecycle = 0;
const hide = () => { lifecycle++; orders.reset(); };
const restore = async event => {
  if (!event.persisted) return;
  const epoch = auth.identityEpoch, visit = ++lifecycle;
  if (await auth.checkAuth() && visit === lifecycle && epoch === auth.identityEpoch) await orders.load();
};
onMounted(() => { window.addEventListener('pagehide', hide); window.addEventListener('pageshow', restore); });
onBeforeUnmount(() => {
  lifecycle++;
  window.removeEventListener('pagehide', hide); window.removeEventListener('pageshow', restore); orders.dispose();
});
</script>
<template>
  <div class="order-page member-page">
    <h1 class="title">{{ title }}</h1>
    <p>僅供模擬交易，不代表真實付款、配送或送達。</p>
    <nav class="order-navigation" aria-label="訂單模式">
      <router-link v-if="[2,3].includes(auth.user?.role_id)" to="/orders">我的訂單</router-link>
      <router-link v-if="auth.user?.role_id === 2" to="/seller/orders">銷售訂單</router-link>
      <router-link v-if="context.id" :to="basePath">返回訂單列表</router-link>
    </nav>
    <button :disabled="loading || processing" @click="orders.load()">重新查詢</button>
    <p v-if="error" role="alert">{{ error }} <small v-if="requestId">追蹤碼：{{ requestId }}</small></p>
    <p v-if="notice" role="status">{{ notice }}</p>
    <p v-if="loading" role="status">載入中…</p>

    <template v-if="!context.id">
      <div class="table-card">
        <table>
          <thead><tr><th>訂單編號</th><th>建立時間</th><th>狀態</th><th v-if="mode !== 'buyer'">歷史買家帳號</th><th>成交金額（TWD）</th><th>操作</th></tr></thead>
          <tbody>
            <tr v-for="entry in items" :key="entry.order_id">
              <td>#{{ entry.order_id }}</td><td>{{ date(entry.created_at) }}</td><td>{{ entry.status }}</td>
              <td v-if="mode !== 'buyer'">{{ entry.buyer_username ?? '未提供' }}</td>
              <td>{{ mode === 'sales' && entry.legacy ? '本人商品：' : '' }}{{ money(mode === 'sales' && entry.legacy ? entry.seller_total : entry.total) }}</td>
              <td><router-link :to="`${basePath}/${entry.order_id}`">查看詳細與操作</router-link></td>
            </tr>
            <tr v-if="!loading && !error && !items.length"><td colspan="6">目前沒有訂單資料</td></tr>
          </tbody>
        </table>
      </div>
      <div class="order-pagination">
        <button :disabled="loading || page <= 1" @click="orders.load(page - 1)">上一頁</button>
        <span>第 {{ page }} 頁，共 {{ total }} 筆</span>
        <button :disabled="loading || page * limit >= total" @click="orders.load(page + 1)">下一頁</button>
        <label>每頁 <select v-model.number="limit" :disabled="loading" @change="orders.load(1)"><option :value="10">10</option><option :value="25">25</option><option :value="50">50</option></select> 筆</label>
      </div>
    </template>

    <section v-else-if="detail" class="table-card">
      <h2>訂單 #{{ detail.order_id }} · {{ detail.status }}</h2>
      <p>建立時間：{{ date(detail.created_at) }}</p>
      <p v-if="!legacySales">歷史買家帳號：{{ detail.buyer_username ?? '未提供' }}</p>
      <p v-if="legacySales">舊混合訂單：僅提供本人可信明細及本人商品金額，不開放一般取消。</p>
      <div class="order-table-scroll">
        <table class="inner-table"><thead><tr><th>成交商品</th><th>單價</th><th>數量</th><th>小計</th><th>出貨</th></tr></thead>
          <tbody><tr v-for="line in detail.items" :key="line.order_item_id">
            <td>{{ line.product_name ?? '未提供' }}</td><td>{{ money(line.price) }}</td><td>{{ line.quantity }}</td><td>{{ money(line.subtotal) }}</td><td>{{ line.shipped_at ? '已出貨' : '未出貨' }}</td>
          </tr></tbody>
        </table>
      </div>
      <p class="detail-summary">{{ legacySales ? '本人商品金額' : '成交總額' }}（TWD）：{{ money(legacySales ? detail.seller_total : detail.total) }}</p>
      <section v-if="!legacySales" class="recipient">
        <h3>收件資料：{{ recipientLabel }}</h3>
        <p v-if="detail.recipient_masked">電話及地址已遮罩；這不表示資料庫已清除。</p>
        <dl v-if="detail.recipient_state === 'provided' && detail.recipient">
          <dt>姓名</dt><dd>{{ detail.recipient.name ?? '未提供' }}</dd>
          <dt>電話</dt><dd>{{ detail.recipient_masked ? '***' : (detail.recipient.phone ?? '未提供') }}</dd>
          <dt>地址</dt><dd>{{ detail.recipient_masked ? '***' : (detail.recipient.address ?? '未提供') }}</dd>
        </dl>
      </section>
      <section v-if="!legacySales">
        <h3>取消申請歷史</h3>
        <p v-if="pending">等待對方處理；申請尚未使訂單取消，待審期間不能出貨。</p>
        <p v-if="!history.length">尚無取消申請</p>
        <article v-for="entry in history" :key="entry.cancellation_id" class="cancellation-entry">
          <p>#{{ entry.cancellation_id }} · {{ cancellationStatus(entry.status) }}</p>
          <p>申請人 ID：{{ entry.requested_by }} · {{ date(entry.created_at) }}</p><p>原始原因：{{ entry.reason }}</p>
          <p v-if="entry.reviewed_by != null">審核者 ID：{{ entry.reviewed_by }} · {{ date(entry.reviewed_at) }}</p>
          <p v-if="entry.review_note">審核備註：{{ entry.review_note }}</p>
          <p v-if="entry.closed_by != null">Admin 結束者 ID：{{ entry.closed_by }} · {{ date(entry.closed_at) }} · {{ entry.closure_reason }}</p>
        </article>
      </section>
      <div class="order-actions" v-if="!processing && !needsRefresh">
        <button v-if="canRequest" @click="orders.begin('request')">申請取消</button>
        <template v-if="canReview"><button @click="orders.begin('approved')">同意取消</button><button @click="orders.begin('rejected')">拒絕取消</button></template>
        <button v-if="canShip" @click="orders.begin('ship')">模擬出貨</button>
        <button v-if="canSpecial" @click="orders.begin('special')">Admin 特殊取消</button>
        <button v-if="canComplete" @click="orders.begin('complete')">標記模擬已完成</button>
      </div>
      <form v-if="action" @submit.prevent="orders.submit" class="order-confirmation">
        <p>{{ confirmation }}</p>
        <label v-if="['request','special'].includes(action)">原因（1～500 字）<textarea v-model="reason" maxlength="500" required :disabled="processing" /></label>
        <label v-if="['approved','rejected'].includes(action)">審核備註（{{ action === 'rejected' ? '必填 1～500 字' : '選填，最多 500 字' }}）<textarea v-model="reviewNote" maxlength="500" :required="action === 'rejected'" :disabled="processing" /></label>
        <p v-if="fieldError" role="alert">{{ fieldError }}</p>
        <button type="submit" :disabled="processing || loading">{{ processing ? '處理中…' : '確認送出' }}</button>
        <button type="button" :disabled="processing" @click="orders.cancelAction">返回</button>
      </form>
    </section>
  </div>
</template>
<style scoped>
.order-navigation, .order-pagination, .order-actions { display: flex; flex-wrap: wrap; gap: 12px; margin: 16px 0; align-items: center; }
.order-confirmation { background: #fff5df; padding: 16px; border-radius: 8px; margin-top: 16px; }
.order-confirmation label { display: block; }
.order-confirmation textarea { display: block; box-sizing: border-box; width: 100%; min-height: 90px; margin: 8px 0; }
.cancellation-entry { border-top: 1px solid #ddd; padding: 8px 0; overflow-wrap: anywhere; }
.recipient dd { margin: 0 0 8px; overflow-wrap: anywhere; }
.order-table-scroll { overflow-x: auto; }
button { cursor: pointer; padding: 8px 12px; margin: 4px; }
button:disabled { cursor: default; opacity: .6; }
@media (max-width: 600px) { .member-page { padding: 16px 8px; } .table-card { padding: 10px; } th, td { padding: 8px; } }
/* 繼承會員管理頁面的基礎樣式 */
.member-page {
  font-family: -apple-system, BlinkMacSystemFont, "Helvetica Neue",
    "Noto Sans TC", sans-serif;
  padding: 30px 20px;
  max-width: 1000px; /* 稍微拉寬 */
  margin: auto;
}
.title {
  font-size: 2rem;
  font-weight: 700;
  margin-bottom: 20px;
}
.controls {
  display: flex;
  justify-content: space-between;
  margin-bottom: 20px;
}
.controls .search-input {
  flex: 1;
  padding: 10px 14px;
  border-radius: 12px;
  border: 1px solid #ccc;
  margin-right: 10px;
}
.table-card {
  background: #fff;
  border-radius: 16px;
  padding: 20px;
  box-shadow: 0 8px 25px rgba(0, 0, 0, 0.08);
  overflow-x: auto;
}
table {
  width: 100%;
  border-collapse: collapse;
}
th, td {
  text-align: left;
  padding: 12px;
  font-weight: 500;
}
th {
  background: #f5f5f5;
}
tr:nth-child(even) {
  background: #fafafa;
}

/* --- 訂單專用樣式 --- */

/* 狀態下拉選單 */
.status-select {
  padding: 4px 8px;
  border-radius: 6px;
  border: 1px solid #ccc;
  background-color: #f9f9f9;
  cursor: pointer;
}

/* 查看明細按鈕 */
.detail-btn {
  background: #3498db;
  color: #fff;
  border: none;
  padding: 6px 14px;
  border-radius: 8px;
  margin-right: 6px;
  cursor: pointer;
  transition: background 0.2s;
}
.detail-btn:hover {
  background: #2980b9;
}

/* 刪除按鈕 (繼承您之前的樣式) */
.delete-btn {
  background: #e74c3c;
  color: #fff;
  border: none;
  padding: 6px 14px;
  border-radius: 8px;
  cursor: pointer;
}
.delete-btn:hover {
  background: #c0392b;
}

/* 訂單明細行 */
.order-details-row {
  background-color: #e8f5e9 !important; /* 明細行使用不同的背景色 */
}
.detail-container {
  padding: 10px 20px;
}
.inner-table {
  width: 100%;
  margin-bottom: 15px;
  border: 1px solid #ddd;
  border-radius: 8px;
  overflow: hidden;
}
.inner-table th {
  background: #dce7dc;
  font-weight: 600;
  padding: 8px 12px;
}
.inner-table td {
  padding: 8px 12px;
  background-color: #fff;
}
.inner-table tr:nth-child(even) td {
  background-color: #f7fdf7;
}
.detail-summary {
  font-weight: 600;
  text-align: right;
  padding: 5px 0;
  border-top: 1px dashed #ccc;
}
</style>
