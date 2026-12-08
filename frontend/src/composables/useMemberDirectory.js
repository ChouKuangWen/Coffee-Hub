import { ref } from 'vue';

// Admin 列表只讀摘要，完整個資只能由使用者主動開啟單筆詳情。
export function useMemberDirectory(api) {
  const users = ref([]), total = ref(0), page = ref(1), limit = ref(25);
  const memberDetail = ref(null), listLoading = ref(false), detailLoading = ref(false);
  let listRequest = 0, detailRequest = 0;

  function closeDetail() {
    detailRequest++;
    memberDetail.value = null;
    detailLoading.value = false;
  }

  async function loadPage(target = page.value) {
    const request = ++listRequest;
    closeDetail();
    users.value = [];
    listLoading.value = true;
    try {
      const { data } = await api.get('/users/', { params: { page: target, limit: limit.value } });
      if (request !== listRequest) return;
      users.value = data.items;
      total.value = data.total;
      page.value = data.page;
    } finally {
      if (request === listRequest) listLoading.value = false;
    }
  }

  async function openDetail(userId) {
    closeDetail();
    const request = detailRequest;
    detailLoading.value = true;
    try {
      const { data } = await api.get(`/users/${userId}`);
      if (request === detailRequest) memberDetail.value = data;
    } finally {
      if (request === detailRequest) detailLoading.value = false;
    }
  }

  function reset() {
    listRequest++;
    users.value = [];
    total.value = 0;
    listLoading.value = false;
    closeDetail();
  }

  return { users, total, page, limit, memberDetail, listLoading, detailLoading,
    loadPage, openDetail, closeDetail, reset };
}
