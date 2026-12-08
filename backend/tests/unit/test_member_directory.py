"""會員查詢契約；使用真實 Router／Service／CRUD 與隔離 DB 替身。"""
from copy import copy
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.unit.test_account_permissions import isolated_app, context


def admin_context(context):
    context.user.role_id = 1
    context.client.cookies.clear()
    token, _ = context.env.token.create_access_token({
        'user_id': 7, 'role_id': 1, 'session_id': 'test-session',
    })
    context.client.cookies.set('access_token', token)
    context.result.scalar_one_or_none.return_value = context.user


def target_result():
    target = SimpleNamespace(user_id=8, username='member', email='member@example.com',
        phone='0912345678', address='private-test-address', role_id=3, is_active=True,
        created_at=datetime(2026, 1, 1), password_hash='private-password-hash', token_version=4)
    result = Mock()
    result.scalars.return_value.first.return_value = target
    return target, result


def summary_results(items, total):
    count, rows = Mock(), Mock()
    count.scalar_one.return_value = total
    rows.mappings.return_value.all.return_value = items
    return count, rows


def test_admin_list_is_paginated_summary_without_sensitive_audit(context):
    admin_context(context)
    items = [dict(user_id=8, username='member', role_id=3, is_active=True, created_at=None)]
    count, rows = summary_results(items, 3)
    context.db.execute.side_effect = [context.result, context.result, count, rows]
    response = context.client.get('/users/', params={'page': 2, 'limit': 2})
    assert response.status_code == 200
    assert response.json() == dict(items=items, total=3, page=2, limit=2)
    assert response.headers['Cache-Control'] == 'no-store'
    query = context.db.execute.await_args_list[-1].args[0]
    assert {column.name for column in query.selected_columns} == {
        'user_id', 'username', 'role_id', 'is_active', 'created_at',
    }
    assert query._offset_clause.value == 2 and query._limit_clause.value == 2
    context.db.add.assert_not_called()
    context.db.commit.assert_awaited_once()


def test_empty_admin_list_uses_defaults(context):
    admin_context(context)
    count, rows = summary_results([], 0)
    context.db.execute.side_effect = [context.result, context.result, count, rows]
    response = context.client.get('/users/')
    assert response.status_code == 200
    assert response.json() == dict(items=[], total=0, page=1, limit=25)


@pytest.mark.parametrize('query', [dict(page=0), dict(page='bad'), dict(limit=0),
    dict(limit=101), dict(limit='bad'), dict(email='forbidden@example.com')])
def test_list_rejects_invalid_or_undefined_query(context, query):
    admin_context(context)
    response = context.client.get('/users/', params=query)
    assert response.status_code == 422
    assert response.json()['code'] == 'INVALID_INPUT'
    assert response.json()['request_id']
    assert 'forbidden@example.com' not in response.text
    context.db.commit.assert_not_awaited()


@pytest.mark.parametrize('role', [2, 3])
def test_non_admin_cannot_load_directory(context, role):
    context.user.role_id = role
    context.client.cookies.clear()
    token, _ = context.env.token.create_access_token({'user_id': 7, 'role_id': role, 'session_id': 'test-session'})
    context.client.cookies.set('access_token', token)
    response = context.client.get('/users/')
    assert response.status_code == 403
    assert response.json()['code'] == 'ROLE_FORBIDDEN'
    assert 'items' not in response.json()
    assert context.db.execute.await_count == 1  # 只有身分驗證，未查全會員。


def test_admin_detail_is_committed_audit_before_response(context):
    admin_context(context)
    target, result = target_result()
    context.db.execute.side_effect = [context.result, result, context.result]
    response = context.client.get('/users/8')
    assert response.status_code == 200
    assert response.json()['email'] == target.email
    assert set(response.json()) == {
        'user_id', 'username', 'email', 'phone', 'address', 'role_id', 'is_active', 'created_at',
    }
    audit = context.db.add.call_args.args[0]
    assert (audit.user_id, audit.target_id, audit.category, audit.action, audit.status) == (
        7, '8', 'SENSITIVE_READ', 'READ', 'SUCCESS',
    )
    assert audit.created_at and audit.request_id
    assert audit.retention_class == 'SENSITIVE_READ'
    assert audit.expires_at == audit.created_at.replace(year=audit.created_at.year + 1)
    assert audit.before_data is None and audit.after_data is None
    assert audit.error_message is None
    context.db.flush.assert_awaited_once()
    context.db.commit.assert_awaited_once()


@pytest.mark.parametrize('failure', ['flush', 'commit'])
def test_sensitive_audit_failure_returns_no_member_data(context, failure):
    admin_context(context)
    target, result = target_result()
    context.db.execute.side_effect = [context.result, result, context.result]
    getattr(context.db, failure).side_effect = RuntimeError('private-db-diagnostic')
    response = context.client.get('/users/8')
    assert response.status_code == 503
    assert response.json()['code'] == 'AUDIT_UNAVAILABLE'
    assert response.json()['request_id']
    for private in [target.email, target.phone, target.address, target.password_hash, 'private-db-diagnostic']:
        assert private not in response.text
    context.db.rollback.assert_awaited_once()


@pytest.mark.parametrize('endpoint', ['/users/', '/users/8'])
def test_admin_authority_is_rechecked_under_lock(context, endpoint):
    admin_context(context)
    revoked = copy(context.user)
    revoked.role_id = 3
    locked = Mock()
    locked.scalar_one_or_none.return_value = revoked
    if endpoint == '/users/':
        context.db.execute.side_effect = [context.result, locked]
    else:
        _, result = target_result()
        context.db.execute.side_effect = [context.result, result, locked]
    response = context.client.get(endpoint)
    assert response.status_code == 403
    assert response.json()['code'] == 'ROLE_FORBIDDEN'
    assert 'member@example.com' not in response.text
    context.db.commit.assert_not_awaited()
    context.db.rollback.assert_awaited_once()


@pytest.mark.parametrize('target_id', [8, 99999])
def test_customer_cross_account_read_does_not_disclose_existence(context, target_id):
    response = context.client.get(f'/users/{target_id}')
    assert response.status_code == 404
    assert response.json()['code'] == 'RESOURCE_NOT_FOUND'
    assert context.db.execute.await_count == 1


def test_self_read_still_works_without_admin_audit(context):
    response = context.client.get('/users/7')
    assert response.status_code == 200
    assert response.json()['email'] == context.user.email
    context.db.add.assert_not_called()
    context.db.commit.assert_not_awaited()


def test_anonymous_member_queries_are_unauthorized(context):
    context.client.cookies.clear()
    for endpoint in ['/users/', '/users/7']:
        response = context.client.get(endpoint)
        assert response.status_code == 401
        assert response.json()['code'] == 'AUTH_INVALID'


def test_admin_missing_detail_is_safe_not_found(context):
    admin_context(context)
    _, result = target_result()
    result.scalars.return_value.first.return_value = None
    context.db.execute.side_effect = [context.result, result]
    response = context.client.get('/users/99999')
    assert response.status_code == 404
    assert response.json()['code'] == 'RESOURCE_NOT_FOUND'


def test_logout_between_authentication_and_sensitive_read_is_rejected(context):
    from fastapi import HTTPException
    admin_context(context)
    target, result = target_result()
    context.db.execute.side_effect = [context.result, result, context.result]
    # Dependency succeeds; the locked authorization check sees the revoked Session.
    context.env.token.verify_session.side_effect = [None, HTTPException(status_code=401, detail='Session revoked')]
    response = context.client.get('/users/8')
    assert response.status_code == 401
    assert target.email not in response.text
    context.db.add.assert_not_called()
    context.db.commit.assert_not_awaited()
    context.db.rollback.assert_awaited_once()


@pytest.mark.parametrize('user_id', [0, -1, 'bad'])
def test_detail_requires_positive_integer_id(context, user_id):
    response = context.client.get(f'/users/{user_id}')
    assert response.status_code == 422
    assert response.json()['code'] == 'INVALID_INPUT'
