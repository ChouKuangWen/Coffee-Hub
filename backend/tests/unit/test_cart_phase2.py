from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock

import pytest
from tests.unit.test_account_permissions import isolated_app, context


@pytest.fixture
def cart(context):
    from app.models.users import Users
    from app.models.products import Products
    from app.models.cart_item import CartItem
    product = SimpleNamespace(product_id=40, owner_id=8, name='bean', price=Decimal('12.50'),
                              stock=10, is_active=True, main_image='/media/test.png')
    item = SimpleNamespace(cart_item_id=12,user_id=7,product_id=40,quantity=2,product=product)
    state = SimpleNamespace(context=context,product=product,item=item,exists=True)
    context.result.scalar_one_or_none.return_value = context.user
    def execute(query):
        entity = query.column_descriptions[0]['entity']
        if entity is Users:
            return context.result
        result = Mock()
        if entity is Products:
            result.scalar_one_or_none.return_value = state.product
            result.scalars.return_value.all.return_value = [state.product] if state.product else []
        elif entity is CartItem:
            result.scalar_one_or_none.return_value = state.item if state.exists else None
            result.scalars.return_value.all.return_value = [state.item] if state.exists else []
        else:
            raise AssertionError(str(query))
        return result
    context.db.execute.side_effect = execute
    context.db.delete = AsyncMock()
    async def flush():
        if context.db.add.called:
            context.db.add.call_args.args[0].cart_item_id = 13
    context.db.flush.side_effect = flush
    return state


def sign_in(context, role):
    context.user.role_id=role
    token,_=context.env.token.create_access_token({'user_id':7,'role_id':role,'session_id':'test-session'})
    context.client.cookies.clear()
    context.client.cookies.set('access_token',token)


def test_get_cart_safe_dto_and_invalid_items_are_not_deleted(cart):
    c=cart.context
    cart.product.is_active=False
    data=c.client.get('/cart').json()
    assert data['total']==1 and data['items'][0]['checkout_eligible'] is False
    assert data['items'][0]['ineligible_code'] is None
    assert data['items'][0]['product']['main_image'] is None
    assert set(data['items'][0])=={'cart_item_id','product_id','quantity','product','checkout_eligible','ineligible_code'}
    assert data['items'][0]['product']['price']=='12.50'
    c.db.delete.assert_not_awaited()
    c.env.token.verify_session.assert_awaited_with(c.db,{'sid':'test-session','sub':'7'},for_update=True)


@pytest.mark.parametrize('invalid',['self','stock','quantity','price'])
def test_get_cart_never_marks_invalid_legacy_items_eligible(cart,invalid):
    if invalid=='self':cart.product.owner_id=7
    elif invalid=='stock':cart.product.stock=1
    elif invalid=='quantity':cart.item.quantity=0
    else:cart.product.price=Decimal('0.00')
    response=cart.context.client.get('/cart')
    assert response.status_code==200
    assert response.json()['items'][0]['checkout_eligible'] is False
    assert response.json()['items'][0]['ineligible_code'] is None
    cart.context.db.delete.assert_not_awaited()


def test_missing_product_is_not_fabricated_and_its_cart_item_remains_removable(cart):
    cart.product=None
    response=cart.context.client.get('/cart')
    assert response.status_code==503
    assert 'items' not in response.json()
    cart.context.db.delete.assert_not_awaited()
    response=cart.context.client.delete('/cart/12')
    assert response.status_code==204 and not response.content
    cart.context.db.delete.assert_awaited_once_with(cart.item)


@pytest.mark.parametrize('role',[2,3])
def test_buyer_adds_accumulated_quantity_without_stock_change(cart,role):
    sign_in(cart.context,role)
    response=cart.context.client.post('/cart',json={'product_id':40,'quantity':3})
    assert response.status_code==201 and response.json()['quantity']==5
    assert response.json()['checkout_eligible'] is True
    assert cart.product.stock==10


def test_new_product_item_and_default_quantity_are_preserved(cart):
    cart.exists=False
    response=cart.context.client.post('/cart',json={'product_id':40})
    assert response.status_code==201 and response.json()['quantity']==1
    assert cart.context.db.add.call_args.args[0].user_id==7


@pytest.mark.parametrize('method,path,body', [('GET','/cart',None),('POST','/cart',{'product_id':40}),
    ('PATCH','/cart/12',{'quantity':1}),('DELETE','/cart/12',None)])
def test_admin_cannot_use_any_cart_operation(cart,method,path,body):
    sign_in(cart.context,1)
    response=cart.context.client.request(method,path,json=body)
    assert response.status_code==403 and response.json()['code']=='ROLE_FORBIDDEN'
    cart.context.db.commit.assert_not_awaited()


@pytest.mark.parametrize('change,status,code',[('self',403,'SELF_PURCHASE_FORBIDDEN'),
    ('inactive',404,'RESOURCE_NOT_FOUND'),('missing',404,'RESOURCE_NOT_FOUND'),
    ('stock',409,'INSUFFICIENT_STOCK')])
def test_cart_write_revalidates_product(cart,change,status,code):
    if change=='self':cart.product.owner_id=7;sign_in(cart.context,2)
    elif change=='inactive':cart.product.is_active=False
    elif change=='missing':cart.product=None
    else:cart.product.stock=1
    response=cart.context.client.patch('/cart/12',json={'quantity':3})
    assert response.status_code==status and response.json()['code']==code
    assert cart.item.quantity==2
    cart.context.db.rollback.assert_awaited_once()


@pytest.mark.parametrize('method,body',[('PATCH',{'quantity':1}),('DELETE',None)])
def test_missing_or_other_user_item_returns_same_404(cart,method,body):
    cart.exists=False
    response=cart.context.client.request(method,'/cart/99',json=body)
    assert response.status_code==404 and response.json()['code']=='RESOURCE_NOT_FOUND'


def test_delete_invalid_self_item_does_not_require_product_or_change_stock(cart):
    cart.item.product_id=40
    cart.product.is_active=False;cart.product.owner_id=7
    response=cart.context.client.delete('/cart/12')
    assert response.status_code==204 and not response.content
    cart.context.db.delete.assert_awaited_once_with(cart.item)
    assert cart.product.stock==10


@pytest.mark.parametrize('payload',[{'product_id':True},{'product_id':0},{'product_id':40,'quantity':None},
    {'product_id':40,'quantity':True},{'product_id':40,'quantity':1.1},{'product_id':40,'quantity':2147483648},
    {'product_id':40,'user_id':99},{'product_id':40,'price':'1.00'}])
def test_cart_input_contract_rejects_invalid_and_extra_fields(cart,payload):
    response=cart.context.client.post('/cart',json=payload)
    assert response.status_code==422 and response.json()['code']=='INVALID_INPUT'
    cart.context.db.flush.assert_not_awaited()


def test_cart_query_body_and_quantity_overflow_rejected(cart):
    assert cart.context.client.get('/cart?user_id=99').status_code==422
    assert cart.context.client.request('GET','/cart',json={}).status_code==422
    assert cart.context.client.request('DELETE','/cart/12',json={}).status_code==422
    cart.item.quantity=2147483647
    assert cart.context.client.post('/cart',json={'product_id':40,'quantity':1}).status_code==422


def test_cart_revoked_session_and_commit_failure_roll_back(cart):
    from fastapi import HTTPException
    cart.context.env.token.verify_session.side_effect=[None,HTTPException(401,'revoked')]
    response=cart.context.client.patch('/cart/12',json={'quantity':3})
    assert response.status_code==401
    cart.context.env.token.verify_session.side_effect=None
    cart.context.db.commit.side_effect=RuntimeError('private database exception')
    response=cart.context.client.patch('/cart/12',json={'quantity':3})
    assert response.status_code==503 and 'private' not in response.text
    assert cart.context.db.rollback.await_count==2


def test_cart_requires_cookie_and_csrf(cart):
    cart.context.client.event_hooks['request']=[]
    cart.context.client.headers.pop('X-CSRF-Token',None)
    assert cart.context.client.post('/cart',json={'product_id':40}).json()['code']=='CSRF_REJECTED'
    cart.context.client.cookies.clear()
    assert cart.context.client.get('/cart').status_code==401
