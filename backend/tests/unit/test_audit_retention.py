import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from tests.unit.test_account_permissions import isolated_app


@pytest.fixture(autouse=True)
def retention_helpers(isolated_app):
    # Import app modules within the existing isolated fixture, not at pytest
    # collection: retained parent packages would otherwise cache stale ORM types.
    global retention, cleanup_eligible, inventory_entry
    from app.services.audit_retention import retention, cleanup_eligible, inventory_entry


@pytest.mark.parametrize('category,action,label,years', [
    ('SENSITIVE_READ', 'READ', 'SENSITIVE_READ', 1),
    ('SENSITIVE_READ', 'ADMIN_AUDIT_READ', 'SENSITIVE_READ', 1),
    ('SENSITIVE_READ', 'ADMIN_MEMBER_READ', 'SENSITIVE_READ', 1),
    ('SENSITIVE_READ', 'SELLER_RECIPIENT_READ', 'SENSITIVE_READ', 1),
    ('ACCOUNT', 'SELLER_REVIEW', 'HIGH_RISK', 3),
    ('ACCOUNT', 'USER_DISABLE', 'HIGH_RISK', 3),
    ('ORDER', 'SIMULATED_CREATE', 'HIGH_RISK', 3),
    ('ORDER', 'CANCELLATION_REQUEST', 'HIGH_RISK', 3),
    ('ORDER', 'CANCELLATION_REVIEW', 'HIGH_RISK', 3),
    ('ORDER', 'SPECIAL_CANCEL', 'HIGH_RISK', 3),
    ('ORDER', 'STATUS_CHANGE', 'HIGH_RISK', 3),
    ('ORDER', 'RECIPIENT_CLEANUP', 'HIGH_RISK', 3),
    ('PRODUCT', 'UPDATE', 'BUSINESS', 1),
    ('IMAGE', 'IMAGE_ASSOCIATE', 'BUSINESS', 1),
    ('IMAGE', 'IMAGE_DELETE_COMPLETE', 'BUSINESS', 1),
])
def test_calendar_retention(category, action, label, years):
    at = datetime(2024, 2, 29, 16, 20, 30)
    assert retention(category, action, at) == (label, at.replace(year=2024+years, day=28))


def test_utc_security_priority_and_unknown_semantics():
    at = datetime(2024, 2, 29, 8, tzinfo=timezone(timedelta(hours=8)))
    assert retention('AUTH', 'LOGIN_FAILED', at) == ('SECURITY', datetime(2024, 2, 29)+timedelta(days=90))
    assert retention('SECURITY', 'ACCESS_DENIED', at)[0] == 'SECURITY'
    assert retention('SENSITIVE_READ', 'SPECIAL_CANCEL', at)[0] == 'HIGH_RISK'
    assert retention('ORDER', 'READ', at)[0] == 'SENSITIVE_READ'
    for category, action, date in [('UNKNOWN', 'READ', at), ('ORDER', 'UNRECOGNIZED', at),
            ('SENSITIVE_READ', 'READ', None), ('ORDER', 'SPECIAL_CANCEL', datetime.max),
            ('AUTH', 'LOGIN_FAILED', datetime.max)]:
        assert retention(category, action, date) == ('UNCLASSIFIED', None)


def event(category='SENSITIVE_READ', action='READ', at=datetime(2024, 2, 29, 12)):
    label, expiry = retention(category, action, at)
    return SimpleNamespace(id=9, user_id=1, category=category, action=action, retention_class=label,
        created_at=at, expires_at=expiry, is_held=False, before_data=None, after_data=None,
        status='SUCCESS', target_type='ORDER', target_id='10', request_id=None, reason=None)


@pytest.mark.parametrize('category,action', [('SENSITIVE_READ','READ'), ('ORDER','SPECIAL_CANCEL'), ('AUTH','LOGIN_FAILED')])
def test_exact_retention_boundary_and_hold(category, action):
    row = event(category, action)
    assert not cleanup_eligible(row, row.expires_at-timedelta(microseconds=1))
    assert cleanup_eligible(row, row.expires_at)
    row.is_held = True
    assert not cleanup_eligible(row, row.expires_at+timedelta(days=1000))


@pytest.mark.parametrize('fault', ['null_created', 'null_expiry', 'unknown', 'wrong_label', 'old_three_year', 'early_expiry', 'future_created'])
def test_inconsistent_or_legacy_deadline_is_not_deletion_authority(fault):
    row = event()
    if fault == 'null_created': row.created_at = None
    if fault == 'null_expiry': row.expires_at = None
    if fault == 'unknown': row.action = 'UNRECOGNIZED'
    if fault == 'wrong_label': row.retention_class = 'HIGH_RISK'
    if fault == 'old_three_year': row.expires_at = datetime(2027, 2, 28, 12)
    if fault == 'early_expiry': row.expires_at -= timedelta(days=1)
    if fault == 'future_created': row.created_at = datetime(2040, 1, 1)
    assert not cleanup_eligible(row, datetime(2030, 1, 1))


def test_inventory_is_only_safe_proposals_and_never_changes_legacy_values():
    row = event(); row.retention_class = 'HIGH_RISK'; row.is_held = True
    row.expires_at = datetime(2027, 2, 28, 12)
    row.before_data = {'phone':'never include this'}; before = deepcopy(vars(row))
    report = inventory_entry(row, datetime(2028, 1, 1))
    assert report['suggested_retention_class'] == 'SENSITIVE_READ'
    assert report['expires_at'] == '2027-02-28T12:00:00Z'
    assert report['suggested_expires_at'] == '2025-02-28T12:00:00Z'
    assert report['requires_manual_approval'] and report['is_held']
    assert 'phone' not in str(report) and vars(row) == before
    row.created_at = None
    assert inventory_entry(row, datetime(2028,1,1))['missing_trusted_information']


@pytest.mark.parametrize('body', [{'limit':0}, {'limit':101}, {'limit':True}, {'dry_run':'false'}, {'dry_run':None}, {'AUDIT_DELETE_ENABLED':True}])
def test_cleanup_strict_contract(isolated_app, body):
    from app.schemas.audit_logs import AuditCleanup
    with pytest.raises(ValidationError): AuditCleanup.model_validate(body)


@pytest.mark.parametrize('fault', [None, 'insert', 'commit', 'rollback'])
def test_audit_query_freezes_dto_and_fails_closed(isolated_app, monkeypatch, fault):
    from app.services import audit_log_service as service
    row = event('ORDER', 'SPECIAL_CANCEL');row.reason = 'controlled cancellation'
    result = Mock();result.all.return_value = [(row,1)]
    db = SimpleNamespace(execute=AsyncMock(return_value=result), commit=AsyncMock(),
        rollback=AsyncMock(), invalidate=AsyncMock())
    actor=SimpleNamespace(user_id=1);request=SimpleNamespace(state=SimpleNamespace())
    lock=AsyncMock();write=AsyncMock();monkeypatch.setattr(service,'lock_admin',lock);monkeypatch.setattr(service,'record_required_action',write)
    if fault == 'insert':write.side_effect=RuntimeError('private INSERT error')
    if fault in {'commit','rollback'}:db.commit.side_effect=RuntimeError('private commit error')
    if fault == 'rollback':db.rollback.side_effect=RuntimeError('private rollback error')
    async def run():
        if fault:
            with pytest.raises(HTTPException)as raised:await service.query_audit(db,request,actor,page=1,limit=25)
            assert raised.value.status_code==503 and raised.value.audit_code=='AUDIT_UNAVAILABLE'
            assert 'private'not in raised.value.detail
            if fault=='rollback':db.invalidate.assert_awaited_once()
        else:
            out=await service.query_audit(db,request,actor,page=1,limit=25)
            assert out['total']==1 and out['items'][0]['reason']=='controlled cancellation'
            assert out['items'][0]['created_at'].endswith('Z')
            assert write.await_args.kwargs['action']=='ADMIN_AUDIT_READ'
            assert write.await_count==1 and db.execute.await_count==1 and db.commit.await_count==1
        lock.assert_awaited_once()
    asyncio.run(run())


def test_safe_audit_json_is_bounded_and_reason_is_not_an_arbitrary_log(isolated_app):
    from app.services.audit_log_service import safe_data, public_audit
    data={'items':[{'status':'pending','recipient':'secret','password_hash':'secret'}], 'phone':'secret'}
    assert safe_data(data)=={'items':[{'status':'pending'}]}
    for _ in range(20):data={'items':[data]}
    assert 'secret'not in str(safe_data(data))
    row=event();row.reason='arbitrary sensitive text';row.before_data={'cookie':'secret'}
    assert public_audit(row)['reason']is None and 'secret'not in str(public_audit(row))


def test_reason_retains_business_explanation_but_redacts_recognisable_sensitive_values(isolated_app):
    from app.services.audit_log_service import safe_reason
    assert safe_reason('approved stock reconciliation')=='approved stock reconciliation'
    sensitive='approved; phone=private-phone; password_hash=private-hash; cookie=private-cookie; eyJabc.def.signature'
    result=safe_reason(sensitive)
    assert result.startswith('approved;') and 'private'not in result and 'eyJ'not in result
    assert safe_reason(None)is None and safe_reason('x'*501)is None


def test_inventory_scope_rejection_does_not_connect_or_print_credentials(isolated_app,monkeypatch,capsys):
    import importlib.util
    from pathlib import Path
    spec=importlib.util.spec_from_file_location('unit_audit_inventory',Path('scripts/audit_retention_inventory.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    monkeypatch.setenv('APP_ENV','test')
    monkeypatch.setenv('AUDIT_INVENTORY_DATABASE_URL','mysql+asyncmy://test:private-value@127.0.0.1:19999/wrong_scope')
    engine=Mock(side_effect=AssertionError('must not connect'));monkeypatch.setattr(module,'create_async_engine',engine)
    monkeypatch.setattr('sys.argv',['audit_retention_inventory.py','--environment','test','--database','approved_scope'])
    assert module.main()==1
    output=capsys.readouterr();assert 'AUDIT_INVENTORY_FAILED'in output.err
    assert 'private-value'not in output.err and not output.out
    engine.assert_not_called()


def test_locked_authorization_failure_never_reads_audit_rows(isolated_app,monkeypatch):
    from app.services import audit_log_service as audit
    monkeypatch.setattr(audit,'lock_admin',AsyncMock(side_effect=HTTPException(status_code=403,detail='forbidden')))
    db=SimpleNamespace(execute=AsyncMock(),rollback=AsyncMock())
    async def run():
        with pytest.raises(HTTPException)as raised:await audit.query_audit(db,None,None,page=1,limit=25)
        assert raised.value.status_code==403
        db.execute.assert_not_awaited();db.rollback.assert_awaited_once()
    asyncio.run(run())
