"""真實 Router／Service 契約與鎖後檢查，DB 替身不作 MySQL 並行證據。"""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tests.unit.test_account_permissions import isolated_app, context


def result(first=None, rows=None):
    value = Mock()
    value.scalars.return_value.first.return_value = first
    value.scalars.return_value.all.return_value = rows if rows is not None else ([] if first is None else [first])
    return value


def actor(context, role):
    context.user.role_id = role
    context.client.cookies.clear()
    token, _ = context.env.token.create_access_token({'user_id': 7, 'role_id': role, 'session_id': 'test-session'})
    context.client.cookies.set('access_token', token)
    return context.user


def application(user_id=8, status='pending'):
    return SimpleNamespace(application_id=9, user_id=user_id, status=status,
        created_at=datetime(2026, 1, 1), reviewed_by=None, reviewed_at=None)


def review_setup(context):
    admin = actor(context, 1)
    target = SimpleNamespace(**{**vars(admin), 'user_id': 8, 'role_id': 3})
    app = application()
    context.db.execute.side_effect = [context.result, result(app), result(rows=[admin, target]), result(app), Mock()]
    return target, app


def test_customer_submission_and_duplicate_pending(context):
    context.db.execute.side_effect = [context.result, result(context.user), result()]
    async def refresh(row):
        row.application_id = 9
        row.created_at = datetime(2026, 1, 1)
    context.db.refresh = AsyncMock(side_effect=refresh)
    response = context.client.post('/users/seller-applications')
    assert response.status_code == 201
    assert response.json() == dict(application_id=9, user_id=7, status='pending',
        created_at='2026-01-01T00:00:00', reviewed_by=None, reviewed_at=None)
    assert context.user.role_id == 3 and context.user.token_version == 0
    audit = context.db.add.call_args.args[0]
    assert audit.action == 'SELLER_APPLY' and audit.retention_class == 'HIGH_RISK'
    context.db.commit.assert_awaited_once()
    context.db.commit.reset_mock()
    context.db.execute.side_effect = [context.result, result(context.user), result(application(7))]
    response = context.client.post('/users/seller-applications')
    assert response.status_code == 409 and response.json()['code'] == 'APPLICATION_PENDING'
    context.db.commit.assert_not_awaited()


@pytest.mark.parametrize('role', [1, 2])
def test_only_customer_can_submit(context, role):
    actor(context, role)
    response = context.client.post('/users/seller-applications')
    assert response.status_code == 403 and response.json()['code'] == 'ROLE_FORBIDDEN'
    context.db.add.assert_not_called()


@pytest.mark.parametrize('role', [1, 2, 3])
def test_application_list_wrapper_and_owner_filter(context, role):
    user = actor(context, role)
    context.db.execute.side_effect = [context.result, result(user), result(rows=[application(7)])]
    response = context.client.get('/users/seller-applications')
    assert response.status_code == 200 and set(response.json()) == {'items'}
    assert response.json()['items'][0]['user_id'] == 7
    query = context.db.execute.await_args_list[-1].args[0]
    assert ('user_id' in str(query.whereclause)) == (role != 1)


@pytest.mark.parametrize('decision', ['approved', 'rejected'])
def test_review_updates_once_and_preserves_rejection_role(context, decision):
    target, app = review_setup(context)
    response = context.client.patch('/users/seller-applications/9', json={'decision': decision})
    assert response.status_code == 200
    assert response.json()['reviewed_by'] == 7 and response.json()['reviewed_at']
    assert target.role_id == (2 if decision == 'approved' else 3)
    assert target.token_version == (1 if decision == 'approved' else 0)
    assert app.status == decision
    audit = context.db.add.call_args.args[0]
    assert audit.action == 'SELLER_REVIEW' and audit.retention_class == 'HIGH_RISK'
    assert audit.expires_at.year == audit.created_at.year + 3
    context.db.commit.assert_awaited_once()
    # 模擬後到的審核在行鎖後讀到已決定狀態；真實競爭由 MySQL 案例驗證。
    context.db.commit.reset_mock()
    context.db.execute.side_effect = [context.result, result(app), result(rows=[context.user, target]), result(app)]
    again = context.client.patch('/users/seller-applications/9', json={'decision': 'rejected'})
    assert again.status_code == 409 and again.json()['code'] == 'APPLICATION_DECIDED'
    context.db.commit.assert_not_awaited()
    assert target.token_version == (1 if decision == 'approved' else 0)


def test_non_admin_and_self_review_denied(context):
    response = context.client.patch('/users/seller-applications/9', json={'decision': 'approved'})
    assert response.status_code == 403 and response.json()['code'] == 'ROLE_FORBIDDEN'
    actor(context, 1)
    context.db.execute.side_effect = [context.result, result(application(7))]
    assert context.client.patch('/users/seller-applications/9', json={'decision': 'approved'}).status_code == 403
    context.db.commit.assert_not_awaited()


@pytest.mark.parametrize('operation', ['submit', 'review', 'activation'])
@pytest.mark.parametrize('failure', ['audit', 'commit'])
def test_required_audit_failure_rolls_back(context, monkeypatch, operation, failure):
    from app.services import account_service
    if failure == 'audit':
        monkeypatch.setattr(account_service, 'record_required_action', AsyncMock(side_effect=RuntimeError('private audit fault')))
    else:
        context.db.commit.side_effect = RuntimeError('private audit fault')
    if operation == 'submit':
        context.db.execute.side_effect = [context.result, result(context.user), result()]
        async def refresh(row):
            row.application_id = 9
            row.created_at = datetime(2026, 1, 1)
        context.db.refresh = AsyncMock(side_effect=refresh)
        response = context.client.post('/users/seller-applications')
    elif operation == 'review':
        review_setup(context)
        response = context.client.patch('/users/seller-applications/9', json={'decision': 'approved'})
    else:
        admin = actor(context, 1)
        target = SimpleNamespace(**{**vars(admin), 'user_id': 8, 'role_id': 2})
        context.db.execute.side_effect = [context.result, result(rows=[admin, target]), Mock(), Mock()]
        response = context.client.patch('/users/8/activation', json={'is_active': False})
    assert response.status_code == 500 and 'private audit fault' not in response.text
    if failure == 'audit': context.db.commit.assert_not_awaited()
    else: context.db.commit.assert_awaited_once()
    context.db.rollback.assert_awaited_once()


def test_approval_invalidates_old_access_and_refresh(context, monkeypatch):
    target, _ = review_setup(context)
    assert context.client.patch('/users/seller-applications/9', json={'decision': 'approved'}).status_code == 200
    # 驗證既有全裝置撤銷函式確實產生對目標所有 Refresh Token 的 UPDATE。
    revoke = context.db.execute.await_args_list[-1].args[0]
    assert 'UPDATE refresh_tokens' in str(revoke) and 'user_id' in str(revoke.whereclause)
    context.db.execute.side_effect = None
    context.db.execute.return_value = result(target)
    old, _ = context.env.token.create_access_token({'user_id': 8, 'role_id': 3, 'token_version': 0, 'session_id': 'old'})
    context.client.cookies.clear()
    context.client.cookies.set('access_token', old)
    assert context.client.get('/auth/me').status_code == 401
    monkeypatch.setattr(context.env.auth, 'verify_refresh_token', AsyncMock(return_value={'sub': '8', 'version': 0, 'sid': 'old'}))
    context.client.cookies.set('refresh_token', 'old')
    assert context.client.post('/auth/refresh-token').status_code == 401


def test_disable_enable_never_resurrects_old_session(context, monkeypatch):
    admin = actor(context, 1)
    target = SimpleNamespace(**{**vars(admin), 'user_id': 8, 'role_id': 2})
    for active in [False, True]:
        actor(context, 1)
        context.db.execute.side_effect = [context.result, result(rows=[admin, target]), Mock(), Mock()]
        response = context.client.patch('/users/8/activation', json={'is_active': active})
        assert response.status_code == 200 and target.is_active is active
        assert target.token_version == (1 if not active else 2)
        queries = [str(call.args[0]) for call in context.db.execute.await_args_list]
        if not active: assert any('UPDATE products' in query for query in queries)
        context.db.execute.reset_mock()
        context.db.execute.side_effect = None
        context.db.execute.return_value = result(target)
        old, _ = context.env.token.create_access_token({'user_id': 8, 'role_id': 2, 'token_version': 0, 'session_id': 'old'})
        context.client.cookies.clear()
        context.client.cookies.set('access_token', old)
        assert context.client.get('/auth/me').status_code == 401
        monkeypatch.setattr(context.env.auth, 'verify_refresh_token', AsyncMock(return_value={'sub': '8', 'version': 0, 'sid': 'old'}))
        context.client.cookies.set('refresh_token', 'old')
        assert context.client.post('/auth/refresh-token').status_code == 401


@pytest.mark.parametrize('payload', [{}, {'is_active': 0}, {'is_active': 'false'}, {'is_active': None}, {'is_active': False, 'role_id': 2}])
def test_activation_boolean_and_field_validation(context, payload):
    response = context.client.patch('/users/8/activation', json=payload)
    assert response.status_code == 422 and response.json()['code'] == 'INVALID_INPUT'


@pytest.mark.parametrize('payload', [{}, {'decision': 'other'}, {'decision': 'approved', 'reviewed_by': 8}])
def test_review_schema_rejects_forgery(context, payload):
    response = context.client.patch('/users/seller-applications/9', json=payload)
    assert response.status_code == 422 and response.json()['code'] == 'INVALID_INPUT'


def test_post_and_get_reject_unapproved_inputs(context):
    for response in [context.client.post('/users/seller-applications', json={}),
                     context.client.get('/users/seller-applications', params={'user_id': 8})]:
        assert response.status_code == 422 and response.json()['code'] == 'INVALID_INPUT'
    context.db.commit.assert_not_awaited()


def test_non_admin_activation_and_missing_auth_denied(context):
    response = context.client.patch('/users/8/activation', json={'is_active': False})
    assert response.status_code == 403 and response.json()['code'] == 'ROLE_FORBIDDEN'
    context.client.cookies.clear()
    assert context.client.get('/users/seller-applications').json()['code'] == 'AUTH_INVALID'


def test_admin_is_revalidated_after_lock(context):
    admin = actor(context, 1)
    revoked = SimpleNamespace(**{**vars(admin), 'token_version': 1})
    context.db.execute.side_effect = [context.result, result(rows=[revoked])]
    response = context.client.patch('/users/7/activation', json={'is_active': False})
    assert response.status_code == 401 and response.json()['code'] == 'AUTH_INVALID'
    context.db.add.assert_not_called()
    context.db.commit.assert_not_awaited()


def test_revoked_session_cannot_submit_after_user_lock(context):
    from fastapi import HTTPException
    context.db.execute.side_effect = [context.result, result(context.user)]
    context.env.token.verify_session.side_effect = [None, HTTPException(401, 'Session revoked')]
    response = context.client.post('/users/seller-applications')
    assert response.status_code == 401 and response.json()['code'] == 'AUTH_INVALID'
    context.db.add.assert_not_called()
