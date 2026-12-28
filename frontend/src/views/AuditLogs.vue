<script setup>
import { onMounted, onBeforeUnmount, watch } from 'vue';
import api from '../api';
import { useAuthStore } from '../stores/auth';
import { useAuditLogs } from '../composables/useAuditLogs.js';
const auth = useAuthStore(), view = useAuditLogs(api, auth);
const { filters, items, total, page, limit, loading, error, authorized } = view;
const load = reset => view.load(reset ? 1 : page.value);
watch(() => `${auth.identityEpoch}:${auth.isLoggedIn}:${auth.user?.user_id}:${auth.user?.role_id}`, () => void view.load(1), { immediate: true, flush: 'sync' });
onMounted(() => { window.addEventListener('pagehide', view.hide); window.addEventListener('pageshow', view.restore); });
onBeforeUnmount(() => { window.removeEventListener('pagehide', view.hide); window.removeEventListener('pageshow', view.restore); view.dispose(); });
</script>

<template>
  <main>
    <h1>審計紀錄</h1>
    <p>僅限 Admin 查閱；每次查詢也會留下查閱紀錄。日期條件以台灣時間輸入。</p>
    <form v-if="authorized" @submit.prevent="load(true)">
      <label v-for="(label, key) in {category:'類別', action:'操作', user_id:'操作者 ID', target_type:'對象類型', target_id:'對象 ID', status:'結果', request_id:'追蹤 ID'}" :key="key">
        {{ label }} <input v-model="filters[key]" :type="key === 'user_id' ? 'number' : 'text'" :min="key === 'user_id' ? 1 : undefined" :maxlength="['category','target_type'].includes(key) ? 50 : key === 'status' ? 20 : 100" />
      </label>
      <label>起始時間 <input v-model="filters.since" type="datetime-local" /></label>
      <label>結束時間 <input v-model="filters.until" type="datetime-local" /></label>
      <button :disabled="loading">查詢</button>
      <button type="button" :disabled="loading" @click="view.clearFilters()">清除篩選</button>
    </form>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="loading">載入中…</p>
    <p v-else-if="authorized && !items.length">沒有符合條件的紀錄。</p>
    <p v-if="!authorized">沒有查閱權限。</p>
    <div v-if="authorized" class="table-wrap">
      <table>
        <thead><tr><th>ID／時間（UTC）</th><th>操作者</th><th>事件／結果</th><th>對象</th><th>必要資訊</th><th>追蹤／保存</th></tr></thead>
        <tbody><tr v-for="row in items" :key="row.id">
          <td>{{ row.id }}<br />{{ row.created_at }}</td><td>{{ row.user_id ?? '未識別' }}</td>
          <td>{{ row.category }}／{{ row.action }}<br />{{ row.status }}</td>
          <td>{{ row.target_type }}／{{ row.target_id }}</td>
          <td><pre>{{ JSON.stringify({ before: row.before_data, after: row.after_data, reason: row.reason }, null, 2) }}</pre></td>
          <td>{{ row.request_id }}<br />{{ row.retention_class }}<br />{{ row.expires_at || '尚未分類，禁止自動清理' }}<br />{{ row.is_held ? '保全中' : '未保全' }}</td>
        </tr></tbody>
      </table>
    </div>
    <button v-if="authorized" :disabled="loading || page <= 1" @click="view.load(page - 1)">上一頁</button>
    <span v-if="authorized"> 第 {{ page }} 頁，共 {{ total }} 筆 </span>
    <button v-if="authorized" :disabled="loading || page * limit >= total" @click="view.load(page + 1)">下一頁</button>
  </main>
</template>

<style scoped>
main { padding: 1.5rem; }
form { display: flex; flex-wrap: wrap; gap: .75rem; }
label { display: flex; flex-direction: column; }
.table-wrap { overflow-x: auto; margin: 1rem 0; }
td, th { padding: .5rem; border-bottom: 1px solid #ccc; text-align: left; }
pre { white-space: pre-wrap; max-width: 24rem; }
</style>
