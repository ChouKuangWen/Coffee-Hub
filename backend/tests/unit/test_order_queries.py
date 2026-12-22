import asyncio
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from tests.unit.test_account_permissions import context, isolated_app


def order(**changes):
    values = dict(order_id=1, user_id=7, seller_id=20, buyer_username='historical buyer',
        status='待出貨', created_at=datetime(2026, 1, 1), total=Decimal('12.50'),
        checkout_fingerprint_version='canonical-v1:key-01', stock_deducted=True,
        stock_returned_at=None, recipient_name='Fictional', recipient_phone='extension 1',
        recipient_address='Fictional address', recipient_cleared_at=None, terminal_at=None,
        recipient_hold=False, recipient_hold_ref=None)
    return SimpleNamespace(**(values | changes))


def item(**changes):
    return SimpleNamespace(**(dict(order_item_id=10, order_id=1, product_id=100,
        product_name='historical bean', seller_id=20, price=Decimal('12.50'),
        quantity=1, shipped_at=None) | changes))


def result(row=None, rows=None, scalar=None):
    value = Mock()
    value.scalar_one_or_none.return_value = row
    value.scalar_one.return_value = scalar
    value.scalars.return_value.all.return_value = rows or []
    return value


@pytest.fixture
def query(context, monkeypatch):
    from app.services import order_query_service as service
    env = context
    env.service = service
    env.app = env.env.app
    env.app.dependency_overrides[env.env.deps.get_current_user_from_cookie] = lambda: env.user
    monkeypatch.setattr(service, 'lock_actor', AsyncMock(return_value=env.user))
    monkeypatch.setattr(service, 'record_required_action', AsyncMock())
    yield env
    env.app.dependency_overrides.pop(env.env.deps.get_current_user_from_cookie, None)


@pytest.mark.parametrize('mode,role,path', [
    ('buyer', 3, '/orders/user/7'), ('sales', 2, '/orders/seller'), ('admin', 1, '/orders/all')])
def test_paginated_summary_never_includes_recipient(query, mode, role, path):
    query.user.role_id = role
    query.user.user_id = 20 if mode == 'sales' else 7
    query.db.execute.side_effect = [result(scalar=1), result(rows=[order()]),
        result(rows=[item()]), result()]
    r = query.client.get(path+'?page=2&limit=1')
    assert r.status_code == 200, r.text
    data = r.json()
    assert (data['total'], data['page'], data['limit']) == (1, 2, 1)
    assert data['items'][0]['buyer_username'] == 'historical buyer'
    assert 'recipient' not in data['items'][0]
    assert 'user_id' not in data['items'][0]
    assert data['items'][0]['allowed_actions'] == ([] if role == 1 else ['request_cancellation'])
    query.db.commit.assert_not_awaited()


@pytest.mark.parametrize('url', ['/orders/user/7?page=0', '/orders/seller?limit=101',
    '/orders/all?limit=0', '/orders/0', '/orders/1?owner_id=7', '/order_items/10?user_id=7'])
def test_query_validation(query, url):
    assert query.client.get(url).status_code == 422


@pytest.mark.parametrize('role,url,status', [(3, '/orders/user/8', 404),
    (1, '/orders/user/7', 403), (3, '/orders/all', 403), (3, '/orders/seller', 403),
    (1, '/orders/1?sales=true', 403)])
def test_role_and_buyer_boundaries(query, role, url, status):
    query.user.role_id = role
    assert query.client.get(url).status_code == status


def test_buyer_detail_is_snapshot_and_not_checkout_response(query):
    query.db.execute.side_effect = [result(order()), result(rows=[item()]), result()]
    r = query.client.get('/orders/1')
    assert r.status_code == 200, r.text
    data = r.json()
    assert data['items'][0]['product_name'] == 'historical bean'
    assert data['items'][0]['price'] == '12.50'
    assert 'order_id' not in data['items'][0]
    assert 'replayed' not in data and 'user' not in data
    assert data['recipient_state'] == 'provided'
    query.service.record_required_action.assert_not_awaited()


@pytest.mark.parametrize('role,sales', [(2, True), (1, False)])
@pytest.mark.parametrize('failure', [None, 'flush', 'commit'])
def test_sensitive_read_commits_before_return_or_fails_closed(query, role, sales, failure):
    query.user.role_id = role
    query.user.user_id = 20 if sales else 7
    query.db.execute.side_effect = [result(order()), result(rows=[item()]), result()]
    if failure == 'flush':
        query.service.record_required_action.side_effect = RuntimeError('private exception')
    if failure == 'commit':
        query.db.commit.side_effect = RuntimeError('private exception')
    r = query.client.get('/orders/1'+('?sales=true' if sales else ''))
    assert r.status_code == (503 if failure else 200), r.text
    if failure:
        assert r.json()['code'] == 'AUDIT_UNAVAILABLE'
        assert 'Fictional' not in r.text and 'private exception' not in r.text
        query.db.rollback.assert_awaited()
    else:
        query.db.commit.assert_awaited_once()
        kwargs = query.service.record_required_action.call_args.kwargs
        assert kwargs['category'] == 'SENSITIVE_READ'
        assert 'Fictional' not in str(kwargs)


@pytest.mark.parametrize('status', ['已完成', '已取消'])
def test_seller_terminal_masks_even_without_trusted_terminal_time(query, status):
    query.user.role_id = 2; query.user.user_id = 20
    query.db.execute.side_effect = [result(order(status=status)), result(rows=[item()]), result()]
    r = query.client.get('/orders/1?sales=true')
    assert r.status_code == 200, r.text
    assert r.json()['recipient'] == dict(name='Fictional', phone='***', address='***')
    assert r.json()['recipient_masked'] is True
    assert r.json()['allowed_actions'] == []


@pytest.mark.parametrize('changes,state', [({'recipient_phone': None}, 'missing'),
    ({'recipient_cleared_at': datetime(2026, 1, 1)}, 'cleared'),
    ({'status': '已完成', 'terminal_at': datetime(2000, 1, 1)}, 'expired')])
def test_lifecycle_never_restores_missing_cleared_or_expired_values(query, changes, state):
    query.db.execute.side_effect = [result(order(**changes)), result(rows=[item()]), result()]
    r = query.client.get('/orders/1')
    assert r.status_code == 200
    assert r.json()['recipient_state'] == state
    assert r.json()['recipient'] is None
    query.db.commit.assert_not_awaited()


def test_hold_does_not_bypass_seller_terminal_mask(query):
    query.user.role_id = 2; query.user.user_id = 20
    query.db.execute.side_effect = [result(order(status='已完成', terminal_at=datetime(2000, 1, 1),
        recipient_hold=True, recipient_hold_ref='approved-test-hold')), result(rows=[item()]), result()]
    r = query.client.get('/orders/1?sales=true')
    assert r.json()['recipient_masked'] is True


def test_legacy_seller_never_sees_other_lines_or_header_total(query):
    query.user.role_id = 2; query.user.user_id = 20
    query.db.execute.side_effect = [result(order(seller_id=None, buyer_username=None)),
        result(rows=[item(), item(order_item_id=11, seller_id=21, price=Decimal('99'))])]
    r = query.client.get('/orders/1?sales=true')
    assert r.status_code == 200, r.text
    data = r.json()
    assert data['legacy'] and len(data['items']) == 1 and data['seller_total'] == '12.50'
    assert not {'total', 'recipient', 'buyer_username', 'pending_cancellation'} & data.keys()
    assert data['allowed_actions'] == []


def test_pending_application_disables_actions(query):
    application = SimpleNamespace(cancellation_id=1, order_id=1, requested_by=7,
        reason='Fictional reason', status='pending', created_at=datetime(2026, 1, 1),
        reviewed_by=None, reviewed_at=None, review_note=None)
    query.db.execute.side_effect = [result(order()), result(rows=[item()]), result(application)]
    r = query.client.get('/orders/1')
    assert r.json()['pending_cancellation']['cancellation_id'] == 1
    assert r.json()['allowed_actions'] == []


@pytest.mark.parametrize('path', ['/order_items/10', '/order_items/by_order/1'])
def test_item_dto_contains_no_parent_or_live_product(query, path):
    query.db.execute.side_effect = ([result(1)] if path == '/order_items/10' else []) + [
        result(order()), result(rows=[item()])]
    r = query.client.get(path)
    assert r.status_code == 200, r.text
    value = r.json() if path == '/order_items/10' else r.json()['items'][0]
    assert not {'order', 'product', 'user', 'order_id', 'recipient', 'total'} & value.keys()
    assert value['subtotal'] == '12.50'


def test_unauthorized_parent_is_not_found(query):
    query.db.execute.return_value = result()
    assert query.client.get('/orders/999').status_code == 404


@pytest.mark.parametrize('status', [401, 403])
def test_locked_session_and_role_rejection_prevents_reads(query, status):
    query.service.lock_actor.side_effect = HTTPException(status_code=status, detail='Denied')
    assert query.client.get('/orders/1').status_code == status
    query.db.commit.assert_not_awaited()


@pytest.mark.parametrize('change', ['inactive', 'role', 'version', 'session'])
def test_actor_lock_revalidates_after_initial_authentication(isolated_app, monkeypatch, change):
    from app.services import order_query_service as service
    identity = SimpleNamespace(user_id=7, role_id=3)
    current = SimpleNamespace(user_id=7, role_id=3, is_active=True, token_version=0)
    if change == 'inactive': current.is_active = False
    if change == 'role': current.role_id = 2
    if change == 'version': current.token_version = 1
    request = SimpleNamespace(state=SimpleNamespace(auth_version=0, auth_session_id='test-only-session'))
    db = SimpleNamespace(execute=AsyncMock(return_value=result(current)))
    session = AsyncMock(side_effect=HTTPException(status_code=401)) if change == 'session' else AsyncMock()
    monkeypatch.setattr(isolated_app.token, 'verify_session', session)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(service.lock_actor(db, request, identity))
    assert caught.value.status_code == 401
    sql = str(db.execute.call_args.args[0])
    assert 'FOR UPDATE' in sql
    if change == 'session':
        assert session.call_args.kwargs['for_update'] is True


def test_audit_connection_failure_and_failed_rollback_still_return_safe_503(query):
    query.user.role_id = 2; query.user.user_id = 20
    query.db.execute.side_effect = [result(order()), result(rows=[item()]), result()]
    query.db.commit.side_effect = RuntimeError('private connection failure')
    query.db.rollback.side_effect = RuntimeError('private rollback failure')
    query.db.invalidate = AsyncMock()
    r = query.client.get('/orders/1?sales=true')
    assert r.status_code == 503
    assert r.json()['code'] == 'AUDIT_UNAVAILABLE'
    assert 'Fictional' not in r.text and 'private' not in r.text
    query.db.invalidate.assert_awaited()


@pytest.mark.parametrize('before_deadline', [True, False])
@pytest.mark.parametrize('sales', [True, False])
def test_recipient_exact_ninety_day_boundary(query, monkeypatch, before_deadline, sales):
    at = datetime(2026, 12, 21)
    monkeypatch.setattr(query.service, 'now', lambda: at)
    terminal = at - timedelta(days=90) + (timedelta(microseconds=1) if before_deadline else timedelta())
    state, masked, recipient = query.service.recipient_view(order(status='已完成', terminal_at=terminal), sales)
    assert state == ('provided' if before_deadline else 'expired')
    if before_deadline:
        assert masked is sales
        assert recipient.phone == ('***' if sales else 'extension 1')
    else:
        assert recipient is None and not masked


def test_hold_without_approval_reference_does_not_extend_retention(query):
    state, _, recipient = query.service.recipient_view(order(status='已取消',
        terminal_at=datetime(2000, 1, 1), recipient_hold=True, recipient_hold_ref=None), False)
    assert state == 'expired' and recipient is None
