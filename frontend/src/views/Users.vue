<script setup>
import { ref, onMounted, onBeforeUnmount, computed } from "vue";
import { useRouter, useRoute } from "vue-router";
import api from "@/api";
import { useMemberDirectory } from '@/composables/useMemberDirectory';
import { useSelfProfile } from '@/composables/useSelfProfile';
import { useAccountLifecycle } from '@/composables/useAccountLifecycle';
import { useAuthStore } from '@/stores/auth';
const props = defineProps({ profile: Boolean, applicationsOnly: Boolean });
const { profile: selfProfile, form: profileForm, loading: profileLoading, saving: profileSaving,
  error: profileError, success: profileSuccess, load: loadProfile, save: saveProfile,
  dispose: disposeProfile } = useSelfProfile(api, useAuthStore());

// 狀態管理
const { users, total, page, limit, memberDetail, listLoading, detailLoading,
  loadPage, openDetail, closeDetail, reset } = useMemberDirectory(api);
const showModal = ref(false);
const editingUser = ref(null);
const form = ref({
  user_id: null,
  username: "",
  email: "",
  phone: "",
  address: "",
  role_id: 3,
  password: "",
});
const searchKeyword = ref("");

// 用來存 /auth/me 回傳的使用者資訊
const currentUser = ref(null); 
const loading = ref(true);       
const applicationLabels = { pending: '待審核', approved: '已核准', rejected: '已拒絕' };
const router = useRouter();
const route = useRoute();

// 角色對照
const roleMap = { 1: "Admin", 2: "Seller", 3: "Customer" };

// 取得當前登入使用者資訊
const fetchCurrentUser = async () => { 
  try {
    const res = await api.get("/auth/me"); 
    currentUser.value = res.data;
  } catch (err) {
    router.push(route.path.startsWith('/admin') ? '/admin/login' : '/login');
  } finally {
    loading.value = false;
  }
};

// 讀取所有使用者
const fetchUsers = async () => {
  try {
    if (!currentUser.value) return;
    if (currentUser.value.role_id === 1) {
      await loadPage();
    } else {
      const res = await api.get(`/users/${currentUser.value.user_id}`);
      users.value = [res.data];
    }
  } catch (err) {
    alert("無法取得使用者資料：" + (err.response?.data?.detail || err.message));
  }
};

// 搜尋過濾
const filteredUsers = computed(() => {
  if (!searchKeyword.value) return users.value;
  return users.value.filter(
    user =>
      user.username.includes(searchKeyword.value) ||
      (currentUser.value?.role_id !== 1 && user.email?.includes(searchKeyword.value))
  );
});

// 打開新增 Modal
const openCreateModal = () => {
  editingUser.value = null;
  form.value = {
    username: "",
    email: "",
    phone: "",
    address: "",
    role_id: 3,
    password: "",
  };
  showModal.value = true;
};

// 打開編輯 Modal
const openEditModal = (user) => {
  if (user.user_id !== currentUser.value?.user_id) return;
  editingUser.value = user;
  form.value = { 
    ...user,
    password: "", // 編輯時將密碼清空，避免意外更新 
  };
  showModal.value = true;
};

// 關閉 Modal
const closeModal = () => {
  showModal.value = false;
  editingUser.value = null;
  form.value = { username: '', email: '', phone: '', address: '', password: '' };
};

const viewDetail = async (user) => {
  try { await openDetail(user.user_id); }
  catch (err) { alert('無法查閱會員詳情：' + (err.response?.data?.detail || '請稍後重試')); }
};

const changePage = async (target) => {
  if (listLoading.value) return;
  try { await loadPage(target); }
  catch { alert('無法取得會員列表，請稍後重試。'); }
};

// 儲存 (新增或編輯)
const saveUser = async () => {
  try {
    const payload = {
      username: form.value.username,
      email: form.value.email,
      phone: form.value.phone,
      address: form.value.address,
    };
    if (editingUser.value) {
      await api.put(`/users/${editingUser.value.user_id}`, payload);
      alert("使用者更新成功！");
    } else {
      await api.post("/users/", { ...payload, password: form.value.password });
      alert("使用者新增成功！");
    }
    await fetchUsers();
    closeModal();
  } catch (err) {
    const detail = err.response?.data?.detail;
    alert("操作失敗：" + (Array.isArray(detail) ? detail.map(item => item.msg).join('；') : detail || err.message));
  }
};

const { applications, busy: accountBusy, loading: applicationsLoading,
  error: accountError, message: accountMessage, loadApplications: fetchApplications,
  submit: submitApplication, review: decideApplication, activate: setActivation,
  dispose: disposeAccount } = useAccountLifecycle(api, useAuthStore(), {
    refreshMembers: async () => {
      closeDetail();
      if (!props.applicationsOnly) await loadPage();
    },
    selfDisabled: () => router.push('/admin/login'),
  });

const reviewApplication = async (application, decision) => {
  if (accountBusy.value || !confirm(`確定${decision === 'approved' ? '核准' : '拒絕'}此申請？核准將使申請人所有 Session 失效。`)) return;
  await decideApplication(application.application_id, decision);
};
const toggleActivation = async (user) => {
  if (accountBusy.value || !confirm(`確定${user.is_active ? '停用' : '重新啟用'}此會員？停用會撤銷所有 Session 並下架商品；重新啟用不會恢復舊 Session 或自動上架。`)) return;
  await setActivation(user.user_id, !user.is_active);
};

const initializeProfile = async () => {
  await loadProfile();
  currentUser.value = selfProfile.value;
  if (currentUser.value) await fetchApplications();
};

onMounted(async () => {
  if (props.profile) {
    await initializeProfile();
    return;
  }
  await fetchCurrentUser(); 
  if (!props.applicationsOnly) await fetchUsers();
  await fetchApplications();
});

onBeforeUnmount(() => { reset(); closeModal(); disposeProfile(); disposeAccount(); });
</script>

<template>
  <div class="member-page">
    <h2 class="title">{{ profile ? '本人資料' : applicationsOnly ? 'Seller 申請審核' : '會員管理' }}</h2>

    <section v-if="profile" class="table-card">
      <p v-if="profileLoading">載入本人資料中…</p>
      <form v-if="selfProfile" @submit.prevent="saveProfile">
        <p>會員編號：{{ selfProfile.user_id }}；角色：{{ roleMap[selfProfile.role_id] }}</p>
        <fieldset :disabled="profileSaving || profileLoading">
          <label>帳號名稱 <input v-model="profileForm.username" required maxlength="50" /></label>
          <label>Email <input v-model="profileForm.email" type="email" required maxlength="100" autocomplete="email" /></label>
          <label>電話 <input v-model="profileForm.phone" maxlength="20" autocomplete="tel" /></label>
          <label>地址 <input v-model="profileForm.address" maxlength="255" autocomplete="street-address" /></label>
          <button type="submit">{{ profileSaving ? '儲存中…' : '儲存本人資料' }}</button>
        </fieldset>
      </form>
      <p v-if="profileError" role="alert">{{ profileError }}</p>
      <p v-if="profileSuccess" role="status">{{ profileSuccess }}</p>
      <button v-if="!selfProfile && !profileLoading" @click="initializeProfile">重新載入</button>
    </section>

    <p v-if="accountError" role="alert">{{ accountError }}</p>
    <p v-if="accountMessage" role="status">{{ accountMessage }}</p>
    <section v-if="currentUser" class="table-card">
      <h3>Seller 申請</h3>
      <p v-if="currentUser.role_id === 3">待審期間維持 Customer；核准後需重新登入。拒絕後可重新申請。</p>
      <button v-if="currentUser.role_id === 3" @click="submitApplication"
        :disabled="accountBusy || applicationsLoading || applications.some(a => a.status === 'pending')">申請成為 Seller</button>
      <button @click="fetchApplications" :disabled="accountBusy || applicationsLoading">重新整理申請</button>
      <table>
        <thead><tr><th>申請編號</th><th>會員編號</th><th>狀態</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="application in applications" :key="application.application_id">
            <td>{{ application.application_id }}</td><td>{{ application.user_id }}</td>
            <td>{{ applicationLabels[application.status] }}</td>
            <td v-if="currentUser.role_id === 1 && application.status === 'pending'">
              <button @click="reviewApplication(application, 'approved')" :disabled="accountBusy">核准</button>
              <button @click="reviewApplication(application, 'rejected')" :disabled="accountBusy">拒絕</button>
            </td><td v-else>—</td>
          </tr>
          <tr v-if="!applications.length"><td colspan="4">{{ applicationsLoading ? '載入中…' : '目前沒有申請紀錄' }}</td></tr>
        </tbody>
      </table>
    </section>

    <div v-if="!profile && !applicationsOnly" class="controls">
      <input
        v-model="searchKeyword"
        class="search-input"
        :placeholder="currentUser?.role_id === 1 ? '搜尋本頁帳號' : '搜尋帳號或 Email'"
      />
      <button v-if="currentUser?.role_id === 1" @click="openCreateModal">
        ➕ 新增會員
      </button>
    </div>

    <div v-if="!profile && !applicationsOnly" class="table-card">
      <table>
        <thead>
          <tr>
            <th>ID</th>
            <th>帳號</th>
            <th v-if="currentUser?.role_id !== 1">Email</th>
            <th v-if="currentUser?.role_id !== 1">電話</th>
            <th>角色</th>
            <th>帳號狀態</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="user in filteredUsers" :key="user.user_id">
            <td>{{ user.user_id }}</td>
            <td>{{ user.username }}</td>
            <td v-if="currentUser?.role_id !== 1">{{ user.email }}</td>
            <td v-if="currentUser?.role_id !== 1">{{ user.phone }}</td>
            <td>{{ roleMap[user.role_id] || user.role_id }}</td>
            <td>{{ user.is_active ? '啟用' : '停用' }}</td>
            <td>
              <button
                v-if="currentUser?.role_id !== 1 && currentUser?.user_id === user.user_id"
                class="edit-btn"
                @click="openEditModal(user)"
              >
                編輯
              </button>
              <button v-if="currentUser?.role_id === 1" @click="viewDetail(user)" :disabled="detailLoading">
                查閱詳情
              </button>
              <button
                v-if="currentUser?.role_id === 1"
                class="delete-btn"
                @click="toggleActivation(user)"
                :disabled="accountBusy"
              >
                {{ user.is_active ? '停用' : '重新啟用' }}
              </button>
            </td>
          </tr>
          <tr v-if="filteredUsers.length === 0">
            <td :colspan="currentUser?.role_id === 1 ? 5 : 7" class="text-center p-4 text-gray-500">
              {{ listLoading ? '載入中' : '查無資料' }}
            </td>
          </tr>
        </tbody>
      </table>
      <div v-if="currentUser?.role_id === 1" class="controls">
        <button @click="changePage(page - 1)" :disabled="page <= 1 || listLoading">上一頁</button>
        <span>第 {{ page }} 頁，共 {{ total }} 位會員</span>
        <button @click="changePage(page + 1)" :disabled="page * limit >= total || listLoading">下一頁</button>
      </div>
    </div>

    <div v-if="currentUser?.role_id === 1 && memberDetail" class="form-overlay" @click.self="closeDetail">
      <section class="form-card" role="dialog" aria-modal="true" aria-label="會員敏感詳情">
        <h3>會員詳情（唯讀）</h3>
        <p>帳號：{{ memberDetail.username }}</p>
        <p>Email：{{ memberDetail.email }}</p>
        <p>電話：{{ memberDetail.phone }}</p>
        <p>地址：{{ memberDetail.address }}</p>
        <button @click="closeDetail">關閉</button>
      </section>
    </div>

    <div v-if="showModal" class="form-overlay" @click.self="closeModal">
      <div class="form-card">
        <h3>{{ editingUser ? "編輯使用者" : "新增使用者" }}</h3>
        <form @submit.prevent="saveUser">
          <label>帳號：</label>
          <input v-model="form.username" required />

          <label>Email：</label>
          <input v-model="form.email" type="email" required />

          <label>電話：</label>
          <input v-model="form.phone" />

          <label>地址：</label>
          <input v-model="form.address" />

          <p>此表單僅維護會員資料；角色須經核准流程變更。</p>

          <template v-if="!editingUser">
            <label>密碼：</label>
            <input v-model="form.password" type="password" required />
          </template>

          <div class="form-buttons">
            <button type="submit" class="submit-btn">儲存</button>
            <button type="button" class="cancel-btn" @click="closeModal">
              取消
            </button>
          </div>
        </form>
      </div>
    </div>
  </div>
</template>


<style scoped>
/* 這裡維持你的第二版 style */
.member-page {
  font-family: -apple-system, BlinkMacSystemFont, "Helvetica Neue",
    "Noto Sans TC", sans-serif;
  padding: 30px 20px;
  max-width: 900px;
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
.controls button {
  padding: 10px 18px;
  border: none;
  background: linear-gradient(90deg, #667eea, #764ba2);
  color: #fff;
  font-weight: 600;
  border-radius: 12px;
  cursor: pointer;
  transition: all 0.3s;
}
.controls button:hover {
  background: linear-gradient(90deg, #5563d6, #633c9c);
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
th,
td {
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
.edit-btn {
  background: #42b983;
  color: #fff;
  border: none;
  padding: 6px 14px;
  border-radius: 8px;
  margin-right: 6px;
  cursor: pointer;
}
.edit-btn:hover {
  background: #369f70;
}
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
.form-overlay {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.3);
  display: flex;
  justify-content: center;
  align-items: center;
  z-index: 10;
}
.form-card {
  background: #fff;
  border-radius: 16px;
  padding: 30px;
  width: 100%;
  max-width: 400px;
  box-shadow: 0 12px 35px rgba(0, 0, 0, 0.15);
  display: flex;
  flex-direction: column;
}
.form-card label {
  margin-top: 10px;
  margin-bottom: 4px;
  font-weight: 500;
}
.form-card input,
.form-card select {
  padding: 10px 12px;
  border-radius: 12px;
  border: 1px solid #ccc;
  width: 100%;
  box-sizing: border-box;
}
.form-buttons {
  margin-top: 20px;
  display: flex;
  justify-content: flex-end;
}
.form-buttons button {
  padding: 10px 16px;
  border: none;
  border-radius: 12px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.3s;
}
.form-buttons .submit-btn {
  background: #667eea;
  color: #fff;
}
.form-buttons .submit-btn:hover {
  background: #5563d6;
}
.form-buttons .cancel-btn {
  background: #ccc;
  margin-left: 10px;
}
.form-buttons .cancel-btn:hover {
  background: #bbb;
}
</style>
