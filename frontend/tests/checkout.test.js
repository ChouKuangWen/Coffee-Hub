import test from 'node:test';
import assert from 'node:assert/strict';
import { reactive } from 'vue';
import axios, { AxiosError } from 'axios';
import { readFile } from 'node:fs/promises';
import { useCheckout } from '../src/composables/useCheckout.js';
import { checkoutStorageKey, clearCheckoutKeys } from '../src/utils/checkoutAttempt.js';
import { cartEligible } from '../src/utils/cart.js';

const savedKey='00000000-0000-4000-8000-000000000001';
const item=(id=1,owner=20)=>({cart_item_id:id,quantity:2,checkout_eligible:true,
  product:{owner_id:owner,name:'test bean',price:'1.00',stock:10,is_active:true}});
function memoryStorage() {
  const map=new Map();
  return {get length(){return map.size;},key:i=>[...map.keys()][i],getItem:key=>map.get(key)??null,
    setItem:(key,value)=>map.set(key,String(value)),removeItem:key=>map.delete(key),map};
}
function fixture(t,respond=()=>({status:201,data:{order_id:100,status:'待出貨',total:'3.00',currency:'TWD',replayed:false,
  recipient:{name:'must not retain'},items:[{order_item_id:1,product_name:'test bean',price:'1.50',quantity:2,subtotal:'3.00'}]}})) {
  const storage=memoryStorage(),calls=[];let uuids=0,refreshes=0;
  const auth=reactive({isLoggedIn:true,identityEpoch:0,user:{user_id:7,role_id:3},
    setLoginStatus(status,user){
      if(this.user?.user_id!==user?.user_id||this.user?.role_id!==user?.role_id)this.identityEpoch++;
      this.isLoggedIn=status;this.user=user;
    },clearSession(){this.identityEpoch++;this.isLoggedIn=false;this.user=null;clearCheckoutKeys(null,storage);}});
  const cart=reactive({items:[item(),item(2,21)],selectedIds:[1],busy:false,loading:false,
    get selectedItems(){return this.items.filter(row=>this.selectedIds.includes(row.cart_item_id));},
    eligible(row){return cartEligible(row,auth.user?.user_id);},
    async fetchCart(){refreshes++;return true;}});
  const api=axios.create({adapter:async config=>{
    const body=config.data?JSON.parse(config.data):undefined;calls.push({method:config.method,url:config.url,body});
    const reply=config.url==='/auth/me'?{status:200,data:{...auth.user}}:await respond(config,body);
    const response={headers:{},config,...reply};
    if(response.status>=400)throw new AxiosError('safe transport failure','ERR_BAD_RESPONSE',config,null,response);
    return response;
  }});
  const checkout=useCheckout(api,auth,cart,{storage,uuid:()=>{uuids++;return savedKey;}});
  checkout.recipient.value={name:' Fictional recipient ',phone:' extension 123 ',address:' Fictional address '};
  t.after(checkout.dispose);
  return {checkout,api,auth,cart,storage,calls,get uuids(){return uuids;},get refreshes(){return refreshes;}};
}
const posts=f=>f.calls.filter(call=>call.method==='post');
const failure=(code,status=409)=>({status,data:{code}});

for(const replayed of [false,true])test(`checkout ${replayed?'200 replay':'201 creation'} displays server totals and refreshes without cart writes`,async t=>{
  const f=fixture(t,()=>({status:replayed?200:201,data:{order_id:100,status:'待出貨',total:'3.00',currency:'TWD',replayed,
    recipient:{name:'private'},items:[{order_item_id:1,product_name:'test bean',price:'1.50',quantity:2,subtotal:'3.00'}]}}));
  await f.checkout.start();
  assert.equal(f.checkout.phase.value,'success');assert.equal(f.checkout.result.value.total,'3.00');
  assert.equal(f.checkout.result.value.replayed,replayed);assert.equal(f.checkout.key.value,null);
  assert.equal(f.storage.length,0);assert.equal(f.refreshes,2);
  assert.deepEqual(posts(f)[0].body,{checkout_key:savedKey,items:[{cart_item_id:1,quantity:2}],
    recipient:{name:'Fictional recipient',phone:'extension 123',address:'Fictional address'}});
  assert.ok(!('recipient'in f.checkout.result.value));assert.equal(f.checkout.recipient.value.name,'');
  assert.equal(f.cart.items[1].cart_item_id,2);assert.equal(posts(f).length,1);
});

for(const [field,value]of [['name',' '],['phone',''],['address',' '],['name','x'.repeat(51)],['phone','x'.repeat(21)],['address','x'.repeat(256)]])
test(`recipient validation rejects ${field} length ${value.length}`,async t=>{
  const f=fixture(t);f.checkout.recipient.value[field]=value;await f.checkout.start();
  assert.equal(posts(f).length,0);assert.ok(f.checkout.message.value);
});

test('invalid, self and mixed Seller selections never POST',async t=>{
  for(const mode of ['mixed','self','inactive','ineligible']){
    const f=fixture(t);if(mode==='mixed')f.cart.selectedIds=[1,2];
    else if(mode==='self')f.cart.items[0].product.owner_id=7;
    else if(mode==='inactive')f.cart.items[0].product.is_active=false;
    else f.cart.items[0].checkout_eligible=false;
    await f.checkout.start();assert.equal(posts(f).length,0);
  }
});
test('Admin cannot initialize or submit checkout',async t=>{
  const f=fixture(t);f.auth.user.role_id=1;await f.checkout.initialize();await f.checkout.start();
  assert.equal(f.calls.length,0);
});
test('changed quantity or price after fresh cart GET requires another confirmation',async t=>{
  const f=fixture(t);f.cart.fetchCart=async()=>{f.cart.items[0].quantity=3;return true;};
  await f.checkout.start();assert.equal(posts(f).length,0);assert.match(f.checkout.message.value,/重新確認/);
});
test('duplicates while POST pending send one fixed payload and store only the UUID',async t=>{
  let resolve;const f=fixture(t,()=>new Promise(done=>{resolve=done;}));
  const first=f.checkout.start();while(!resolve)await new Promise(done=>setTimeout(done,0));
  await f.checkout.start();assert.equal(posts(f).length,1);assert.equal(f.uuids,1);
  assert.deepEqual([...f.storage.map.values()],[savedKey]);
  assert.equal([...f.storage.map.keys()][0],checkoutStorageKey(f.auth.user));
  resolve(failure('TRANSACTION_RETRY',503));await first;
});
for(const code of ['CART_CHANGED','INSUFFICIENT_STOCK','MIXED_SELLER_CHECKOUT','SELF_PURCHASE_FORBIDDEN','INVALID_INPUT'])
test(`${code} refreshes cart and requires user correction`,async t=>{
  const f=fixture(t,()=>failure(code,code==='SELF_PURCHASE_FORBIDDEN'?403:code==='INVALID_INPUT'?422:409));
  await f.checkout.start();assert.equal(f.checkout.phase.value,'rejected');assert.equal(f.checkout.key.value,null);
  assert.equal(f.refreshes,2);assert.equal(posts(f).length,1);
});
test('TRANSACTION_RETRY allows only explicit original-payload retry',async t=>{
  const f=fixture(t,()=>failure('TRANSACTION_RETRY',503));await f.checkout.start();
  assert.equal(f.checkout.canRetry.value,true);f.checkout.recipient.value.name='changed in memory';f.cart.items[0].quantity=9;
  await f.checkout.retry();assert.equal(posts(f).length,2);assert.deepEqual(posts(f)[0].body,posts(f)[1].body);
  assert.equal(f.uuids,1);
});
for(const mode of ['unknown','timeout','disconnect','conflict'])test(`${mode} preserves key and never silently creates another attempt`,async t=>{
  const f=fixture(t,()=>{
    if(mode==='timeout'||mode==='disconnect')throw new AxiosError('network unavailable',mode==='timeout'?'ECONNABORTED':'ERR_NETWORK');
    return failure(mode==='conflict'?'IDEMPOTENCY_CONFLICT':'CHECKOUT_RESULT_UNKNOWN',mode==='conflict'?409:503);
  });
  await f.checkout.start();await f.checkout.start();await f.checkout.retry();
  assert.equal(f.checkout.phase.value,'unknown');assert.equal(posts(f).length,1);assert.equal(f.checkout.key.value,savedKey);
  assert.deepEqual([...f.storage.map.values()],[savedKey]);assert.equal(f.uuids,1);
});
for(const status of [200,404,503])test(`refresh recovery uses only API-31 (${status}) and cannot reconstruct payload`,async t=>{
  const f=fixture(t,()=>status===200?{status,data:{checkout_key:savedKey,order:{order_id:100,status:'待出貨',total:'3.00',currency:'TWD'}}}
    :failure(status===404?'CHECKOUT_RESULT_NOT_FOUND':'CHECKOUT_RESULT_UNKNOWN',status));
  f.storage.setItem(checkoutStorageKey(f.auth.user),savedKey);await f.checkout.initialize();
  assert.equal(posts(f).length,0);assert.ok(f.calls.some(call=>call.url==='/orders/checkout-result/'+savedKey));
  assert.equal(f.checkout.canRetry.value,false);assert.equal(f.checkout.recipient.value.name,'');
  if(status===200){assert.equal(f.checkout.phase.value,'success');assert.equal(f.checkout.summaryOnly.value,true);assert.equal(f.storage.length,0);}
  else{assert.equal(f.checkout.key.value,savedKey);await f.checkout.lookup();assert.equal(posts(f).length,0);}
});
test('404 after an unknown POST may retry only retained original content, never a new key',async t=>{
  const f=fixture(t,config=>failure(config.method==='get'?'CHECKOUT_RESULT_NOT_FOUND':'CHECKOUT_RESULT_UNKNOWN',config.method==='get'?404:503));
  await f.checkout.start();await f.checkout.lookup();assert.equal(f.checkout.phase.value,'unconfirmed');
  await f.checkout.retry();assert.equal(f.uuids,1);assert.deepEqual(posts(f)[0].body,posts(f)[1].body);
});
test('late POST result cannot restore sensitive state after logout or a new identity',async t=>{
  for(const logout of [true,false]){
    let done;const f=fixture(t,()=>new Promise(resolve=>{done=resolve;}));
    const pending=f.checkout.start();while(!done)await new Promise(resolve=>setTimeout(resolve,0));
    if(logout)f.auth.clearSession();else f.auth.setLoginStatus(true,{user_id:8,role_id:3});
    done({status:201,data:{order_id:100,status:'待出貨',total:'3.00',currency:'TWD'}});await pending;
    assert.equal(f.checkout.result.value,null);assert.equal(f.checkout.recipient.value.name,'');assert.equal(f.storage.length,0);
  }
});
test('pagehide/disposal forgets recipient and payload but preserves unresolved key for lookup',async t=>{
  const f=fixture(t,()=>failure('CHECKOUT_RESULT_UNKNOWN',503));await f.checkout.start();f.checkout.suspend();
  assert.equal(f.checkout.recipient.value.name,'');assert.deepEqual([...f.storage.map.values()],[savedKey]);
  await f.checkout.initialize();assert.equal(posts(f).length,1);assert.equal(f.checkout.canRetry.value,false);
});
test('storage denied blocks submission before POST',async t=>{
  const f=fixture(t);f.storage.setItem=()=>{throw new Error('disabled');};await f.checkout.start();
  assert.equal(posts(f).length,0);assert.equal(f.checkout.key.value,null);
});
test('cart reload failure never changes confirmed order success into unknown',async t=>{
  const f=fixture(t);let reads=0;f.cart.fetchCart=async()=>{if(++reads===2)throw new Error('network');return true;};
  await f.checkout.start();assert.equal(f.checkout.phase.value,'success');assert.equal(f.checkout.key.value,null);
  assert.match(f.checkout.message.value,/尚未重新載入/);
});
test('unexpected success body cannot erase the only recovery key',async t=>{
  const f=fixture(t,()=>({status:200,data:'unexpected proxy response'}));await f.checkout.start();
  assert.equal(f.checkout.phase.value,'unknown');assert.equal(f.checkout.result.value,null);
  assert.equal(f.checkout.key.value,savedKey);assert.deepEqual([...f.storage.map.values()],[savedKey]);
});
test('lookup result for a different key is not treated as confirmed success',async t=>{
  const f=fixture(t,()=>({status:200,data:{checkout_key:'00000000-0000-4000-8000-000000000099',
    order:{order_id:100,status:'待出貨',total:'3.00',currency:'TWD'}}}));
  f.storage.setItem(checkoutStorageKey(f.auth.user),savedKey);await f.checkout.initialize();
  assert.equal(f.checkout.phase.value,'unknown');assert.equal(f.checkout.result.value,null);assert.equal(f.checkout.key.value,savedKey);
});
test('a late lookup after identity switch cannot display another buyers summary',async t=>{
  let done;const f=fixture(t,()=>new Promise(resolve=>{done=resolve;}));
  f.storage.setItem(checkoutStorageKey(f.auth.user),savedKey);const pending=f.checkout.initialize();
  while(!done)await new Promise(resolve=>setTimeout(resolve,0));
  f.auth.setLoginStatus(true,{user_id:8,role_id:3});
  done({status:200,data:{checkout_key:savedKey,order:{order_id:100,status:'待出貨',total:'3.00',currency:'TWD'}}});
  await pending;assert.equal(f.checkout.result.value,null);assert.equal(f.checkout.key.value,null);
});
test('identity-scoped cleanup preserves only a verified buyer key and unrelated storage',()=>{
  const storage=memoryStorage();storage.setItem('other','keep');storage.setItem('coffeehub.checkout.7.3',savedKey);
  storage.setItem('coffeehub.checkout.8.2',savedKey);clearCheckoutKeys('coffeehub.checkout.7.3',storage);
  assert.equal(storage.getItem('other'),'keep');assert.equal(storage.getItem('coffeehub.checkout.8.2'),null);
  clearCheckoutKeys(null,storage);assert.equal(storage.length,1);
});
test('cart view clears BFCache memory, disposes listeners and renders explicit retry/query controls',async()=>{
  const page=await readFile(new URL('../src/views/Cart.vue',import.meta.url),'utf8');
  assert.match(page,/checkout\.dispose\(\)/);assert.match(page,/removeEventListener\('pagehide'/);
  assert.match(page,/event\.persisted/);assert.match(page,/checkout\.lookup/);assert.match(page,/checkout\.retry/);
  assert.doesNotMatch(page,/localStorage|console\./);
});
