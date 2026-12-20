<script setup>
import { onMounted, onBeforeUnmount, ref } from 'vue';
import { useCartStore } from '@/stores/cart';
import { useAuthStore } from '@/stores/auth';
import { productImageSource } from '@/utils/productImage';
import { cartAmount } from '@/utils/cart';
const cartStore = useCartStore();
const auth = useAuthStore();
const failedImages = ref(new Set());
const cartImage = item => item.product?.is_active ? productImageSource(item.product) : '';
const canAdjust = item => item.product?.is_active && item.product.owner_id !== auth.user?.user_id;
const updateQty = (item, change) => {
  if (!canAdjust(item)) return;
  const quantity = change < 0 ? Math.min(item.quantity + change, item.product.stock) : item.quantity + change;
  if (quantity >= 1 && quantity <= (item.product?.stock ?? 0)) cartStore.updateQuantity(item.cart_item_id, quantity);
};
const handleRemove = id => {
  if (!cartStore.busy && confirm('確定移除此購物車品項？')) cartStore.removeItem(id);
};
onMounted(() => cartStore.fetchCart(true));
onBeforeUnmount(() => cartStore.clearSelection());
</script>

<template>
  <div class="cart-page">
    <header class="cart-header">
      <h1>您的購物車</h1>
      <p>{{ cartStore.serverTotal }} 筆品項，共 {{ cartStore.totalItems }} 件商品</p>
    </header>
    <p v-if="cartStore.error" role="alert">{{ cartStore.error }}</p>
    <button :disabled="cartStore.loading || cartStore.busy" @click="cartStore.fetchCart(true)">重新載入</button>
    <p v-if="cartStore.loading" role="status">購物車載入中…</p>
    <main v-if="cartStore.items.length" class="cart-container">
      <section class="cart-items">
        <section v-for="group in cartStore.groups" :key="group.sellerId ?? 'unknown'">
          <h2>{{ group.sellerId == null ? '無法辨識賣家' : `Seller #${group.sellerId}` }}</h2>
          <button :disabled="cartStore.busy || !group.items.some(item => cartStore.eligible(item))"
            @click="cartStore.selectSeller(group.sellerId)">選取此賣家的有效品項</button>
          <div v-for="item in group.items" :key="item.cart_item_id" class="cart-item">
            <input type="checkbox" :checked="cartStore.selectedIds.includes(item.cart_item_id)"
              :disabled="cartStore.busy || !cartStore.eligible(item)" @change="cartStore.toggleItem(item.cart_item_id)"
              aria-label="選取品項">
            <div class="item-image">
              <img v-if="cartImage(item) && !failedImages.has(cartImage(item))" :src="cartImage(item)"
                :alt="item.product?.name" @error="failedImages.add(cartImage(item))">
              <div v-else class="image-placeholder">暫無圖片</div>
            </div>
            <div class="item-details">
              <h3>{{ item.product?.name }}</h3>
              <p v-if="!item.product?.is_active">商品已下架，可保留或移除。</p>
              <p v-else-if="!cartStore.eligible(item)">本人商品、庫存不足或資料失效，目前不可選取。</p>
              <p>NT$ {{ item.product?.price }}</p>
            </div>
            <div class="item-actions">
              <div class="quantity-controller">
                <button :disabled="cartStore.busy || !canAdjust(item) || item.quantity <= 1 || item.product.stock < 1" @click="updateQty(item,-1)">-</button>
                <span class="qty-num">{{ item.quantity }}</span>
                <button :disabled="cartStore.busy || !canAdjust(item) || item.quantity >= item.product.stock" @click="updateQty(item,1)">+</button>
              </div>
              <button class="remove-btn" :disabled="cartStore.busy" @click="handleRemove(item.cart_item_id)">移除</button>
            </div>
            <div class="item-subtotal">NT$ {{ cartAmount([item]) }}</div>
          </div>
        </section>
      </section>
      <aside class="cart-summary summary-card">
        <h2>商品金額預覽</h2>
        <p>全部品項：NT$ {{ cartStore.totalAmount }}</p>
        <p>已選品項：NT$ {{ cartStore.selectedAmount }}</p>
        <p>每次只能選取同一位 Seller 的商品；切換賣家會清除原選取，不會移除商品。</p>
        <p>此處金額僅供預覽，成交價格由後端在建單時確認。</p>
        <button class="checkout-btn" disabled>結帳尚未開放</button>
        <router-link to="/home">繼續選購</router-link>
      </aside>
    </main>
    <p v-else-if="!cartStore.loading">目前沒有購物車品項。</p>
  </div>
</template>

<style scoped>
.cart-page {
  max-width: 1200px;
  margin: 0 auto;
  padding: 60px 20px;
  min-height: 80vh;
  text-align: left;
}

.cart-header {
  margin-bottom: 40px;
  border-bottom: 1px solid #eee;
  padding-bottom: 20px;
}

.cart-header h1 { font-size: 2.5rem; color: #1a1a1a; }

.cart-container {
  display: grid;
  grid-template-columns: 1fr 350px;
  gap: 40px;
}

/* 商品清單樣式 */
.cart-items {
  display: flex;
  flex-direction: column;
  gap: 20px;
}

.cart-item {
  display: flex;
  align-items: center;
  padding: 20px;
  background: #fff;
  border-radius: 12px;
  box-shadow: 0 2px 10px rgba(0,0,0,0.05);
  gap: 20px;
}

.item-image img {
  width: 100px;
  height: 100px;
  object-fit: cover;
  border-radius: 8px;
}

.image-placeholder {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100px;
  height: 100px;
  border-radius: 8px;
  background: #eee;
  color: #666;
}

.item-details { flex: 2; }
.item-title h3 { margin: 0; font-size: 1.2rem; }
.item-spec { color: #888; font-size: 0.9rem; margin-top: 5px; }
.item-price { color: #b08968; font-weight: 600; margin-top: 10px; }

.item-actions {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}

.quantity-controller {
  display: flex;
  align-items: center;
  border: 1px solid #ddd;
  border-radius: 5px;
}

.quantity-controller button {
  background: #f8f8f8;
  border: none;
  padding: 5px 12px;
  cursor: pointer;
}

.qty-num { width: 40px; text-align: center; font-weight: bold; }

.remove-btn {
  background: none;
  border: none;
  color: #ff4757;
  cursor: pointer;
  font-size: 0.85rem;
  text-decoration: underline;
}

.item-subtotal {
  flex: 1;
  text-align: right;
  font-size: 1.1rem;
  font-weight: 700;
  color: #1a1a1a;
}

/* 結帳卡片 */
.summary-card {
  background: #fcfaf8;
  padding: 30px;
  border-radius: 12px;
  position: sticky;
  top: 100px;
}

.summary-line {
  display: flex;
  justify-content: space-between;
  margin: 15px 0;
  color: #666;
}

.free-shipping { color: #2ecc71; font-weight: bold; }

.summary-total {
  display: flex;
  justify-content: space-between;
  margin: 20px 0;
  font-size: 1.4rem;
  font-weight: bold;
}

.total-amount { color: #b08968; }

.checkout-btn {
  width: 100%;
  background: #1a1a1a;
  color: #fff;
  border: none;
  padding: 15px;
  border-radius: 8px;
  font-size: 1.1rem;
  font-weight: 600;
  cursor: pointer;
  margin-bottom: 15px;
}

.continue-shopping {
  display: block;
  text-align: center;
  color: #666;
  text-decoration: none;
  font-size: 0.9rem;
}

/* 空購物車 */
.empty-cart {
  text-align: center;
  padding: 100px 0;
}

.empty-icon { font-size: 5rem; margin-bottom: 20px; }

.go-shop-btn {
  display: inline-block;
  background: #b08968;
  color: #fff;
  padding: 12px 30px;
  border-radius: 25px;
  text-decoration: none;
  margin-top: 20px;
}

.is-loading {
  opacity: 0.7;
  pointer-events: none; /* 處理中時不允許點擊任何東西 */
  transition: opacity 0.2s;
}

.checkout-btn:disabled {
  background: #666;
  cursor: not-allowed;
}

/* 讓圖片維持比例避免變形 */
.item-image img {
  width: 100px;
  height: 100px;
  object-fit: cover;
  border-radius: 8px;
  background-color: #f9f9f9;
}

@media (max-width: 900px) {
  .cart-container { grid-template-columns: 1fr; }
}

@media (max-width: 600px) {
  .cart-page { padding: 30px 0; min-width: 0; }
  .cart-items, .cart-summary { min-width: 0; }
  .cart-item {
    display: grid;
    grid-template-columns: 24px 80px minmax(0, 1fr);
    gap: 12px;
    padding: 12px;
  }
  .item-image img, .image-placeholder { width: 80px; height: 80px; }
  .item-details { min-width: 0; overflow-wrap: anywhere; }
  .item-actions { grid-column: 1 / 3; align-items: flex-start; }
  .item-subtotal { grid-column: 3; overflow-wrap: anywhere; }
  .summary-card { padding: 20px; position: static; }
  .summary-total { flex-wrap: wrap; gap: 8px; font-size: 1.1rem; }
}
</style>
