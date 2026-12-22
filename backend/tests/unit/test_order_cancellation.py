import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from tests.unit.test_account_permissions import context, isolated_app
from tests.unit.test_order_queries import order, item, result


@pytest.fixture
def lifecycle(context, monkeypatch):
    from app.services import order_service as service
    env = context
    env.service = service
    monkeypatch.setattr(service.settings, 'APP_ENV', 'test', raising=False)
    monkeypatch.setattr(service.settings, 'ENABLE_SIMULATED_CHECKOUT', True, raising=False)
    monkeypatch.setattr(service, 'lock_actor', AsyncMock(return_value=env.user))
    monkeypatch.setattr(service, 'record_required_action', AsyncMock())
    env.env.app.dependency_overrides[env.env.deps.get_current_user_from_cookie] = lambda: env.user
    yield env


@pytest.mark.parametrize('body', [{}, {'reason':''}, {'reason':' '}, {'reason':'x'*501},
    {'reason':'x','requested_by':7}, {'reason':'x','quantity':1}])
def test_request_input(lifecycle, body):
    r = lifecycle.client.post('/orders/1/cancellation-requests', json=body)
    assert r.status_code == 422 and r.json()['code'] == 'INVALID_INPUT'
    lifecycle.db.commit.assert_not_awaited()


@pytest.mark.parametrize('body', [{'decision':'rejected'}, {'decision':'rejected','review_note':None},
    {'decision':'rejected','review_note':' '}, {'decision':'rejected','review_note':'x'*501},
    {'decision':'other'}, {'decision':'approved','reviewed_by':1}])
def test_review_input(lifecycle, body):
    r = lifecycle.client.patch('/orders/cancellation-requests/1', json=body)
    assert r.status_code == 422 and r.json()['code'] == 'INVALID_INPUT'
    if body.get('decision') == 'rejected':
        assert r.json()['detail'][0]['loc'] == ['body','review_note']
    lifecycle.db.commit.assert_not_awaited()


@pytest.mark.parametrize('target', ['待付款', '已付款', '待出貨', '已取消'])
def test_status_only_shipping_or_completion(lifecycle, target):
    assert lifecycle.client.patch('/orders/1/status', json={'status':target}).status_code == 422


def test_pending_request_is_conflict_not_replay(lifecycle):
    lifecycle.db.execute.side_effect = [result(order()), result(SimpleNamespace(reason='same')), result(rows=[item()])]
    r = lifecycle.client.post('/orders/1/cancellation-requests', json={'reason':'same'})
    assert r.status_code == 409 and r.json()['code'] == 'CANCELLATION_PENDING'
    lifecycle.db.commit.assert_not_awaited()


@pytest.mark.parametrize('role,path,body', [(1,'/orders/1/cancellation-requests',{'reason':'x'}),
    (3,'/orders/1/special-cancel',{'reason':'x'})])
def test_role_boundaries(lifecycle, role, path, body):
    lifecycle.user.role_id = role
    r = lifecycle.client.post(path, json=body)
    assert r.status_code == 403 and r.json()['code'] == 'ROLE_FORBIDDEN'


def test_self_review_cannot_change_decision(lifecycle):
    application = SimpleNamespace(order_id=1, requested_by=7)
    lifecycle.db.execute.side_effect = [result(1),result(order()),result(application),result(rows=[item()])]
    r = lifecycle.client.patch('/orders/cancellation-requests/1', json={'decision':'approved'})
    assert r.status_code == 403 and r.json()['code'] == 'SELF_REVIEW_FORBIDDEN'
    lifecycle.db.commit.assert_not_awaited()


@pytest.mark.parametrize('fault', ['missing','product','quantity','return','overflow','owner','shipped','missing_seller'])
def test_return_requires_complete_evidence(lifecycle, fault):
    o, line = order(), item()
    deduction = SimpleNamespace(order_id=1,order_item_id=10,product_id=100,quantity=1,kind='DEDUCT')
    product = SimpleNamespace(product_id=100,owner_id=20,stock=5)
    movements = [deduction]
    if fault == 'missing': movements = []
    if fault == 'product': deduction.product_id = 999
    if fault == 'quantity': deduction.quantity = 2
    if fault == 'return': movements.append(SimpleNamespace(kind='RETURN'))
    if fault == 'overflow': product.stock = 2147483647
    if fault == 'owner': product.owner_id = 99
    if fault == 'shipped': line.shipped_at = datetime(2026,1,1)
    if fault == 'missing_seller': line.seller_id = None
    lifecycle.db.execute.side_effect = [result(rows=movements),result(rows=[product])]
    with pytest.raises(HTTPException) as exc:
        asyncio.run(lifecycle.service.return_order_stock(lifecycle.db,lifecycle.user,o,[line]))
    assert exc.value.status_code == 409
    assert product.stock == (2147483647 if fault == 'overflow' else 5)
    lifecycle.db.add.assert_not_called()


def test_return_uses_ledger_even_without_compatibility_flag(lifecycle):
    o, line = order(stock_deducted=False), item()
    movement = SimpleNamespace(kind='DEDUCT',order_item_id=10,product_id=100,quantity=1)
    product = SimpleNamespace(product_id=100,owner_id=20,stock=5)
    lifecycle.db.execute.side_effect = [result(rows=[movement]),result(rows=[product])]
    asyncio.run(lifecycle.service.return_order_stock(lifecycle.db,lifecycle.user,o,[line]))
    assert product.stock == 6 and o.status == '已取消'
    returned = lifecycle.db.add.call_args.args[0]
    assert returned.kind == 'RETURN' and returned.quantity == 1
    assert o.terminal_at == o.stock_returned_at
    lifecycle.db.commit.assert_not_awaited()


@pytest.mark.parametrize('reference', [None, '', ' ', 'approved-fixture-001'])
def test_legacy_return_requires_and_preserves_approved_evidence(lifecycle, reference):
    o, line = order(seller_id=None), item()
    movement = SimpleNamespace(kind='DEDUCT',order_item_id=10,product_id=100,quantity=1,evidence_ref=reference)
    product = SimpleNamespace(product_id=100,owner_id=20,stock=5)
    lifecycle.db.execute.side_effect = [result(rows=[movement]),result(rows=[product])]
    if reference == 'approved-fixture-001':
        asyncio.run(lifecycle.service.return_order_stock(lifecycle.db,lifecycle.user,o,[line]))
        assert lifecycle.db.add.call_args.args[0].evidence_ref == reference
        assert product.stock == 6
    else:
        with pytest.raises(HTTPException) as error:
            asyncio.run(lifecycle.service.return_order_stock(lifecycle.db,lifecycle.user,o,[line]))
        assert error.value.lifecycle_code == 'STOCK_EVIDENCE_REQUIRED'
        assert product.stock == 5
        lifecycle.db.add.assert_not_called()


@pytest.mark.parametrize('failure', ['http_audit','rollback','invalidation'])
def test_write_cleanup_failure_is_safe_and_diagnosed(lifecycle, monkeypatch, caplog, failure):
    service = lifecycle.service
    request = SimpleNamespace(query_params={},state=SimpleNamespace(request_id='test-request',lifecycle_order_id=1))
    diagnostic = AsyncMock()
    monkeypatch.setattr(service,'_lifecycle_diagnostic',diagnostic)
    lifecycle.db.invalidate = AsyncMock()
    if failure != 'http_audit':
        lifecycle.db.rollback.side_effect = RuntimeError('private rollback detail')
    if failure == 'invalidation':
        lifecycle.db.invalidate.side_effect = RuntimeError('private connection detail')
    @service.lifecycle_transaction
    async def operation(db,request,actor,order_id):
        raise service.lifecycle_error(503,'AUDIT_UNAVAILABLE') if failure=='http_audit' else service.lifecycle_error(409,'ORDER_STATE_CONFLICT')
    with pytest.raises(HTTPException) as error:
        asyncio.run(operation(lifecycle.db,request,lifecycle.user,1))
    assert error.value.status_code == 503
    diagnostic.assert_awaited_once()
    if failure != 'http_audit':
        lifecycle.db.invalidate.assert_awaited_once()
        assert 'ORDER_LIFECYCLE_ROLLBACK_UNCONFIRMED' in caplog.text
    assert 'private' not in caplog.text
    lifecycle.db.commit.assert_not_awaited()


def test_failed_diagnostic_only_logs_controlled_trace(lifecycle, monkeypatch, caplog):
    # Factory construction is synchronous; fail without opening a connection.
    from unittest.mock import Mock
    lifecycle.db.bind = object()
    factory = Mock(side_effect=RuntimeError('private payload'))
    monkeypatch.setattr(lifecycle.service,'async_sessionmaker',factory)
    request = SimpleNamespace(state=SimpleNamespace(request_id='test-request'))
    asyncio.run(lifecycle.service._lifecycle_diagnostic(lifecycle.db,request,7,1))
    assert 'ORDER_LIFECYCLE_DIAGNOSTIC_UNAVAILABLE' in caplog.text
    assert 'test-request' in caplog.text and 'private payload' not in caplog.text
    factory.assert_called_once()
