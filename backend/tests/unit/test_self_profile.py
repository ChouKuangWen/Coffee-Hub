"""本人更新契約與失敗處理；DB 替身不當作 MySQL 驗證。"""
from copy import copy
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock

import pytest
from sqlalchemy.exc import IntegrityError

from tests.unit.test_account_permissions import isolated_app, context


@pytest.mark.parametrize('role', [1, 2, 3])
def test_self_update_preserves_session_policy_and_safe_result(context, role):
    context.user.role_id = role
    token, _ = context.env.token.create_access_token({'user_id': 7, 'role_id': role, 'session_id': 'test-session'})
    context.client.cookies.clear()
    context.client.cookies.set('access_token', token)
    response = context.client.put('/users/7', json={'username': 'renamed', 'email': 'updated@example.com'})
    assert response.status_code == 200
    assert response.json()['username'] == 'renamed'
    assert response.json()['email'] == 'updated@example.com'
    assert set(response.json()) == {'user_id', 'username', 'email', 'phone', 'address', 'role_id', 'is_active', 'created_at'}
    assert context.user.token_version == 0
    assert not response.headers.get_list('set-cookie')
    assert context.client.get('/auth/me').json()['email'] == 'updated@example.com'
    locked_query = context.db.execute.await_args_list[1].args[0]
    assert locked_query._for_update_arg is not None
    assert locked_query.get_execution_options()['populate_existing']
    assert context.env.token.verify_session.await_args_list[1].kwargs == {'for_update': True}
    audit = context.env.users.log_action.await_args.kwargs
    assert audit['after_data'] == {'changed_fields': ['email', 'username']}
    assert 'updated@example.com' not in str(audit['after_data'])


def test_omitted_fields_and_empty_request_preserve_values(context):
    before = vars(copy(context.user))
    assert context.client.put('/users/7', json={}).status_code == 200
    assert vars(context.user) == before
    result = context.client.put('/users/7', json={'phone': ''})
    assert result.status_code == 200 and result.json()['phone'] == ''
    assert result.json()['username'] == before['username']
    assert result.json()['address'] == before['address']


@pytest.mark.parametrize('field', ['username', 'email', 'phone', 'address'])
def test_explicit_null_rejected(context, field):
    response = context.client.put('/users/7', json={field: None})
    assert response.status_code == 422
    assert response.json()['code'] == 'INVALID_INPUT'
    context.db.flush.assert_not_awaited()


@pytest.mark.parametrize('payload', [
    {'username': ' '}, {'username': 'a' * 51}, {'username': 42}, {'email': 'invalid'},
    {'email': 'a' * 60 + '@' + 'b' * 50 + '.com'}, {'phone': '1' * 21}, {'address': 'a' * 256},
    {'username': '&' * 50},  # 淨化後長度增加，仍須符合 DB 上限。
])
def test_invalid_input_is_safe_and_never_written(context, payload):
    response = context.client.put('/users/7', json=payload)
    assert response.status_code == 422
    assert response.json()['code'] == 'INVALID_INPUT'
    assert response.json()['request_id']
    context.db.flush.assert_not_awaited()
    context.db.commit.assert_not_awaited()


@pytest.mark.parametrize('field', ['role_id', 'is_active', 'token_version', 'password_hash', 'user_id'])
def test_protected_fields_use_contract_error(context, field):
    response = context.client.put('/users/7', json={field: 'private-forged-input'})
    assert response.status_code == 422
    assert response.json()['code'] == 'FIELD_FORBIDDEN'
    assert 'private-forged-input' not in response.text
    context.db.commit.assert_not_awaited()


@pytest.mark.parametrize('field,value', [('username', 'occupied'), ('email', 'occupied@example.com')])
def test_database_unique_conflicts_rollback(context, field, value):
    context.db.flush.side_effect = IntegrityError('private SQL', {}, Exception('private duplicate'))
    response = context.client.put('/users/7', json={field: value})
    assert response.status_code == 409
    assert response.json()['code'] == 'ACCOUNT_CONFLICT'
    assert 'private' not in response.text
    context.db.rollback.assert_awaited_once()
    context.db.commit.assert_not_awaited()


@pytest.mark.parametrize('failure', ['flush', 'audit', 'commit'])
def test_failure_rolls_back_without_partial_success_response(context, failure):
    target = context.env.users.log_action if failure == 'audit' else getattr(context.db, failure)
    target.side_effect = RuntimeError('private diagnostic')
    response = context.client.put('/users/7', json={'phone': 'changed', 'address': 'private-address'})
    assert response.status_code == 500
    assert 'private' not in response.text and 'changed' not in response.text
    context.db.rollback.assert_awaited_once()
    if failure != 'commit':
        context.db.commit.assert_not_awaited()


@pytest.mark.parametrize('change', ['inactive', 'version', 'role'])
def test_lock_rechecks_actor_before_mutation(context, change):
    locked = copy(context.user)
    if change == 'inactive': locked.is_active = False
    if change == 'version': locked.token_version = 1
    if change == 'role': locked.role_id = 2
    result = Mock()
    result.scalars.return_value.first.return_value = locked
    context.db.execute.side_effect = [context.result, result]
    response = context.client.put('/users/7', json={'phone': 'new'})
    assert response.status_code == 401 and response.json()['code'] == 'AUTH_INVALID'
    assert locked.phone == context.user.phone
    context.db.flush.assert_not_awaited()
    context.db.rollback.assert_awaited_once()


def test_update_rechecks_revoked_session_after_user_lock(context, monkeypatch):
    from fastapi import HTTPException
    context.env.token.verify_session.side_effect = [None, HTTPException(401, 'Session revoked')]
    response = context.client.put('/users/7', json={'phone': 'new'})
    assert response.status_code == 401
    assert response.json()['code'] == 'AUTH_INVALID'
    context.db.flush.assert_not_awaited()


def test_unauthenticated_and_csrf_failures(context):
    context.client.cookies.clear()
    response = context.client.put('/users/7', json={'phone': 'new'})
    assert response.status_code == 401 and response.json()['code'] == 'AUTH_INVALID'
    context.client.event_hooks['request'] = []
    context.client.headers.pop('X-CSRF-Token', None)
    response = context.client.put('/users/7', json={'phone': 'new'})
    assert response.status_code == 403 and response.json()['code'] == 'CSRF_REJECTED'
    context.db.commit.assert_not_awaited()
