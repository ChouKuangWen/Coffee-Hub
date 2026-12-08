const channelName = 'coffeehub-session';
const sender = Math.random().toString(36).slice(2);

// 只傳送失效通知；不在分頁訊息或儲存空間放入憑證與個資。
export function notifySessionChanged() {
  if (typeof window === 'undefined' || !window.BroadcastChannel) return;
  const channel = new window.BroadcastChannel(channelName);
  channel.postMessage({ type: 'session-changed', sender });
  channel.close();
}

export function installSessionSync(auth, router, {
  windowTarget = window, documentTarget = document,
  createChannel = name => windowTarget.BroadcastChannel ? new windowTarget.BroadcastChannel(name) : null,
} = {}) {
  const channel = createChannel(channelName);
  let pending = null, repeat = false, disposed = false;
  async function revalidate() {
    if (disposed) return;
    if (pending) return pending;
    pending = (async () => {
      do {
        repeat = false;
        await auth.checkAuth();
        if (disposed || repeat) continue;
        const route = router.currentRoute.value;
        const publicPage = ['/', '/home', '/login', '/admin/login', '/register'].includes(route.path)
          || route.path.startsWith('/product/');
        if (!auth.isLoggedIn && !publicPage) {
          await router.replace(route.path.startsWith('/admin') ? '/admin/login' : '/login');
        } else if (auth.isLoggedIn && !publicPage) {
          const role = auth.user.role_id;
          if (role !== 1 && route.path.startsWith('/admin')) await router.replace('/home');
          else if (role === 1 && !route.path.startsWith('/admin')) await router.replace('/admin');
        }
      } while (repeat && !disposed);
    })().finally(() => { pending = null; });
    return pending;
  }
  const changed = event => {
    if (event.data?.type !== 'session-changed' || event.data.sender === sender) return;
    auth.clearSession({ notify: false });
    repeat = true;
    void revalidate();
  };
  const visible = () => { if (documentTarget.visibilityState === 'visible') void revalidate(); };
  const focus = () => { void revalidate(); };
  if (channel) channel.onmessage = changed;
  windowTarget.addEventListener('focus', focus);
  windowTarget.addEventListener('pageshow', focus);
  documentTarget.addEventListener('visibilitychange', visible);
  return () => {
    disposed = true;
    if (channel) { channel.onmessage = null; channel.close(); }
    windowTarget.removeEventListener('focus', focus);
    windowTarget.removeEventListener('pageshow', focus);
    documentTarget.removeEventListener('visibilitychange', visible);
  };
}
