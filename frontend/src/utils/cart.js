export function cartEligible(item, userId) {
  const product = item?.product;
  return item?.checkout_eligible === true && product?.is_active === true
    && Number.isSafeInteger(product.owner_id) && product.owner_id > 0 && product.owner_id !== userId
    && Number.isSafeInteger(item.quantity) && item.quantity > 0 && item.quantity <= product.stock;
}

export function cartAmount(items) {
  let cents = 0n;
  for (const item of items) {
    const price = String(item.product?.price ?? '');
    if (!/^\d+(?:\.\d{1,2})?$/.test(price) || !Number.isSafeInteger(item.quantity) || item.quantity < 1) continue;
    const [whole, fraction = ''] = price.split('.');
    cents += (BigInt(whole) * 100n + BigInt(fraction.padEnd(2, '0'))) * BigInt(item.quantity);
  }
  return `${cents / 100n}.${String(cents % 100n).padStart(2, '0')}`;
}
