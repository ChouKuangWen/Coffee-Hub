"""Phase 2 商品契約與授權；真實 Router／Service，資料庫使用隔離替身。"""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from tests.unit.test_account_permissions import isolated_app, context


def product(**changes):
    data = dict(product_id=40, owner_id=7, name='test bean', price=Decimal('12.50'), stock=8,
                is_active=True, main_image=None, sub_images=[], owner_email='private@example.com')
    return SimpleNamespace(**{**data, **changes})


def sign_in(context, role):
    context.user.role_id = role
    token, _ = context.env.token.create_access_token({'user_id': 7, 'role_id': role, 'session_id': 'test-session'})
    context.client.cookies.set('access_token', token)
    context.result.scalars.return_value.all.return_value = [context.user]


@pytest.fixture
def catalog(context, monkeypatch):
    from app.services import product_service as service
    item = product()
    monkeypatch.setattr(service, 'crud_get_product', AsyncMock(return_value=item))
    monkeypatch.setattr(service, 'crud_get_all_products', AsyncMock(return_value=([item], 1)))
    monkeypatch.setattr(service, 'crud_create_new_product', AsyncMock(return_value=item))
    monkeypatch.setattr(service, 'synchronize_product_images', AsyncMock())
    locked = Mock()
    locked.scalar_one_or_none.return_value = item
    context.db.execute.side_effect = [context.result, context.result, locked]
    sign_in(context, 2)
    return SimpleNamespace(context=context, service=service, item=item)


def test_anonymous_public_dto_and_pagination(catalog):
    c = catalog.context
    c.client.cookies.clear()
    listing = c.client.get('/products')
    assert listing.status_code == 200
    assert listing.json()['page'] == 1 and listing.json()['limit'] == 25
    assert listing.json()['items'][0]['price'] == '12.50'
    assert 'owner_email' not in listing.text and 'sales_count' not in listing.text
    assert catalog.service.crud_get_all_products.await_args.kwargs['is_active'] is True
    assert c.client.get('/products/40').status_code == 200
    assert 'private@example.com' not in c.client.get('/products/40').text


@pytest.mark.parametrize('role', [None, 1, 2, 3])
def test_public_detail_never_returns_inactive_even_to_owner_or_admin(catalog, role):
    if role is None:
        catalog.context.client.cookies.clear()
    else:
        sign_in(catalog.context, role)
    catalog.item.is_active = False
    response = catalog.context.client.get('/products/40')
    assert response.status_code == 404
    assert response.json()['code'] == 'RESOURCE_NOT_FOUND'
    assert 'main_image' not in response.text


@pytest.mark.parametrize('path', ['/products?owner_id=7', '/products?category=invalid',
    '/products?limit=101', '/products/0', '/products/40?owner_id=7'])
def test_read_validation(catalog, path):
    response = catalog.context.client.get(path)
    assert response.status_code == 422
    assert response.json()['code'] == 'INVALID_INPUT'


@pytest.mark.parametrize('role', [1, 3])
def test_only_seller_can_create(catalog, role):
    sign_in(catalog.context, role)
    response = catalog.context.client.post('/products/', json={'name': 'bean', 'price': '12.50'})
    assert response.status_code == 403
    assert response.json()['code'] == 'ROLE_FORBIDDEN'
    catalog.service.crud_create_new_product.assert_not_awaited()
    catalog.context.db.commit.assert_not_awaited()


def test_seller_create_uses_server_owner_and_required_audit(catalog):
    response = catalog.context.client.post('/products/', json={'name': 'bean', 'price': '12.50'})
    assert response.status_code == 201
    assert catalog.service.crud_create_new_product.await_args.args[2] == 7
    event = catalog.context.db.add.call_args.args[0]
    assert event.category == 'PRODUCT' and event.action == 'CREATE'
    catalog.context.db.commit.assert_awaited_once()


@pytest.mark.parametrize('body', [{'owner_id': 9}, {'sales_count': 100}, {'price': '-1'},
    {'price': '1.001'}, {'price': 'NaN'}, {'stock': -1}, {'stock': True}, {'stock': 1.5},
    {'name': '   '}, {'country': 'x' * 101}, {'price': None}, {'is_active': 'false'}])
def test_write_validation(catalog, body):
    response = catalog.context.client.patch('/products/40', json=body)
    assert response.status_code == 422
    catalog.context.db.commit.assert_not_awaited()


@pytest.mark.parametrize('body', [{'name': 'forbidden'}, {'price': '13.00'}, {'stock': 10},
    {'description': None}, {'country': 'test'}, {'is_active': False, 'price': '13.00'}])
def test_admin_cannot_edit_seller_fields(catalog, body):
    sign_in(catalog.context, 1)
    response = catalog.context.client.patch('/products/40', json=body)
    assert response.status_code == 403
    assert response.json()['code'] == 'PRODUCT_FIELD_FORBIDDEN'
    catalog.context.db.commit.assert_not_awaited()


def test_seller_update_and_admin_moderation(catalog):
    response = catalog.context.client.patch('/products/40', json={'stock': 9, 'price': '13.00'})
    assert response.status_code == 200
    assert response.json()['stock'] == 9 and response.json()['price'] == '13.00'
    catalog.context.db.commit.assert_awaited_once()


def test_admin_moderation_does_not_change_price(catalog):
    sign_in(catalog.context, 1)
    response = catalog.context.client.patch('/products/40', json={'is_active': False})
    assert response.status_code == 200 and not response.json()['is_active']
    assert response.json()['price'] == '12.50'


def test_seller_cannot_edit_other_owner(catalog):
    catalog.item.owner_id = 8
    catalog.context.result.scalars.return_value.all.return_value.append(SimpleNamespace(user_id=8, is_active=True))
    assert catalog.context.client.patch('/products/40', json={'stock': 9}).status_code == 403
    catalog.context.db.commit.assert_not_awaited()


@pytest.mark.parametrize('role', [1, 2])
def test_dashboard_has_complete_page_and_safe_dto(catalog, role):
    sign_in(catalog.context, role)
    response = catalog.context.client.get('/products/dashboard')
    assert response.status_code == 200
    assert response.json()['limit'] == 25 and response.json()['total'] == 1
    assert 'owner_email' not in response.text
    assert response.headers['Cache-Control'] == 'no-store'
    assert catalog.service.crud_get_all_products.await_args.kwargs['owner_id'] == (7 if role == 2 else None)


def test_customer_cannot_manage_dashboard(catalog):
    sign_in(catalog.context, 3)
    assert catalog.context.client.get('/products/dashboard').status_code == 403


@pytest.mark.parametrize('method', ['post', 'patch', 'delete'])
@pytest.mark.parametrize('failure', ['audit', 'commit'])
def test_required_audit_failure_rolls_back(catalog, monkeypatch, method, failure):
    if failure == 'audit':
        monkeypatch.setattr(catalog.service, 'record_required_action', AsyncMock(side_effect=RuntimeError('private-db-error')))
    else:
        catalog.context.db.commit.side_effect = RuntimeError('private-db-error')
    path = '/products/' if method == 'post' else '/products/40'
    kwargs = {} if method == 'delete' else {'json': {'name': 'bean', 'price': '12.50'}}
    response = getattr(catalog.context.client, method)(path, **kwargs)
    assert response.status_code == 500
    assert 'private-db-error' not in response.text
    if failure == 'audit':
        catalog.context.db.commit.assert_not_awaited()
    catalog.context.db.rollback.assert_awaited_once()


def test_write_rechecks_session_revocation_under_lock(catalog):
    from fastapi import HTTPException
    catalog.context.env.token.verify_session.side_effect = [None, HTTPException(status_code=401, detail='revoked')]
    response = catalog.context.client.patch('/products/40', json={'stock': 9})
    assert response.status_code == 401
    assert catalog.item.stock == 8
    catalog.context.db.commit.assert_not_awaited()
    catalog.context.db.rollback.assert_awaited_once()


def test_admin_cannot_activate_disabled_seller_product(catalog):
    sign_in(catalog.context, 1)
    catalog.item.owner_id = 8
    catalog.context.result.scalars.return_value.all.return_value.append(SimpleNamespace(user_id=8, is_active=False))
    response = catalog.context.client.patch('/products/40', json={'is_active': True})
    assert response.status_code == 409
    catalog.context.db.commit.assert_not_awaited()


def test_other_seller_cannot_discover_owner_activation_state(catalog):
    catalog.item.owner_id = 8
    catalog.context.result.scalars.return_value.all.return_value.append(SimpleNamespace(user_id=8, is_active=False))
    response = catalog.context.client.patch('/products/40', json={'is_active': True})
    assert response.status_code == 403
    assert response.json()['code'] == 'ROLE_FORBIDDEN'
    catalog.context.db.commit.assert_not_awaited()


def test_public_missing_and_hidden_products_have_identical_denial(catalog):
    catalog.item.is_active = False
    hidden = catalog.context.client.get('/products/40')
    catalog.service.crud_get_product.return_value = None
    missing = catalog.context.client.get('/products/41')
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json()['detail'] == missing.json()['detail']
    assert hidden.json()['code'] == missing.json()['code']


def test_invalid_image_reference_uses_contract_conflict_and_rolls_back(catalog, monkeypatch):
    from app.services.image_service import synchronize_product_images
    monkeypatch.setattr(catalog.service, 'synchronize_product_images', synchronize_product_images)
    assets = Mock()
    assets.scalars.return_value.all.return_value = []
    catalog.context.db.execute.side_effect = [*catalog.context.db.execute.side_effect, assets]
    response = catalog.context.client.patch('/products/40', json={'main_image': 'https://example.com/not-registered.png'})
    assert response.status_code == 409
    assert response.json()['code'] == 'IMAGE_REFERENCE_INVALID'
    catalog.context.db.commit.assert_not_awaited()
    catalog.context.db.rollback.assert_awaited_once()


@pytest.mark.parametrize('by_sales,primary', [(False, 'created_at'), (True, 'sales_count')])
def test_product_pagination_always_has_unique_tie_breaker(isolated_app, by_sales, primary):
    import asyncio
    from app.crud.products import get_all_products
    count, rows = Mock(), Mock()
    count.scalar.return_value = 2
    rows.scalars.return_value.all.return_value = []
    db = SimpleNamespace(execute=AsyncMock(side_effect=[count, rows]))
    asyncio.run(get_all_products(db, sort_by_sales=by_sales, skip=1, limit=1))
    query = db.execute.await_args_list[-1].args[0]
    assert [str(clause) for clause in query._order_by_clauses] == [
        f'products.{primary} DESC', 'products.product_id DESC']
