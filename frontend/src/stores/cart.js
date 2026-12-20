import { defineStore } from 'pinia';
import api, { getCart, updateCartItem, deleteCartItem } from '@/api';
import { useAuthStore } from './auth';
import { cartAmount, cartEligible } from '../utils/cart.js';

const identity = () => {
  const auth = useAuthStore();
  return auth.isLoggedIn && [2, 3].includes(auth.user?.role_id)
    ? `${auth.user.user_id}:${auth.user.role_id}:${auth.identityEpoch}` : '';
};
const failureMessage = err => {
  const detail = err.response?.data?.detail;
  return typeof detail === 'string' ? detail : (Array.isArray(detail) ? detail[0]?.msg : null)
    || '操作未能確認成功，請重新載入購物車後再試。';
};

export const useCartStore = defineStore('cart', {
  state: () => ({ items: [], loading: false, busy: false, error: null, generation: 0,
    readSequence: 0, serverTotal: 0, selectedIds: [], selectedSeller: null }),
  getters: {
    totalItems: state => state.items.reduce((sum, item) => sum + item.quantity, 0),
    totalAmount: state => cartAmount(state.items),
    selectedItems: state => state.items.filter(item => state.selectedIds.includes(item.cart_item_id)),
    selectedAmount() { return cartAmount(this.selectedItems); },
    groups: state => {
      const groups = new Map();
      for (const item of state.items) {
        const owner = item.product?.owner_id;
        const sellerId = Number.isSafeInteger(owner) && owner > 0 ? owner : null;
        if (!groups.has(sellerId)) groups.set(sellerId, { sellerId, items: [] });
        groups.get(sellerId).items.push(item);
      }
      return [...groups.values()];
    }
  },
  actions: {
    eligible(item) { return cartEligible(item, useAuthStore().user?.user_id); },
    _current(generation, owner) { return generation === this.generation && owner !== '' && identity() === owner; },
    _pruneSelection() {
      const allowed = this.items.filter(item => this.selectedIds.includes(item.cart_item_id) && this.eligible(item));
      this.selectedSeller = allowed.length ? allowed[0].product.owner_id : null;
      this.selectedIds = allowed.filter(item => item.product.owner_id === this.selectedSeller).map(item => item.cart_item_id);
    },
    clearSelection() { this.selectedIds = []; this.selectedSeller = null; },
    toggleItem(id) {
      const item = this.items.find(row => row.cart_item_id === id);
      if (this.busy || !this.eligible(item)) return;
      if (this.selectedIds.includes(id)) this.selectedIds = this.selectedIds.filter(value => value !== id);
      else {
        if (this.selectedSeller !== item.product.owner_id) this.clearSelection();
        this.selectedSeller = item.product.owner_id;
        this.selectedIds.push(id);
      }
      this._pruneSelection();
    },
    selectSeller(sellerId) {
      if (this.busy) return;
      this.selectedIds = this.items.filter(item => item.product?.owner_id === sellerId && this.eligible(item))
        .map(item => item.cart_item_id);
      this.selectedSeller = this.selectedIds.length ? sellerId : null;
    },
    async fetchCart(force = false) {
      if (!identity()) { this.$reset(); return false; }
      if (this.busy) return false;
      if (!force && this.items.length) return true;
      const generation = this.generation, owner = identity(), read = ++this.readSequence;
      this.loading = true; this.error = null;
      try {
        const { data } = await getCart();
        if (!this._current(generation, owner) || read !== this.readSequence) return false;
        this.items = data.items;
        this.serverTotal = data.total;
        this._pruneSelection();
        return true;
      } catch (err) {
        if (!this._current(generation, owner) || read !== this.readSequence) return false;
        if ([401,403].includes(err.response?.status)) this.$reset();
        else this.error = failureMessage(err);
        return false;
      } finally {
        if (this._current(generation, owner) && read === this.readSequence) this.loading = false;
      }
    },
    async _mutate(send, apply, refresh = false) {
      if (!identity() || this.busy) return { success: false, stale: !identity(), message: '購物車處理中，請稍候。' };
      const generation = this.generation, owner = identity();
      this.busy = true; this.loading = false; this.error = null; this.readSequence++;
      try {
        const response = await send();
        if (!this._current(generation, owner)) return { success: false, stale: true };
        apply(response?.data);
        this.serverTotal = this.items.length;
        if (refresh) {
          // A product-detail POST may be the first cart operation after login.
          // Its single-item response is not a complete cart snapshot.
          try {
            const { data } = await getCart();
            if (!this._current(generation, owner)) return { success: false, stale: true };
            this.items = data.items;
            this.serverTotal = data.total;
          } catch (err) {
            if (!this._current(generation, owner)) return { success: false, stale: true };
            if ([401,403].includes(err.response?.status)) {
              this.$reset();
              return { success: false, stale: true };
            }
            this.error = '商品已加入，但完整購物車尚未重新載入，請稍後重新整理。';
          }
        }
        this._pruneSelection();
        return { success: true };
      } catch (err) {
        if (!this._current(generation, owner)) return { success: false, stale: true };
        const message = failureMessage(err);
        if (err.response?.status === 401 || err.response?.data?.code === 'ROLE_FORBIDDEN') this.$reset();
        else this.error = message;
        return { success: false, message };
      } finally { if (this._current(generation, owner)) this.busy = false; }
    },
    async addToCart(productId, quantity = 1) {
      return this._mutate(() => api.post('/cart', { product_id: productId, quantity }), item => {
        const index = this.items.findIndex(row => row.cart_item_id === item.cart_item_id);
        if (index < 0) this.items.push(item); else this.items[index] = item;
      }, true);
    },
    async updateQuantity(id, quantity) {
      if (!Number.isSafeInteger(quantity) || quantity < 1 || quantity > 2147483647) return { success: false };
      return this._mutate(() => updateCartItem(id, quantity), item => {
        const index = this.items.findIndex(row => row.cart_item_id === id);
        if (index >= 0) this.items[index] = item;
      });
    },
    async removeItem(id) {
      return this._mutate(() => deleteCartItem(id), () => {
        this.items = this.items.filter(row => row.cart_item_id !== id);
      });
    },
    $reset() {
      this.generation++; this.readSequence++;
      this.items = []; this.serverTotal = 0; this.loading = this.busy = false; this.error = null;
      this.clearSelection();
    }
  }
});
