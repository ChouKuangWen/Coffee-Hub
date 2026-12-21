import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createPinia, setActivePinia } from 'pinia';
import { cartAmount } from '../src/utils/cart.js';
import { ref, reactive, computed, watch, nextTick, effectScope } from 'vue';

const source = (await readFile(new URL('../src/stores/cart.js',import.meta.url),'utf8'))
  .replace("from 'pinia'",`from '${import.meta.resolve('pinia')}'`)
  .replace("import { useAuthStore } from './auth';",'const useAuthStore = () => globalThis.cartFixture.auth;')
  .replace("from '../utils/cart.js'",`from '${import.meta.resolve('../src/utils/cart.js')}'`)
  .replace("import api, { getCart, updateCartItem, deleteCartItem } from '@/api';",`
    const api = { post: (path,body) => globalThis.cartFixture.send('POST',path,body) };
    const getCart = () => globalThis.cartFixture.send('GET','/cart');
    const updateCartItem = (id,quantity) => globalThis.cartFixture.send('PATCH','/cart/'+id,{quantity});
    const deleteCartItem = id => globalThis.cartFixture.send('DELETE','/cart/'+id);`);
const {useCartStore}=await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`);
const item=(id=1,owner=20,changes={})=>({cart_item_id:id,product_id:id,quantity:2,checkout_eligible:true,ineligible_code:null,
  product:{product_id:id,owner_id:owner,name:'bean',price:'12.50',stock:10,is_active:true},...changes});
function setup(send) {
  setActivePinia(createPinia());
  globalThis.cartFixture={auth:{isLoggedIn:true,user:{user_id:7,role_id:3},identityEpoch:0},send};
  return useCartStore();
}

test('cart CRUD uses only cart endpoints and trusted response quantities',async()=>{
  const calls=[];
  let serverItem=item();
  const cart=setup(async(method,path,body)=>{
    calls.push([method,path,body]);
    if(method==='GET')return{data:{items:[serverItem],total:1}};
    serverItem=item(1,20,{quantity:body?.quantity ?? 1});
    return{data:serverItem};
  });
  await cart.fetchCart(true);
  assert.equal(cart.serverTotal,1);
  assert.equal(cart.totalItems,2);
  await cart.addToCart(1,3);
  assert.equal(cart.items[0].quantity,3);
  await cart.updateQuantity(1,4);
  assert.equal(cart.items[0].quantity,4);
  await cart.removeItem(1);
  assert.deepEqual(cart.items,[]);
  assert.deepEqual(calls.map(call=>call.slice(0,2)),[['GET','/cart'],['POST','/cart'],['GET','/cart'],['PATCH','/cart/1'],['DELETE','/cart/1']]);
});
test('Seller grouping and selection never merge two sellers',()=>{
  const cart=setup(()=>assert.fail());
  cart.items=[item(1,20),item(2,20),item(3,21)];
  assert.equal(cart.groups.length,2);
  cart.toggleItem(1);cart.toggleItem(2);
  assert.deepEqual(cart.selectedIds,[1,2]);
  cart.toggleItem(3);
  assert.deepEqual(cart.selectedIds,[3]);
  assert.equal(cart.items.length,3);
  cart.selectSeller(20);
  assert.deepEqual(cart.selectedIds,[1,2]);
});
test('self, inactive, insufficient and unverified legacy items cannot be selected',()=>{
  const cart=setup(()=>assert.fail());
  const self=item(1,7),inactive=item(2),short=item(3),legacy=item(4,20,{checkout_eligible:false});
  inactive.product.is_active=false;short.product.stock=0;
  cart.items=[self,inactive,short,legacy];
  cart.selectSeller(20);
  assert.deepEqual(cart.selectedIds,[]);
  for(const row of cart.items)cart.toggleItem(row.cart_item_id);
  assert.deepEqual(cart.selectedIds,[]);
});
test('Admin does not load or mutate a cart',async()=>{
  const cart=setup(()=>assert.fail('Admin cannot call cart API'));
  globalThis.cartFixture.auth.user.role_id=1;
  assert.equal(await cart.fetchCart(true),false);
  assert.equal((await cart.addToCart(1)).success,false);
});
test('failed mutation preserves existing items and selection',async()=>{
  const cart=setup(async()=>{throw {response:{status:409,data:{code:'INSUFFICIENT_STOCK',detail:'庫存不足'}}};});
  cart.items=[item()];cart.toggleItem(1);
  assert.equal((await cart.updateQuantity(1,8)).success,false);
  assert.equal(cart.items[0].quantity,2);
  assert.deepEqual(cart.selectedIds,[1]);
  assert.equal(cart.error,'庫存不足');
});
test('only one mutation is sent while busy',async()=>{
  let done,count=0;
  const cart=setup(method=>{
    if(method==='GET')return Promise.resolve({data:{items:[item()],total:1}});
    count++;return new Promise(resolve=>{done=resolve;});
  });
  const first=cart.addToCart(1);
  assert.equal((await cart.addToCart(1)).success,false);
  done({data:item()});await first;
  assert.equal(count,1);
});
test('post-login add reloads the whole cart, and refresh failure does not undo committed success',async()=>{
  const cart=setup(async method=>method==='POST'?{data:item(1)}:{data:{items:[item(1),item(2)],total:2}});
  assert.equal((await cart.addToCart(1)).success,true);
  assert.equal(cart.items.length,2);
  globalThis.cartFixture.send=async method=>{
    if(method==='GET')throw new Error('reload unavailable');
    return{data:item(1,20,{quantity:3})};
  };
  assert.equal((await cart.addToCart(1)).success,true);
  assert.match(cart.error,/已加入/);
  assert.equal(cart.items[0].quantity,3);
});
test('forbidden refresh after add clears stale cart instead of retaining another identity data',async()=>{
  const cart=setup(async method=>{
    if(method==='GET')throw{response:{status:403,data:{code:'ROLE_FORBIDDEN'}}};
    return{data:item()};
  });
  assert.equal((await cart.addToCart(1)).stale,true);
  assert.deepEqual(cart.items,[]);
  assert.equal(cart.busy,false);
});
test('a late GET cannot undo a completed quantity change',async()=>{
  let done;
  const cart=setup((method)=>method==='GET'?new Promise(resolve=>{done=resolve;}):Promise.resolve({data:item(1,20,{quantity:5})}));
  cart.items=[item()];const read=cart.fetchCart(true);
  await cart.updateQuantity(1,5);
  done({data:{items:[item()],total:1}});await read;
  assert.equal(cart.items[0].quantity,5);
});

test('a late GET cannot restore a deleted item or its selection',async()=>{
  let done;
  const cart=setup(method=>method==='GET'?new Promise(resolve=>{done=resolve;}):Promise.resolve({}));
  cart.items=[item()];cart.toggleItem(1);
  const read=cart.fetchCart(true);
  assert.equal((await cart.removeItem(1)).success,true);
  done({data:{items:[item()],total:1}});await read;
  assert.deepEqual(cart.items,[]);
  assert.deepEqual(cart.selectedIds,[]);
  assert.equal(cart.selectedSeller,null);
});

test('quantity response prunes selection when the product is no longer eligible',async()=>{
  const cart=setup(async()=>({data:item(1,20,{checkout_eligible:false})}));
  cart.items=[item()];cart.toggleItem(1);
  await cart.updateQuantity(1,3);
  assert.deepEqual(cart.selectedIds,[]);
  assert.equal(cart.selectedSeller,null);
});

test('product route reuse reloads the product and ignores old add and detail responses',async()=>{
  const page=await readFile(new URL('../src/views/ProductDetail.vue',import.meta.url),'utf8');
  const script=page.match(/<script setup>([\s\S]*?)<\/script>/)[1].replace(/^import .*;\r?\n/gm,'');
  const route=reactive({params:{id:'1'}});
  const auth=reactive({identityEpoch:0,isLoggedIn:true,user:{user_id:7,role_id:3}});
  const details=new Map();let mounted,unmount,finishAdd,confirmations=0;
  const scope=effectScope();
  const view=scope.run(()=>new Function('ref','computed','watch','onMounted','onBeforeUnmount',
    'useRoute','useRouter','useCartStore','useAuthStore','api','productImageSource','alert','confirm',
    script+'\nreturn {product,qty,cartLoading,handleAddToCart};')(
      ref,computed,watch,callback=>{mounted=callback;},callback=>{unmount=callback;},
      ()=>route,()=>({push:()=>assert.fail('old page must not navigate'),back:()=>{}}),
      ()=>({addToCart:()=>new Promise(resolve=>{finishAdd=resolve;})}),()=>auth,
      {get:path=>new Promise(resolve=>{details.set(path,resolve);})},()=>'',
      ()=>assert.fail('old page must not alert'),()=>{confirmations++;return false;}));
  const flush=async()=>{await Promise.resolve();await nextTick();};
  try {
    const loaded=mounted();
    details.get('/products/1')({data:item().product});await loaded;
    const adding=view.handleAddToCart();assert.equal(view.cartLoading.value,true);
    route.params.id='2';await nextTick();
    assert.equal(view.product.value,null);assert.equal(view.cartLoading.value,false);
    details.get('/products/2')({data:{...item(2).product,stock:0}});await flush();
    assert.equal(view.product.value.product_id,2);assert.equal(view.qty.value,0);
    finishAdd({success:true});await adding;
    assert.equal(confirmations,0);
    route.params.id='3';await nextTick();
    assert.equal(view.qty.value,1);
    route.params.id='4';await nextTick();
    details.get('/products/4')({data:item(4).product});await flush();
    details.get('/products/3')({data:item(3).product});await flush();
    assert.equal(view.product.value.product_id,4);
    unmount();
  } finally {scope.stop();}
});
test('logout or identity change discards successful old mutations',async()=>{
  let done;
  const cart=setup(()=>new Promise(resolve=>{done=resolve;}));
  cart.items=[item()];cart.toggleItem(1);
  const pending=cart.updateQuantity(1,5);
  globalThis.cartFixture.auth.identityEpoch++;
  cart.$reset();
  done({data:item(1,20,{quantity:5})});
  assert.equal((await pending).stale,true);
  assert.deepEqual(cart.items,[]);assert.deepEqual(cart.selectedIds,[]);
});
test('Refresh failure clears cart and late 401 cannot restore state',async()=>{
  const cart=setup(async()=>{
    globalThis.cartFixture.auth.isLoggedIn=false;
    cart.$reset();
    throw {response:{status:401}};
  });
  cart.items=[item()];cart.selectSeller(20);
  await cart.fetchCart(true);
  assert.deepEqual(cart.items,[]);assert.deepEqual(cart.selectedIds,[]);
});
test('decimal preview uses integer cents even for large quantities',()=>{
  assert.equal(cartAmount([item(1,20,{quantity:3,product:{price:'0.10'}})]),'0.30');
  assert.equal(cartAmount([item(1,20,{quantity:2147483647,product:{price:'99999999.99'}})]),'214748364678525163.53');
});
test('cart page delegates Phase 3 checkout without reintroducing the obsolete direct order flow',async()=>{
  const page=await readFile(new URL('../src/views/Cart.vue',import.meta.url),'utf8');
  assert.doesNotMatch(page,/api\.post\(['"]\/orders|crypto\.randomUUID/);
  assert.match(page,/useCheckout/);
  assert.match(page,/checkout\.start/);
  const navbar=await readFile(new URL('../src/components/Navbar.vue',import.meta.url),'utf8');
  assert.match(navbar,/\[2, 3\]\.includes\(authStore\.user\?\.role_id\)/);
  const detail=await readFile(new URL('../src/views/ProductDetail.vue',import.meta.url),'utf8');
  assert.match(detail,/<template v-if="auth.isLoggedIn && \[2,3\]\.includes\(auth.user\?\.role_id\)">/);
  assert.match(detail,/product.value.owner_id !== auth.user.user_id/);
});
