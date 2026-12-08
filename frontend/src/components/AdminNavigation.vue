<script setup>
import { useAuthStore } from '@/stores/auth';
import { useRouter } from 'vue-router';
const auth = useAuthStore();
const router = useRouter();
async function logout() {
  try { await auth.logout(); await router.push('/admin/login'); }
  catch { alert('登出未完成，請稍後重試。'); }
}
</script>
<template>
  <nav aria-label="管理導覽">
    <router-link to="/admin">Coffee Hub 管理後台</router-link>
    <template v-if="auth.user?.role_id === 1">
      <router-link to="/admin/users">會員管理</router-link>
      <router-link to="/admin/seller-applications">Seller 審核</router-link>
      <router-link to="/admin/products">商品管理</router-link>
      <router-link to="/admin/orders">訂單管理</router-link>
      <router-link to="/admin/audit-logs">Audit Log</router-link>
      <button @click="logout">登出</button>
    </template>
    <router-link v-else to="/admin/login">管理員登入</router-link>
  </nav>
</template>
<style scoped>
nav { display: flex; gap: 1.5rem; padding: 1rem; background: #eee; }
</style>
