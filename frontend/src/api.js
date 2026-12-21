// src/api.js
import axios from 'axios'
import { installAuthRefresh } from './authRefresh.js'
import { useAuthStore } from './stores/auth.js'
const apiBaseURL = import.meta.env.VITE_API_BASE_URL || '';

// 建立 axios instance
const api = axios.create({
  baseURL: apiBaseURL, // 你的 FastAPI 後端
  headers: {
    "Content-Type": "application/json",
  },
  withCredentials: true, // 讓瀏覽器自動帶 Cookie
})

// CSRF token is fetched from the API response; its HttpOnly cookie stays browser-managed.
let csrfPending;
async function csrfToken() {
  if (!csrfPending) {
    csrfPending = axios.get(`${apiBaseURL}/auth/csrf`, { withCredentials: true })
      .then(res => res.data.csrf_token).finally(() => { csrfPending = null; });
  }
  return csrfPending;
}
api.interceptors.request.use(async config => {
  if (!['get', 'head', 'options'].includes((config.method || 'get').toLowerCase())) {
    config.headers['X-CSRF-Token'] = await csrfToken();
  }
  return config;
});

api.interceptors.response.use(response => response, error => {
  if (error.response?.status === 429) {
    alert(error.response.data?.detail || '請求過於頻繁，請稍後再試。');
  }
  return Promise.reject(error);
});

installAuthRefresh(api, async () => {
  await axios.post(`${apiBaseURL}/auth/refresh-token`, {}, {
    withCredentials: true, headers: { 'X-CSRF-Token': await csrfToken() }
  });
}, async failure => {
  const definitive = [401, 403].includes(failure?.response?.status);
  useAuthStore().clearSession({
    notify: definitive, preserveCheckoutKey: !definitive
  });
  const path = window.location.hash.slice(1).split('?')[0] || '/';
  const publicPage = ['/', '/home', '/login', '/admin/login', '/register'].includes(path) || path.startsWith('/product/');
  if (!publicPage) window.location.hash = path.startsWith('/admin') ? '#/admin/login' : '#/login';
}, () => useAuthStore().identityEpoch);

/**
 * --- 購物車 API 函式模組 ---
 */

// 取得購物車清單
export const getCart = () => api.get('/cart');

// 加入商品至購物車
export const addToCart = (productId, quantity = 1) => api.post('/cart', {
  product_id: productId,
  quantity: quantity
});

// 修改購物車商品數量
export const updateCartItem = (cartItemId, quantity) => api.patch(`/cart/${cartItemId}`, {
  quantity: quantity
});

// 刪除購物車品項
export const deleteCartItem = (cartItemId) => api.delete(`/cart/${cartItemId}`);

export default api
