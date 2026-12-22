<script setup>
import Navbar from '@/components/Navbar.vue';
import AdminNavigation from '@/components/AdminNavigation.vue';
import { useRoute } from 'vue-router';
import { useAuthStore } from '@/stores/auth';
import { onMounted, onBeforeUnmount } from 'vue';
import { useRouter } from 'vue-router';
import { installSessionSync } from './sessionSync';
const route = useRoute();
const auth = useAuthStore();
const router = useRouter();
let stopSessionSync;
onMounted(() => { stopSessionSync = installSessionSync(auth, router); });
onBeforeUnmount(() => { stopSessionSync?.(); });
</script>

<template>
  <div id="app-wrapper">
    <AdminNavigation v-if="route.path.startsWith('/admin')" />
    <Navbar v-else />

    <main class="main-content">
      <p v-if="auth.orderOutcomeUncertain" role="status">尚無法確認上一次訂單操作是否完成。請重新確認登入身分並查詢訂單與取消歷史，不要直接重複送出操作。</p>
      <router-view :key="`${route.fullPath}:${auth.user?.user_id}:${auth.user?.role_id}`" />
    </main>

    <footer class="footer">
      <p>© 2026 咖啡工坊 - 精選優質咖啡豆</p>
    </footer>
  </div>
</template>

<style>
/* 注意：App.vue 的樣式通常不加 scoped，以便影響全域 */

/* 1. 移除瀏覽器預設的邊距，解決 Navbar 貼不齊的問題 */
body {
  margin: 0;
  padding: 0;
  background-color: #f5f5f5; /* 稍微給一點底色，讓白色卡片更顯眼 */
  font-family: 'PingFang TC', 'Microsoft JhengHei', sans-serif;
}

#app-wrapper {
  display: flex;
  flex-direction: column;
  min-height: 100vh; /* 確保內容不足時，footer 也能在底部 */
}

.main-content {
  flex: 1; /* 自動撐開空間 */
  width: 100%;
  max-width: 1200px;
  margin: 0 auto; /* 內容置中 */
  padding: 20px;
  box-sizing: border-box;
}

.footer {
  text-align: center;
  padding: 2rem;
  color: #888;
  font-size: 0.9rem;
  background: #eee;
  margin-top: 40px;
}

#app {
  text-align: left;
}
</style>
