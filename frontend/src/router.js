// src/router.js
import { createRouter, createWebHashHistory } from 'vue-router'
import Home from './views/Home.vue'
import Login from './views/Login.vue'
import Dashboard from './views/Dashboard.vue'
import Users from './views/Users.vue'
import Register from './views/Register.vue'
import Orders from './views/Orders.vue'
import Products from './views/Products.vue'
import ProductDetail from './views/ProductDetail.vue'
import Cart from './views/Cart.vue'
import { useAuthStore } from './stores/auth'
import AdminHome from './views/AdminHome.vue'
import AuditLogs from './views/AuditLogs.vue'

const routes = [
  { path: '/', redirect: () => '/home'  },      // 預設導向Home首頁
  { path: '/home', component: Home },    // 新增 Home 頁
  { path: '/login', component: Login },
  { path: '/admin/login', component: Login, props: { admin: true } },
  { path: '/admin', component: AdminHome, meta: { roles: [1] } },
  { path: '/admin/audit-logs', component: AuditLogs, meta: { roles: [1] } },
  { path: '/admin/users', component: Users, meta: { roles: [1] } },
  { path: '/admin/seller-applications', component: Users, props: { applicationsOnly: true }, meta: { roles: [1] } },
  { path: '/admin/products', component: Products, meta: { roles: [1] } },
  { path: '/admin/orders', component: Orders, props: { mode: 'admin' }, meta: { roles: [1] } },
  { path: '/admin/orders/:id', component: Orders, props: { mode: 'admin' }, meta: { roles: [1] } },
  { path: '/seller/orders', component: Orders, props: { mode: 'sales' }, meta: { roles: [2] } },
  { path: '/seller/orders/:id', component: Orders, props: { mode: 'sales' }, meta: { roles: [2] } },
  { path: '/dashboard', component: Dashboard }, // 登入後的主頁
  { path: '/register', component: Register },   // 註冊頁
  { path: '/product/:id', name: 'ProductDetail',
    component: ProductDetail, props: true
  }, // 讓網址的 id 可以直接當作 props 傳進組件
  { path: '/users', component: Users },  // 使用者查詢
  { path: '/profile', component: Users, props: { profile: true }, meta: { roles: [2, 3] } },
  { path: '/orders', component: Orders, meta: { roles: [2, 3] } },
  { path: '/orders/:id', component: Orders, meta: { roles: [2, 3] } },
  { path: '/products', component: Products },  // 訂單查詢
  { path: '/cart', component: Cart },
  { path: '/audit-logs', redirect: '/admin/audit-logs' },
]

const router = createRouter({
  history: createWebHashHistory(),
  routes,
})


// router 守衛
router.beforeEach(async to => {
  const publicPage = ['/home', '/login', '/admin/login', '/register'].includes(to.path) || to.path.startsWith('/product/');
  if (publicPage) return true;
  const auth = useAuthStore();
  if (!await auth.checkAuth()) return to.path.startsWith('/admin') ? '/admin/login' : '/login';
  const role = auth.user.role_id;
  if (role === 1 && to.path === '/orders') return '/admin/orders';
  const allowed = to.meta.roles || ({ '/products': [1, 2], '/cart': [2, 3], '/orders': [1, 2, 3] }[to.path]);
  if (allowed && !allowed.includes(role)) return role === 1 ? '/admin' : '/home';
  if (role === 1 && to.path === '/dashboard') return '/admin';
  if (role === 1 && ['/users', '/products', '/orders'].includes(to.path)) return `/admin${to.path}`;
  if (role !== 1 && to.path === '/users') return '/profile';
  return true;
});

export default router
