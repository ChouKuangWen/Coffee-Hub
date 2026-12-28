// 每批上傳綁定同一個編輯器與身分，不能發布部分成功的批次結果。
export async function uploadProductImages(api, files, productId, isCurrent) {
  const urls = [];
  for (const file of files) {
    if (!isCurrent()) return null;
    if (file.size > 5 * 1024 * 1024) throw new Error('檔案不能超過 5 MiB');
    if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) {
      throw new Error('只接受 JPEG、PNG 或 WebP 圖片');
    }
    const form = new FormData();
    form.append('file', file);
    form.append('product_id', productId);
    // multipart boundary 由 Axios 或瀏覽器產生。
    // 共用客戶端預設使用 application/json，這裡須先清除該設定，
    // 避免 Axios 把 FormData 序列化成 JSON，並讓瀏覽器正確附加 boundary。
    const response = await api.post('/upload/', form, { headers: { 'Content-Type': undefined } });
    if (!isCurrent()) return null;
    urls.push(response.data.image_url);
  }
  return urls;
}
