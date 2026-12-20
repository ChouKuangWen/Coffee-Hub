// Keep a batch tied to one editor and identity. Never publish partial batch results.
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
    // Axios/browser supplies the multipart boundary.
    // The shared client defaults to application/json. Clear that default so
    // Axios does not serialize FormData as JSON and the browser adds boundary.
    const response = await api.post('/upload/', form, { headers: { 'Content-Type': undefined } });
    if (!isCurrent()) return null;
    urls.push(response.data.image_url);
  }
  return urls;
}
