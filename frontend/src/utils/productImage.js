// 只為顯示對應本機圖片，不能將替代 URL 寫回商品資料。
const localDemo = import.meta.env.VITE_LOCAL_PRODUCT_IMAGES === 'true';

export function productImageSource(product) {
  const image = product?.main_image || '';
  if (!localDemo) return image;

  // 保留這個本機網站 GCS 模擬器中已登記的上傳網址。
  if (image) {
    try {
      if (new URL(image, window.location.origin).origin === window.location.origin) return image;
    } catch {
      // 無效或指向外部的舊 URL 改用本機檔案，不退回外部來源載入。
    }
  }

  const id = Number(product?.product_id);
  return Number.isSafeInteger(id) && id > 0 ? `/images/products/product-${id}` : '';
}
