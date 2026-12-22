// Share refresh work across concurrent failures, without replaying checkout.
export function installAuthRefresh(api, refresh, onExpired, getEpoch = () => 0) {
  let pending = null;
  api.interceptors.request.use(config => {
    config._authEpoch ??= getEpoch();
    return config;
  });
  const excluded = new Set(['/auth/login', '/auth/admin/login', '/auth/refresh-token', '/auth/logout']);
  api.interceptors.response.use(response => response, async error => {
    const config = error.config;
    const path = config?.url?.split('?')[0].replace(/\/$/, '');
    if (error.response?.status !== 401 || !config || excluded.has(path)) throw error;
    if (config._authEpoch !== getEpoch()) throw error;
    if (config._retry) {
      await onExpired(error);
      throw error;
    }
    config._retry = true;
    if (!pending || pending.epoch !== config._authEpoch) {
      const epoch = config._authEpoch;
      const work = { epoch };
      work.promise = Promise.resolve().then(refresh).catch(async failure => {
        if (epoch === getEpoch()) await onExpired(failure);
        throw failure;
      }).finally(() => { if (pending === work) pending = null; });
      pending = work;
    }
    await pending.promise;
    if (config._authEpoch !== getEpoch()) throw error;
    // The caller must recover checkout using its key; never resubmit automatically.
    if (config.noAutoReplay || (path === '/orders' && config.method?.toLowerCase() === 'post')) throw error;
    return api(config);
  });
}
