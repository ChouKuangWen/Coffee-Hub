import { ref, watch } from 'vue';

const identity = auth => auth.isLoggedIn && auth.user ? `${auth.user.user_id}:${auth.user.role_id}` : '';

export function useAccountLifecycle(api, auth, { refreshMembers = async () => {}, selfDisabled = async () => {} } = {}) {
  const applications = ref([]), busy = ref(false), loading = ref(false);
  const error = ref(''), message = ref('');
  let generation = 0, read = 0;
  function reset() {
    generation++; read++;
    applications.value = [];
    busy.value = loading.value = false;
    error.value = message.value = '';
  }
  const stop = watch(() => identity(auth), reset, { flush: 'sync' });
  const valid = (ticket, owner) => ticket === generation && identity(auth) === owner && owner !== '';

  async function loadApplications() {
    const ticket = generation, owner = identity(auth), request = ++read;
    if (!owner) return false;
    if (!busy.value) error.value = '';
    loading.value = true;
    applications.value = [];
    try {
      const { data } = await api.get('/users/seller-applications');
      if (!valid(ticket, owner) || request !== read) return false;
      applications.value = data.items;
      return true;
    } catch {
      if (valid(ticket, owner) && request === read) error.value = '無法讀取申請狀態，請稍後重新查詢。';
      return false;
    } finally {
      if (valid(ticket, owner) && request === read) loading.value = false;
    }
  }

  async function mutate(send, successMessage, { memberChange = false, disabledId = null } = {}) {
    if (busy.value || !identity(auth)) return false;
    const ticket = generation, owner = identity(auth);
    busy.value = true;
    read++; loading.value = false;
    error.value = message.value = '';
    try {
      await send();
      if (!valid(ticket, owner)) return false;
      if (disabledId === auth.user.user_id) {
        auth.clearSession();
        await selfDisabled();
        return true;
      }
      message.value = successMessage;
      if (memberChange) {
        try { await refreshMembers(); }
        catch {
          if (valid(ticket, owner)) error.value = '操作已完成，但會員列表更新失敗，請重新整理。';
        }
      }
      if (valid(ticket, owner)) await loadApplications();
      return true;
    } catch (failure) {
      if (!valid(ticket, owner)) return false;
      const code = failure.response?.data?.code;
      if (code === 'APPLICATION_PENDING' || code === 'APPLICATION_DECIDED') {
        await loadApplications();
        if (memberChange && valid(ticket, owner)) {
          try { await refreshMembers(); } catch { /* 保留衝突提示，未宣稱列表更新成功。 */ }
        }
        if (valid(ticket, owner)) error.value = code === 'APPLICATION_PENDING'
          ? '已有待審申請，已重新查詢目前狀態。' : '此申請已被處理，請依最新狀態操作。';
      } else {
        error.value = '操作未能確認成功，請重新查詢狀態後再試。';
      }
      return false;
    } finally {
      if (valid(ticket, owner)) busy.value = false;
    }
  }

  function submit() {
    if (auth.user?.role_id !== 3) return false;
    return mutate(() => api.post('/users/seller-applications'), '申請已送出；待審期間仍為 Customer。');
  }
  function review(applicationId, decision) {
    if (auth.user?.role_id !== 1) return false;
    return mutate(() => api.patch(`/users/seller-applications/${applicationId}`, { decision }),
      '審核已完成。核准後申請人須重新登入。', { memberChange: true });
  }
  function activate(userId, isActive) {
    if (auth.user?.role_id !== 1) return false;
    return mutate(() => api.patch(`/users/${userId}/activation`, { is_active: isActive }),
      '帳號狀態操作已完成，請以更新後的列表為準。',
      { memberChange: true, disabledId: isActive === false ? userId : null });
  }
  function dispose() { stop(); reset(); }
  return { applications, busy, loading, error, message, loadApplications, submit, review, activate, dispose };
}
