import { ref, watch } from 'vue';

const fields = ['username', 'email', 'phone', 'address'];
const emptyForm = () => Object.fromEntries(fields.map(field => [field, '']));
const identity = auth => auth.isLoggedIn && auth.user ? `${auth.user.user_id}:${auth.user.role_id}` : '';

export function useSelfProfile(api, auth) {
  const profile = ref(null), form = ref(emptyForm());
  const loading = ref(false), saving = ref(false), error = ref(''), success = ref('');
  let generation = 0;

  function reset() {
    generation++;
    profile.value = null;
    form.value = emptyForm();
    loading.value = saving.value = false;
    error.value = success.value = '';
  }

  const stop = watch(() => identity(auth), reset, { flush: 'sync' });
  const valid = (ticket, owner) => ticket === generation && identity(auth) === owner && owner !== '';
  function apply(data) {
    profile.value = data;
    form.value = Object.fromEntries(fields.map(field => [field, data[field]]));
    auth.setLoginStatus(true, data, { notify: false });
  }

  async function load() {
    reset();
    const ticket = generation, owner = identity(auth);
    if (!owner) return;
    loading.value = true;
    try {
      const { data } = await api.get('/auth/me');
      if (valid(ticket, owner) && `${data.user_id}:${data.role_id}` === owner) apply(data);
      else if (valid(ticket, owner)) {
        reset();
        auth.setLoginStatus(true, data, { notify: false });
      }
    } catch {
      if (valid(ticket, owner)) error.value = '無法載入本人資料，請稍後重試。';
    } finally {
      if (ticket === generation) loading.value = false;
    }
  }

  function validate() {
    const value = form.value;
    if (!value.username.trim() || Array.from(value.username).length > 50) return '帳號名稱須為 1～50 個字，不能只有空白。';
    if (Array.from(value.email).length > 100 || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value.email)) return '請輸入有效的 Email，長度不可超過 100 個字。';
    if (Array.from(value.phone).length > 20) return '電話不可超過 20 個字。';
    if (Array.from(value.address).length > 255) return '地址不可超過 255 個字。';
    return '';
  }

  async function save() {
    if (saving.value || loading.value || !profile.value) return;
    error.value = success.value = '';
    const problem = validate();
    if (problem) { error.value = problem; return; }
    const ticket = generation, owner = identity(auth);
    if (!owner || `${profile.value.user_id}:${profile.value.role_id}` !== owner) { reset(); return; }
    const payload = Object.fromEntries(fields.filter(field => form.value[field] !== profile.value[field])
      .map(field => [field, form.value[field]]));
    saving.value = true;
    try {
      const { data } = await api.put(`/users/${profile.value.user_id}`, payload);
      if (!valid(ticket, owner)) return;
      if (`${data.user_id}:${data.role_id}` !== owner) { reset(); return; }
      apply(data);
      success.value = '本人資料已儲存。';
    } catch (failure) {
      if (!valid(ticket, owner)) return;
      const code = failure.response?.data?.code;
      error.value = code === 'ACCOUNT_CONFLICT' ? 'Email 或帳號名稱已被使用，請修改後再試。'
        : ['INVALID_INPUT', 'FIELD_FORBIDDEN'].includes(code) ? '欄位格式或長度不符合要求，請檢查後再試。'
        : '資料未能確認儲存成功，請稍後重新載入確認。';
    } finally {
      if (ticket === generation) saving.value = false;
    }
  }

  function dispose() { stop(); reset(); }
  return { profile, form, loading, saving, error, success, load, save, dispose };
}
