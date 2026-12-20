<script setup>
import { ref, onMounted, onBeforeUnmount, computed, watch } from "vue";
import api from "@/api";
import { useAuthStore } from '@/stores/auth';
import { useProductManagement } from '@/composables/useProductManagement';
import { uploadProductImages } from '@/composables/uploadProductImages';
const auth = useAuthStore();
let imageEditorVersion = 0;
const { products, total, page, limit, loading, busy, error, message,
  loadPage: fetchProducts, save, deactivate, dispose } = useProductManagement(api, auth);

// --- 狀態管理 ---
const searchKeyword = ref(""); // 搜尋關鍵字
const isUploadingMain = ref(false); // 主圖上傳狀態
const isUploadingSub = ref(false);

// Modal 狀態
const isModalOpen = ref(false);
const isEditMode = ref(false); // 判斷 Modal 是新增(false)還是編輯(true)
const currentProductId = ref(null); // 當前編輯的商品 ID
const originalProduct = ref(null);


// 定義選項 (與後端 Enum 和 咖啡專業欄位對應)
const categories = [
  { label: "生豆", value: "green_bean" },
  { label: "熟豆", value: "roasted_bean" },
];
const roastLevels = ["生豆", "極淺焙", "淺焙", "淺中焙", "中焙", "中深焙", "深焙"];
const continents = ["非洲", "亞洲", "中南美洲", "大洋洲", "其他"];

// 表單初始狀態 (將選填欄位預設為 null)
const initialForm = {
  name: "",
  product_category: "roasted_bean",
  price: 0,
  stock: 0,
  main_image: null,
  sub_images: [],
  continent: null,
  country: null,
  region: null,
  process_method: null,
  roast_level: "中焙",
  variety: null,
  grade_size: null,
  harvest_year: null,
  altitude: null,
  moisture_content: null,
  density: null,
  flavor_tags: null,
  description: null,
  is_active: true,
};

const productForm = ref({ ...initialForm });

// 當前使用者資訊 (來自 /auth/me)
const currentUserId = computed(() => auth.user?.user_id);
const currentUserRole = computed(() => auth.user?.role_id);



// --- API 呼叫 ---

// 沿用既有圖片上傳；回應前重驗目前畫面身分與商品。
const uploadImages = async (event, main) => {
  const files = Array.from(event.target.files || []);
  if (!files.length || !currentProductId.value || busy.value || isUploadingMain.value || isUploadingSub.value) return;
  const version = imageEditorVersion;
  const owner = `${auth.user?.user_id}:${auth.user?.role_id}`;
  const target = currentProductId.value;
  const current = () => version === imageEditorVersion && target === currentProductId.value
    && owner === `${auth.user?.user_id}:${auth.user?.role_id}`;
  if (!main && productForm.value.sub_images.length + files.length > 3) {
    alert('副圖最多 3 張');
    event.target.value = '';
    return;
  }
  const uploading = main ? isUploadingMain : isUploadingSub;
  uploading.value = true;
  try {
    const urls = await uploadProductImages(api, main ? files.slice(0, 1) : files, target, current);
    if (!current() || !urls) return;
    if (main) productForm.value.main_image = urls[0];
    else productForm.value.sub_images.push(...urls);
  } catch (err) {
    if (current()) {
      const detail = err.response?.data?.detail;
      alert(typeof detail === 'string' ? detail : (err.message || '圖片上傳失敗，原圖片保持不變。'));
    }
  } finally {
    if (current()) uploading.value = false;
    event.target.value = '';
  }
};
const handleMainImageUpload = event => uploadImages(event, true);
const handleSubImageUpload = event => uploadImages(event, false);

// --- 核心邏輯 ---

// 過濾商品 (按名稱或 ID 篩選)
const filteredProducts = computed(() => {
  // 後端回傳的 products 已經是該使用者有權限看到的了
  const list = products.value;
  const keyword = searchKeyword.value.toLowerCase();

  if (!keyword) return list;
  
  return list.filter(product =>
    product.name.toLowerCase().includes(keyword) ||
    product.product_id.toString().includes(keyword) ||
    (product.country && product.country.toLowerCase().includes(keyword)) // 加強搜尋功能：可搜尋國家
  );
});

// 判斷當前使用者是否有權限編輯/刪除此商品
const canManageProduct = (productOwnerId) => {
    // Admin (1) 可以管理所有商品
    if (currentUserRole.value === 1) return true;
    // Seller (2) 只能管理自己擁有的商品
    if (currentUserRole.value === 2 && currentUserId.value === productOwnerId) return true;
    return false;
};

// 開啟新增 Modal
const openCreateModal = () => {
  if (busy.value || isUploadingMain.value || isUploadingSub.value) return;
  if (currentUserRole.value !== 2) {
    alert("您無權新增商品。");
    return;
  }
  isEditMode.value = false;
  currentProductId.value = null;
  originalProduct.value = null;
  // 重置表單
  productForm.value = { 
    ...initialForm, 
    sub_images: []
  };
  isModalOpen.value = true;
};

// 開啟編輯 Modal
const openEditModal = (product) => {
  if (busy.value || isUploadingMain.value || isUploadingSub.value) return;
  if (!canManageProduct(product.owner_id)) {
    alert("您無權編輯此商品。");
    return;
  }
  
  isEditMode.value = true;
  currentProductId.value = product.product_id;
  originalProduct.value = JSON.parse(JSON.stringify(product));
  
  // 價格保留字串，避免編輯過程轉成浮點數。
  productForm.value = {
    ...product,
    price: String(product.price),
    stock: parseInt(product.stock),
    moisture_content: product.moisture_content == null ? null : String(product.moisture_content),
    density: product.density ?? null,
    sub_images: Array.isArray(product.sub_images) ? [...product.sub_images] : []
  };
  isModalOpen.value = true;
};

// 關閉 Modal
const closeModal = () => {
  if (busy.value || isUploadingMain.value || isUploadingSub.value) return;
  isModalOpen.value = false;
  currentProductId.value = null;
  originalProduct.value = null;
  productForm.value = { ...initialForm, sub_images: [] };
};

// 提交表單 (新增或編輯)
const submitForm = async () => {
  // 數據驗證 (簡易)
  if (!productForm.value.name || productForm.value.price <= 0) {
    alert("商品名稱和價格不能為空。");
    return;
  }
  
  try {
    if (busy.value || isUploadingMain.value || isUploadingSub.value) return;
    const result = await save(productForm.value, isEditMode.value ? currentProductId.value : null, originalProduct.value);
    if (!result) return;
    if (!isEditMode.value) { openEditModal(result.data); return; }
    closeModal();
  } catch (err) {
    alert("操作失敗：" + (err.response?.data?.detail || err.message));
  }
};

// 刪除商品
const deleteProduct = async (product) => {
  if (!canManageProduct(product.owner_id)) {
    alert("您無權刪除此商品。");
    return;
  }

  if (!confirm(`確定要下架商品 ID #${product.product_id}: ${product.name} 嗎？`)) return;

  try {
    if (!await deactivate(product.product_id)) return;
    alert("商品已下架！");
    await fetchProducts(); // 刷新列表
  } catch (err) {
    alert("刪除失敗：" + (err.response?.data?.detail || err.message));
  }
};


// --- 初始化 ---
onMounted(() => fetchProducts());
const clearForm = () => {
  imageEditorVersion += 1;
  isUploadingMain.value = false;
  isUploadingSub.value = false;
  isModalOpen.value = false;
  currentProductId.value = null;
  originalProduct.value = null;
  productForm.value = { ...initialForm, sub_images: [] };
};
const stopIdentity = watch(() => `${auth.user?.user_id}:${auth.user?.role_id}`, clearForm, { flush: 'sync' });
onBeforeUnmount(() => { stopIdentity(); dispose(); clearForm(); });

</script>

<template>
  <div class="product-page member-page">
    <h2 class="title">商品管理</h2>

    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="message" role="status">{{ message }}</p>
    <div class="controls">
      <input v-model="searchKeyword" class="search-input" placeholder="🔍 搜尋商品名稱、ID 或國家" />
      <button v-if="currentUserRole === 2" class="add-btn" @click="openCreateModal">+ 新增商品</button>
    </div>

    <div class="table-card" v-if="!loading">
      <table>
        <thead>
          <tr>
            <th>ID</th>
            <th>商品名稱</th>
            <th>類別</th>
            <th>價格</th>
            <th>庫存</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="product in filteredProducts" :key="product.product_id">
            <td>{{ product.product_id }}</td>
            <td class="product-name">
              {{ product.name }}
              <span v-if="product.country" class="tag-country">{{ product.country }}</span>
            </td>
            <td>{{ product.product_category === 'green_bean' ? '生豆' : '熟豆' }}</td>
            <td>{{ product.price }} / {{ product.is_active ? '上架' : '下架' }}</td>
            <td :class="{'low-stock': product.stock < 10 && product.stock > 0, 'out-of-stock': product.stock <= 0}">{{ product.stock }}</td>
            <td>
              <template v-if="canManageProduct(product.owner_id)">
                <button class="edit-btn" @click="openEditModal(product)">編輯</button>
                <button class="delete-btn" @click="deleteProduct(product)">下架</button>
              </template>
            </td>
          </tr>
        </tbody>
      </table>
      <button :disabled="page <= 1 || loading || busy" @click="fetchProducts(page - 1)">上一頁</button>
      <span>第 {{ page }} 頁，共 {{ total }} 筆</span>
      <button :disabled="page * limit >= total || loading || busy" @click="fetchProducts(page + 1)">下一頁</button>
    </div>

    <div v-if="isModalOpen" class="modal-overlay" @click.self="closeModal">
      <div class="modal-content large-modal">
        <h3 class="modal-title">{{ isEditMode ? '編輯商品' : '新增商品' }}</h3>
        <form @submit.prevent="submitForm" class="product-form scroll-form">
          
          <div class="form-section">
            <h4>基本資訊</h4>
            <label>商品名稱 *</label>
            <input type="text" v-model="productForm.name" :disabled="currentUserRole === 1 || busy" required />
            <div class="row">
              <div class="col">
                <label>類別</label>
                <select v-model="productForm.product_category" :disabled="currentUserRole === 1 || busy">
                  <option v-for="opt in categories" :key="opt.value" :value="opt.value">{{ opt.label }}</option>
                </select>
              </div>
              <div class="col">
                <label>價格 *</label>
                <input type="number" step="0.01" min="0.01" max="99999999.99" v-model="productForm.price" :disabled="currentUserRole === 1 || busy" required />
              </div>
              <div class="col">
                <label>庫存 *</label>
                <input type="number" min="0" max="2147483647" step="1" v-model.number="productForm.stock" :disabled="currentUserRole === 1 || busy" required />
              </div>
            </div>
          </div>

          <div class="form-section">
            <h4>商品圖片</h4>
            <p v-if="!isEditMode">請先儲存建立商品，再上傳圖片。</p>
            <p>JPEG／PNG／WebP，每張最多 5 MiB、單邊 8192 像素、2000 萬像素；不支援動畫。新圖上傳後按儲存才替換，取消編輯不影響原圖。</p>
            <div class="image-upload-box">
              <div v-if="productForm.main_image" class="image-preview">
                <img :src="productForm.main_image" alt="主圖預覽" />
                <button type="button" @click="productForm.main_image = null" :disabled="busy || isUploadingMain || isUploadingSub" class="remove-img">移除主圖（儲存後生效）</button>
              </div>
              <label>上傳／替換主圖
                <input type="file" @change="handleMainImageUpload" accept="image/jpeg,image/png,image/webp" :disabled="!isEditMode || busy || isUploadingMain || isUploadingSub" />
              </label>
              <p v-if="isUploadingMain">主圖上傳中，請稍候。</p>
            </div>
            <h4>副圖（最多 3 張）</h4>
            <div v-for="(url, index) in productForm.sub_images" :key="url" class="image-preview">
              <img :src="url" :alt="`副圖 ${index + 1}`" />
              <button type="button" @click="productForm.sub_images.splice(index, 1)" :disabled="busy || isUploadingMain || isUploadingSub">移除副圖（儲存後生效）</button>
            </div>
            <input type="file" multiple @change="handleSubImageUpload" accept="image/jpeg,image/png,image/webp" :disabled="!isEditMode || busy || isUploadingMain || isUploadingSub || productForm.sub_images.length >= 3" />
            <p v-if="isUploadingSub">副圖上傳中，請稍候。</p>
          </div>

          <div class="form-section">
            <h4>產地與規格</h4>
            <div class="row">
              <div class="col">
                <label>洲別</label>
                <select v-model="productForm.continent" :disabled="currentUserRole === 1 || busy">
                  <option :value="null">請選擇</option>
                  <option v-for="c in continents" :key="c" :value="c">{{ c }}</option>
                </select>
              </div>
              <div class="col">
                <label>國家</label>
                <input type="text" v-model="productForm.country" :disabled="currentUserRole === 1 || busy" />
              </div>
            </div>
            <div class="row">
              <div class="col">
                <label>處理法</label>
                <input type="text" v-model="productForm.process_method" :disabled="currentUserRole === 1 || busy" />
              </div>
              <div class="col">
                <label>烘焙度</label>
                <select v-model="productForm.roast_level" :disabled="currentUserRole === 1 || busy">
                  <option v-for="r in roastLevels" :key="r" :value="r">{{ r }}</option>
                </select>
              </div>
            </div>
          </div>

          <div class="form-section">
            <h4>物理指標與描述</h4>
            <div class="row">
              <div class="col">
                <label>含水量 (%)</label>
                <input type="number" step="0.01" v-model="productForm.moisture_content" :disabled="currentUserRole === 1 || busy" />
              </div>
              <div class="col">
                <label>密度 (g/l)</label>
                <input type="number" v-model="productForm.density" :disabled="currentUserRole === 1 || busy" />
              </div>
            </div>
            <label>風味標籤</label>
            <input type="text" v-model="productForm.flavor_tags" :disabled="currentUserRole === 1 || busy" placeholder="例如：柑橘, 巧克力" />
            <label>詳細描述</label>
            <textarea v-model="productForm.description" :disabled="currentUserRole === 1 || busy"></textarea>
          </div>

          <label>上架狀態 <select v-model="productForm.is_active"><option :value="true">上架</option><option :value="false">下架</option></select></label>
          <div class="form-actions">
            <button type="submit" class="submit-btn" :disabled="busy || isUploadingMain || isUploadingSub">儲存</button>
            <button type="button" class="cancel-btn" @click="closeModal" :disabled="busy || isUploadingMain || isUploadingSub">取消</button>
          </div>
        </form>
      </div>
    </div>
  </div>
</template>

<style scoped>
.member-page { padding: 30px 20px; max-width: 1000px; margin: auto; }
.title { font-size: 2rem; margin-bottom: 20px; }
.controls { display: flex; gap: 10px; margin-bottom: 20px; }
.search-input { flex: 1; padding: 10px; border-radius: 12px; border: 1px solid #ccc; }
.add-btn { background: #2ecc71; color: #fff; padding: 10px 18px; border-radius: 12px; cursor: pointer; border:none; }
.table-card { background: #fff; border-radius: 16px; padding: 20px; box-shadow: 0 8px 25px rgba(0,0,0,0.08); }
table { width: 100%; border-collapse: collapse; }
th, td { padding: 12px; border-bottom: 1px solid #eee; }
.tag-country { background: #e8f4fd; color: #3498db; font-size: 0.75rem; padding: 2px 8px; border-radius: 10px; margin-left: 5px; }

/* Modal 強化 */
.modal-overlay { position: fixed; top: 0; left: 0; width: 100%; height: 100%; background: rgba(0,0,0,0.5); display: flex; justify-content: center; align-items: center; z-index: 1000; }
.large-modal { width: 90%; max-width: 700px; max-height: 90vh; background: #fff; border-radius: 16px; padding: 30px; display: flex; flex-direction: column; }
.scroll-form { overflow-y: auto; padding-right: 10px; }
.form-section { margin-bottom: 20px; padding: 15px; background: #fafafa; border-radius: 8px; }
.form-section h4 { margin: 0 0 15px 0; color: #8d6e63; border-left: 4px solid #8d6e63; padding-left: 10px; }
.row { display: flex; gap: 15px; }
.col { flex: 1; }
.product-form label { display: block; margin: 10px 0 5px; font-weight: 600; }
.product-form input, .product-form select, .product-form textarea { width: 100%; padding: 8px; border: 1px solid #ddd; border-radius: 6px; }
.image-upload-box { border: 2px dashed #ddd; padding: 20px; text-align: center; border-radius: 8px; }
.image-preview img { height: 120px; object-fit: cover; margin-bottom: 10px; }
.remove-img { background: #ff7675; color: white; border: none; padding: 5px 10px; border-radius: 4px; cursor: pointer; }
.form-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: 20px; }
.submit-btn { background: #2ecc71; color: white; padding: 10px 25px; border-radius: 8px; border: none; cursor: pointer; }
.cancel-btn { background: #b2bec3; color: white; padding: 10px 25px; border-radius: 8px; border: none; cursor: pointer; }
</style>
