"""Route/service contract tests with isolated DB doubles, not MySQL evidence."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from tests.unit.test_account_permissions import isolated_app, context


def credentials(context, monkeypatch, role):
    # The shared fixture's domainless Customer cookie must not shadow server cookies.
    context.client.cookies.clear()
    context.user.role_id = role
    context.user.role = SimpleNamespace(name={1: 'Admin', 2: 'Seller', 3: 'Customer'}[role])
    context.user.password_hash = context.env.auth.hash_password('test-only-value')
    mint = AsyncMock(return_value='test-refresh')
    monkeypatch.setattr(context.env.auth, 'create_refresh_token', mint)
    return {'username': context.user.email, 'password': 'test-only-value'}, mint


@pytest.mark.parametrize('role,path,allowed', [
    (1, '/auth/admin/login', True), (2, '/auth/login', True), (3, '/auth/login', True),
    (1, '/auth/login', False), (2, '/auth/admin/login', False), (3, '/auth/admin/login', False),
])
def test_login_entry_contract(context, monkeypatch, role, path, allowed):
    data, mint = credentials(context, monkeypatch, role)
    response = context.client.post(path, data=data)
    if allowed:
        assert response.status_code == 200
        assert response.json() == dict(user_id=7, role_id=role, role=context.user.role.name,
                                       redirect_to='/admin' if role == 1 else '/home')
        cookies = response.headers.get_list('set-cookie')
        assert len(cookies) == 2
        assert all('HttpOnly' in c and 'Secure' in c and 'SameSite=lax' in c and 'Path=/' in c for c in cookies)
        context.db.commit.assert_awaited_once()
        mint.assert_awaited_once()
    else:
        assert response.status_code == 403
        assert response.json()['code'] == 'LOGIN_ENTRY_FORBIDDEN'
        assert response.json()['request_id']
        assert not response.headers.get_list('set-cookie')
        mint.assert_not_awaited()
        context.db.rollback.assert_awaited_once()


@pytest.mark.parametrize('path', ['/auth/login', '/auth/admin/login'])
@pytest.mark.parametrize('inactive', [True, False])
def test_bad_credentials_issue_no_session(context, monkeypatch, path, inactive):
    data, mint = credentials(context, monkeypatch, 1 if 'admin' in path else 3)
    if inactive:
        context.user.is_active = False
    else:
        data['password'] = 'wrong'
    response = context.client.post(path, data=data)
    assert response.status_code == 401
    assert response.json()['code'] == 'LOGIN_FAILED'
    assert not response.headers.get_list('set-cookie')
    mint.assert_not_awaited()
    assert context.env.auth.record_required_action.await_args.kwargs['action'] == 'LOGIN_FAILED'


@pytest.mark.parametrize('failure', ['audit', 'commit'])
def test_login_fail_closed(context, monkeypatch, failure):
    data, _ = credentials(context, monkeypatch, 3)
    target = context.env.auth.record_required_action if failure == 'audit' else context.db.commit
    target.side_effect = RuntimeError('secret-database-message')
    response = context.client.post('/auth/login', data=data)
    assert response.status_code == 503
    assert response.json()['code'] == 'AUDIT_UNAVAILABLE'
    assert 'secret-database-message' not in response.text
    assert not response.headers.get_list('set-cookie')
    context.db.rollback.assert_awaited_once()


@pytest.mark.parametrize('role', [1, 2, 3])
def test_refresh_response_uses_current_role_and_cookie_only(context, monkeypatch, role):
    credentials(context, monkeypatch, role)
    monkeypatch.setattr(context.env.auth, 'verify_refresh_token', AsyncMock(return_value={
        'sub': '7', 'version': 0, 'sid': 'test-session', 'role_id': 3,
    }))
    session_result = Mock()
    session_result.scalars.return_value.first.return_value = SimpleNamespace(is_revoked=False)
    context.db.execute.side_effect = [context.result, session_result]
    context.client.cookies.set('refresh_token', 'test-refresh')
    response = context.client.post('/auth/refresh-token')
    assert response.status_code == 200
    assert set(response.json()) == {'user_id', 'role_id', 'role', 'redirect_to'}
    assert response.json()['role_id'] == role
    assert response.json()['redirect_to'] == ('/admin' if role == 1 else '/home')
    assert len(response.headers.get_list('set-cookie')) == 1
    context.db.commit.assert_awaited_once()


def test_admin_login_csrf_and_input_validation(context):
    context.client.event_hooks['request'] = []
    context.client.headers.pop('X-CSRF-Token', None)
    response = context.client.post('/auth/admin/login', data={'username': 'test', 'password': 'secret'})
    assert response.status_code == 403
    assert response.json()['code'] == 'CSRF_REJECTED'
    assert response.json()['request_id']
    assert 'secret' not in response.text
    context.db.commit.assert_not_awaited()


def test_admin_login_does_not_grant_buyer_permissions(context, monkeypatch):
    data, _ = credentials(context, monkeypatch, 1)
    assert context.client.post('/auth/admin/login', data=data).status_code == 200
    assert context.client.get('/auth/me').json()['role_id'] == 1
    assert context.client.get('/cart').status_code == 403


def test_customer_cannot_query_admin_audit_api(context, monkeypatch):
    data, _ = credentials(context, monkeypatch, 3)
    assert context.client.post('/auth/login', data=data).status_code == 200
    assert context.client.get('/audit-logs').status_code == 403


def test_wrong_entry_denial_audit_failure_is_closed(context, monkeypatch):
    import app.core.browser_security as browser
    data, mint = credentials(context, monkeypatch, 1)
    monkeypatch.setattr(browser, 'persist_denial', AsyncMock(side_effect=RuntimeError('private diagnostic')))
    response = context.client.post('/auth/login', data=data)
    assert response.status_code == 503
    assert response.json()['code'] == 'AUDIT_UNAVAILABLE'
    assert response.headers['Cache-Control'] == 'no-store'
    assert not response.headers.get_list('set-cookie')
    assert 'private diagnostic' not in response.text
    mint.assert_not_awaited()


@pytest.mark.parametrize('invalid', ['version', 'revoked', 'audit'])
def test_refresh_failure_never_returns_a_new_cookie(context, monkeypatch, invalid):
    credentials(context, monkeypatch, 3)
    monkeypatch.setattr(context.env.auth, 'verify_refresh_token', AsyncMock(return_value={
        'sub': '7', 'version': 0 if invalid != 'version' else 9, 'sid': 'test-session',
    }))
    session_result = Mock()
    session_result.scalars.return_value.first.return_value = SimpleNamespace(is_revoked=invalid == 'revoked')
    context.db.execute.side_effect = [context.result, session_result]
    if invalid == 'audit':
        context.env.auth.record_required_action.side_effect = RuntimeError('private diagnostic')
    context.client.cookies.set('refresh_token', 'test-refresh')
    response = context.client.post('/auth/refresh-token')
    assert response.status_code == (503 if invalid == 'audit' else 401)
    assert response.json()['code'] == ('AUDIT_UNAVAILABLE' if invalid == 'audit' else 'AUTH_INVALID')
    assert not response.headers.get_list('set-cookie')
    assert 'private diagnostic' not in response.text
    context.db.rollback.assert_awaited_once()


def test_admin_login_validation_uses_safe_envelope(context):
    response = context.client.post('/auth/admin/login', data={'password': 'not-for-output'})
    assert response.status_code == 422
    assert response.json()['code'] == 'INVALID_INPUT'
    assert response.json()['request_id']
    assert 'not-for-output' not in response.text


def test_openapi_login_results_have_no_token_fields(context):
    schema = context.env.app.openapi()
    assert set(schema['components']['schemas']['LoginResult']['properties']) == {
        'user_id', 'role_id', 'role', 'redirect_to',
    }
    for path in ['/auth/login', '/auth/admin/login', '/auth/refresh-token']:
        response_schema = schema['paths'][path]['post']['responses']['200']['content']['application/json']['schema']
        assert response_schema['$ref'].endswith('/LoginResult')
