import { defineStore } from 'pinia';
import api from '@/api';
import { useCartStore } from './cart';
import { notifySessionChanged } from '../sessionSync';

export const useAuthStore = defineStore('auth', {
  state: () => ({
    // 全域登入狀態，Navbar 會監聽這個值
    isLoggedIn: false,
    // 儲存使用者資訊（如姓名、Email），方便在頁面上顯示
    user: null,
    // 標記是否已經執行過初始化的身份檢查，防止畫面閃爍
    isInitialized: false,
    sessionRevision: 0,
    identityEpoch: 0
  }),

  actions: {
    // 1. 設定登入狀態：給 Login.vue 登入成功後呼叫
    setLoginStatus(status, userData = null, { notify = true } = {}) {
      this.sessionRevision++;
      if (this.user?.user_id !== userData?.user_id || this.user?.role_id !== userData?.role_id) {
        this.identityEpoch++;
        useCartStore().$reset();
      }
      this.isLoggedIn = status;
      this.user = userData;
      if (notify) notifySessionChanged();
    },

    // 2. 初始化檢查：給 Navbar.vue 在 onMounted 時呼叫
    // 確保重新整理頁面後，能自動根據 Cookie/Token 恢復登入狀態
    clearSession({ notify = true } = {}) {
      const hadIdentity = this.isLoggedIn || this.user !== null;
      this.sessionRevision++;
      useCartStore().$reset();
      this.identityEpoch++;
      this.isLoggedIn = false;
      this.user = null;
      if (notify && hadIdentity) notifySessionChanged();
    },

    async checkAuth() {
      const revision = this.sessionRevision;
      try {
        const res = await api.get('/auth/me');
        if (revision !== this.sessionRevision) return this.isLoggedIn;
        if (res.data) {
          this.setLoginStatus(true, res.data, { notify: false });
          return true;
        }
      } catch (err) {
        if (revision !== this.sessionRevision) return this.isLoggedIn;
        this.clearSession({ notify: false });
        return false;
      } finally {
        this.isInitialized = true;
      }
    },

    // 3. 登出邏輯：集中管理登出
    async logout() {
      try {
        await api.post('/auth/logout');
      } catch (err) {
        throw new Error('登出未完成，請稍後重試。');
      }
      this.clearSession();
    }
  }
});
