from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4
import pytest
from sqlalchemy.exc import IntegrityError, OperationalError
from tests.unit.test_account_permissions import context, isolated_app


def payload():
    return {'checkout_key':str(uuid4()),'items':[{'cart_item_id':12,'quantity':2}],
            'recipient':{'name':' Test Recipient ','phone':' 00-123 ','address':' Fictional address '}}


@pytest.fixture
def checkout(context, monkeypatch):
    from app.services import order_service as service
    from app.models import Users, Orders, OrderItems, Products, CartItem, OrderCancellation, StockMovement
    monkeypatch.setattr(service.settings,'APP_ENV','test',raising=False)
    monkeypatch.setattr(service.settings,'ENABLE_SIMULATED_CHECKOUT',True,raising=False)
    monkeypatch.setattr(service.settings,'CHECKOUT_HMAC_ACTIVE_VERSION','canonical-v1:key-01',raising=False)
    monkeypatch.setattr(service.settings,'CHECKOUT_HMAC_KEYS',{'canonical-v1:key-01':'test-only-checkout-key-material-123456'},raising=False)
    actor=context.user
    seller=SimpleNamespace(user_id=8,role_id=2,is_active=True)
    product=SimpleNamespace(product_id=40,owner_id=8,is_active=True,stock=10,price=Decimal('0.10'),name='bean')
    cart=SimpleNamespace(cart_item_id=12,user_id=7,product_id=40,quantity=2)
    state=SimpleNamespace(service=service,context=context,seller=seller,products=[product],cart=[cart],
        existing=None,lines=[],added=[],pending=None)
    def execute(query):
        entity=query.column_descriptions[0]['entity'];result=Mock()
        if entity is Users:
            result.scalar_one_or_none.return_value=actor
            result.scalars.return_value.first.return_value=actor
            result.scalars.return_value.all.return_value=[actor,seller,SimpleNamespace(user_id=9,role_id=2,is_active=True)]
        elif entity is Products:
            result.scalars.return_value.all.return_value=([p.owner_id for p in state.products]
                if query.column_descriptions[0]['name']=='owner_id' else state.products)
        elif entity is CartItem:result.scalars.return_value.all.return_value=state.cart
        elif entity is Orders:result.scalar_one_or_none.return_value=state.existing
        elif entity is OrderItems:result.scalars.return_value.all.return_value=state.lines
        elif entity is OrderCancellation:result.scalar_one_or_none.return_value=state.pending
        else:raise AssertionError(str(query))
        return result
    def add(obj):
        state.added.append(obj)
        if isinstance(obj,Orders):obj.order_id=100
        if isinstance(obj,OrderItems):
            obj.order_item_id=200+len(state.lines);state.lines.append(obj)
    context.db.execute.side_effect=execute
    context.db.add.side_effect=add
    context.db.delete=AsyncMock()
    monkeypatch.setattr(service,'record_required_action',AsyncMock())
    return state


def test_checkout_contract_and_atomic_work(checkout):
    from app.models import Orders, StockMovement
    c=checkout.context;r=c.client.post('/orders/',json=payload())
    assert r.status_code==201,r.text
    data=r.json();assert data['total']=='0.20' and data['replayed'] is False
    assert data['buyer_username']==c.user.username and data['seller_id']==8
    assert data['recipient']=={'name':'Test Recipient','phone':'00-123','address':'Fictional address'}
    assert data['items'][0]['subtotal']=='0.20'
    assert not {'user_id','checkout_fingerprint','checkout_fingerprint_version'}&set(data)
    order=next(o for o in checkout.added if isinstance(o,Orders))
    movement=next(o for o in checkout.added if isinstance(o,StockMovement))
    assert movement.kind=='DEDUCT' and movement.quantity==2 and movement.order_item_id==200
    assert len(order.checkout_fingerprint)==64 and order.checkout_fingerprint_version=='canonical-v1:key-01'
    assert checkout.products[0].stock==8
    c.db.commit.assert_awaited_once();c.db.delete.assert_awaited_once_with(checkout.cart[0])
    audit=checkout.service.record_required_action.call_args.kwargs
    assert not {'name','phone','address','recipient'}&set(audit['after_data'])


@pytest.mark.parametrize('invalid',['recipient','empty','long','null','extra','duplicate','quantity','bool','items','uuid','identity'])
def test_checkout_rejects_invalid_payload(checkout,invalid):
    body=payload()
    if invalid=='recipient':del body['recipient']
    elif invalid=='empty':body['recipient']['name']='  '
    elif invalid=='long':body['recipient']['phone']='x'*21
    elif invalid=='null':body['recipient']['address']=None
    elif invalid=='extra':body['recipient']['user_id']=99
    elif invalid=='duplicate':body['items']*=2
    elif invalid=='quantity':body['items'][0]['quantity']=0
    elif invalid=='bool':body['items'][0]['quantity']=True
    elif invalid=='items':body['items']=[]
    elif invalid=='uuid':body['checkout_key']='invalid'
    else:body['seller_id']=8
    r=checkout.context.client.post('/orders/',json=body)
    assert r.status_code==422 and r.json()['code']=='INVALID_INPUT'
    checkout.context.db.commit.assert_not_awaited()


@pytest.mark.parametrize('change,code,status',[('self','SELF_PURCHASE_FORBIDDEN',403),('mixed','MIXED_SELLER_CHECKOUT',409),
    ('missing','CART_CHANGED',409),('quantity','CART_CHANGED',409),('inactive','CART_CHANGED',409),
    ('seller','CART_CHANGED',409),('stock','INSUFFICIENT_STOCK',409)])
def test_checkout_locked_business_validation(checkout,change,code,status):
    if change=='self':checkout.products[0].owner_id=7
    elif change=='mixed':
        checkout.products.append(SimpleNamespace(product_id=41,owner_id=9,is_active=True,stock=5,price=Decimal('1.00')))
        checkout.cart.append(SimpleNamespace(cart_item_id=13,product_id=41,quantity=1))
    elif change=='missing':checkout.cart=[]
    elif change=='quantity':checkout.cart[0].quantity=1
    elif change=='inactive':checkout.products[0].is_active=False
    elif change=='seller':checkout.seller.is_active=False
    else:checkout.products[0].stock=1
    body=payload()
    if change=='mixed':body['items'].append({'cart_item_id':13,'quantity':1})
    r=checkout.context.client.post('/orders/',json=body)
    assert r.status_code==status and r.json()['code']==code,r.text
    checkout.context.db.commit.assert_not_awaited();checkout.context.db.rollback.assert_awaited()


def test_content_code_canonicalization_rotation_and_conflict(checkout):
    from app.core.checkout_fingerprint import content_code
    from app.schemas.orders import OrderCreate
    from app.services.order_service import _verify_checkout_content
    body=payload();first=OrderCreate(**body);v='canonical-v1:key-01'
    second=OrderCreate(**{**body,'recipient':{'name':'Test Recipient','phone':'00-123','address':'Fictional address'}})
    digest=content_code(first,v);assert digest==content_code(second,v)
    row=SimpleNamespace(checkout_fingerprint=digest,checkout_fingerprint_version=v)
    checkout.service.settings.CHECKOUT_HMAC_KEYS['canonical-v1:key-02']='different-test-only-checkout-key-material'
    checkout.service.settings.CHECKOUT_HMAC_ACTIVE_VERSION='canonical-v1:key-02'
    _verify_checkout_content(row,first)
    second.recipient.address='different'
    with pytest.raises(Exception) as e:_verify_checkout_content(row,second)
    assert e.value.status_code==409
    row.checkout_fingerprint_version=None
    with pytest.raises(Exception) as e:_verify_checkout_content(row,first)
    assert e.value.status_code==409


@pytest.mark.parametrize('failure,code,status',[('audit','CHECKOUT_FAILED',500),('deadlock','TRANSACTION_RETRY',503),
    ('timeout','TRANSACTION_RETRY',503),('commit','CHECKOUT_RESULT_UNKNOWN',503),('unique','CHECKOUT_RESULT_UNKNOWN',503),
    ('other_unique','CHECKOUT_FAILED',500)])
def test_checkout_failures_never_claim_success_or_retry(checkout,monkeypatch,failure,code,status):
    c=checkout.context;s=checkout.service
    if failure=='audit':s.record_required_action.side_effect=RuntimeError('private recipient must not leak')
    elif failure in ('deadlock','timeout'):
        c.db.flush.side_effect=OperationalError('private sql',{},Exception(1213 if failure=='deadlock' else 1205,'private'))
    elif failure=='commit':c.db.commit.side_effect=OSError('connection lost')
    else:c.db.flush.side_effect=IntegrityError('sql',{},Exception(1062,"Duplicate entry for key 'orders.uq_orders_checkout'" if failure=='unique' else 'other_index'))
    recover=AsyncMock(side_effect=s.checkout_error(503,'CHECKOUT_RESULT_UNKNOWN','Result unknown'))
    monkeypatch.setattr(s,'_recover_checkout',recover)
    r=c.client.post('/orders/',json=payload())
    assert r.status_code==status and r.json()['code']==code,r.text
    assert 'private' not in r.text
    c.db.rollback.assert_awaited_once()
    assert recover.await_count==(1 if failure in ('commit','unique') else 0)
    assert c.db.commit.await_count <= 1


def test_checkout_result_is_buyer_only_summary_and_never_mutates(checkout):
    c=checkout.context
    checkout.existing=SimpleNamespace(order_id=100,user_id=7,status='待出貨',created_at=datetime(2026,12,20),
        buyer_username='saved-name',total=Decimal('0.20'),seller_id=8,checkout_fingerprint_version='canonical-v1:key-01',
        stock_deducted=True,stock_returned_at=None)
    key=str(uuid4());r=c.client.get('/orders/checkout-result/'+key)
    assert r.status_code==200 and r.json()['order']['buyer_username']=='saved-name',r.text
    assert 'recipient'not in str(r.json()) and r.json()['order']['total']=='0.20'
    c.db.commit.assert_not_awaited();c.db.add.assert_not_called();c.db.delete.assert_not_awaited()
    checkout.existing=None
    r=c.client.get('/orders/checkout-result/'+key)
    assert r.status_code==404 and r.json()['code']=='CHECKOUT_RESULT_NOT_FOUND'
    assert c.client.get('/orders/checkout-result/not-uuid').status_code==422


def test_simulation_gate_and_cookie_csrf_are_preserved(checkout):
    c=checkout.context;s=checkout.service
    s.settings.APP_ENV='production'
    assert c.client.post('/orders/',json=payload()).status_code==403
    s.settings.APP_ENV='test';s.settings.ENABLE_SIMULATED_CHECKOUT=False
    assert c.client.post('/orders/',json=payload()).status_code==403
    s.settings.ENABLE_SIMULATED_CHECKOUT=True
    c.client.event_hooks['request']=[];c.client.headers.pop('X-CSRF-Token',None)
    assert c.client.post('/orders/',json=payload()).json()['code']=='CSRF_REJECTED'
    c.client.cookies.clear();assert c.client.get('/orders/checkout-result/'+str(uuid4())).status_code==401


def test_admin_is_rejected_by_both_checkout_routes(checkout):
    c=checkout.context;c.user.role_id=1
    token,_=c.env.token.create_access_token({'user_id':7,'role_id':1,'session_id':'test-session'})
    c.client.cookies.set('access_token',token)
    assert c.client.post('/orders/',json=payload()).json()['code']=='ROLE_FORBIDDEN'
    assert c.client.get('/orders/checkout-result/'+str(uuid4())).status_code==403
    c.db.commit.assert_not_awaited()


def test_missing_hmac_configuration_fails_closed(checkout):
    checkout.service.settings.CHECKOUT_HMAC_KEYS={}
    response=checkout.context.client.post('/orders/',json=payload())
    assert response.status_code==503 and response.json()['code']=='CHECKOUT_RESULT_UNKNOWN'
    checkout.context.db.commit.assert_not_awaited()


def test_unconfirmed_rollback_returns_unknown_instead_of_claiming_failure(checkout):
    c=checkout.context
    checkout.service.record_required_action.side_effect=RuntimeError('audit failure')
    c.db.rollback.side_effect=OSError('connection unavailable')
    c.db.invalidate=AsyncMock()
    response=c.client.post('/orders/',json=payload())
    assert response.status_code==503 and response.json()['code']=='CHECKOUT_RESULT_UNKNOWN'
    c.db.invalidate.assert_awaited_once();c.db.commit.assert_not_awaited()


@pytest.mark.parametrize('route',['create','lookup'])
def test_database_failure_during_authentication_is_safe_unknown(checkout,route):
    c=checkout.context
    c.db.execute.side_effect=OperationalError('private SQL',{},Exception(2003,'private host'))
    response=(c.client.post('/orders/',json=payload())if route=='create'else
        c.client.get('/orders/checkout-result/'+str(uuid4())))
    assert response.status_code==503 and response.json()['code']=='CHECKOUT_RESULT_UNKNOWN'
    assert 'private'not in response.text
    c.db.rollback.assert_awaited()


def test_content_code_sorts_items_and_preserves_internal_spaces(checkout):
    from app.core.checkout_fingerprint import content_code
    from app.schemas.orders import OrderCreate
    body=payload();body['items'].append({'cart_item_id':11,'quantity':1})
    version='canonical-v1:key-01'
    digest=content_code(OrderCreate(**body),version)
    body['items'].reverse()
    assert content_code(OrderCreate(**body),version)==digest
    body['recipient']['name']='Test  Recipient'
    assert content_code(OrderCreate(**body),version)!=digest


def test_replay_returns_original_and_never_restores_expired_receipt(checkout):
    from app.models import Orders,OrderItems
    c=checkout.context;body=payload()
    first=c.client.post('/orders/',json=body);assert first.status_code==201
    row=next(obj for obj in checkout.added if isinstance(obj,Orders))
    checkout.existing=row;row.recipient_hold=False;row.recipient_hold_ref=None
    c.db.commit.reset_mock();c.db.add.reset_mock();c.db.delete.reset_mock()
    again=c.client.post('/orders/',json=body)
    assert again.status_code==200 and again.json()['replayed'] is True
    assert again.json()['order_id']==first.json()['order_id']
    row.status='已完成';row.terminal_at=datetime(2020,1,1)
    expired=c.client.post('/orders/',json=body)
    assert expired.status_code==200 and expired.json()['recipient_state']=='expired'
    assert expired.json()['recipient']is None
    c.db.commit.assert_not_awaited();c.db.add.assert_not_called();c.db.delete.assert_not_called()
